"""Lane A Process Lambda.

Applies safe transformations to each valid record:
  * normalizes timestamps and vital values,
  * adds urgency metadata with ``pipeline.labeling.classify_urgency``,
  * adds sensitivity metadata with ``pipeline.labeling.count_phi_fields``,
  * de-identifies every record for ``research`` pipelines with keyed HMAC-SHA256
    and age bands, so no direct identifier reaches the research output.

Writes one transformed artifact to a staging key under processed/. The Store
Lambda writes the final processed copy and the immutable backup copy.
"""

from __future__ import annotations

from typing import Any

from aws.lane_a.common import (
    ALLOWED_PIPELINE_TYPES,
    InputObjectNotFoundError,
    LaneAError,
    PREFIX_STAGING,
    STATUS_FAILED,
    STATUS_PROCESSED,
    deid_salt,
    detect_format,
    evaluate_records,
    get_input_bucket,
    is_blank,
    json_bytes,
    log_json,
    normalize_iso_datetime,
    normalize_pipeline_type,
    parse_records,
    resolve_adapters,
    sha256_bytes,
    update_execution_state,
    VITAL_COLUMNS,
)
from pipeline.labeling import (
    URGENCY_ID,
    age_band,
    classify_urgency,
    count_phi_fields,
    hash_key,
    sensitivity_label,
    summarize_vitals,
)

STAGE = "process"


def _as_float(value: Any) -> float | None:
    if is_blank(value):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:  # NaN
        return None
    return number


def _age_years(birthdate: Any, encounter_date: str) -> int | None:
    """Age in whole years at the encounter date, or None when unknown."""
    if is_blank(birthdate):
        return None
    try:
        from datetime import date

        dob = date.fromisoformat(str(birthdate).strip()[:10])
        enc = date.fromisoformat(encounter_date[:10])
    except ValueError:
        return None
    years = enc.year - dob.year - ((enc.month, enc.day) < (dob.month, dob.day))
    return years if years >= 0 else None


def _condition_text(record: dict[str, Any]) -> str:
    parts = []
    for key in ("condition_text", "REASONDESCRIPTION"):
        value = record.get(key)
        if not is_blank(value):
            parts.append(str(value))
    return " ".join(parts)


def _encounter_class(record: dict[str, Any]) -> str:
    value = record.get("encounter_class_observed")
    if is_blank(value):
        value = record.get("encounter_class")
    return "" if is_blank(value) else str(value).strip().lower()


def transform_record(
    record: dict[str, Any],
    *,
    pipeline_type: str,
    batch_id: str,
    salt: str,
) -> dict[str, Any]:
    """Apply Lane A transformations to one valid record."""
    encounter_id = str(record.get("encounter_id") or "").strip()
    patient_id = str(record.get("patient_id") or "").strip()
    encounter_start = normalize_iso_datetime(record.get("encounter_start_utc"))
    encounter_date = encounter_start[:10]
    encounter_class = _encounter_class(record)
    vitals = {name: _as_float(record.get(name)) for name in VITAL_COLUMNS}
    condition_text = _condition_text(record)

    urgency, reason = classify_urgency(encounter_class, vitals, condition_text)
    vital_summary = summarize_vitals(vitals)

    if pipeline_type == "research":
        # Research output: no direct identifiers, no raw patient or encounter id.
        out: dict[str, Any] = {
            "patient_key": hash_key(salt, patient_id),
            "encounter_key": hash_key(salt, encounter_id),
            "age_band": age_band(_age_years(record.get("BIRTHDATE"), encounter_date)),
            "gender": str(record.get("GENDER") or record.get("gender") or "unknown").strip()
            or "unknown",
            "encounter_class_observed": encounter_class or "unknown",
            "encounter_date": encounter_date,
            **vitals,
            "vital_abnormality_score": vital_summary["vital_abnormality_score"],
            "abnormal_vital_count": vital_summary["abnormal_vital_count"],
            "critical_vital_count": vital_summary["critical_vital_count"],
            "urgency_label": urgency,
            "urgency_id": URGENCY_ID[urgency],
            "urgency_reason": reason,
            "sensitivity_label": "De-identified",
            "phi_field_count": 0,
            "batch_id": batch_id,
            "pipeline_type": "research",
        }
        return out

    phi_count = count_phi_fields(record)
    out = {str(k): v for k, v in record.items()}
    out.update(
        {
            "encounter_id": encounter_id,
            "patient_id": patient_id,
            "encounter_start_utc": encounter_start,
            "encounter_class_observed": encounter_class,
            **vitals,
            "condition_text": condition_text,
            "urgency_label": urgency,
            "urgency_id": URGENCY_ID[urgency],
            "urgency_reason": reason,
            "vital_abnormality_score": vital_summary["vital_abnormality_score"],
            "vital_abnormality_sum": vital_summary["vital_abnormality_sum"],
            "abnormal_vital_count": vital_summary["abnormal_vital_count"],
            "critical_vital_count": vital_summary["critical_vital_count"],
            "phi_field_count": phi_count,
            "sensitivity_label": sensitivity_label(phi_count),
            "batch_id": batch_id,
            "pipeline_type": pipeline_type,
            "schema_validated": True,
        }
    )
    return out


def handle_process(
    event: dict[str, Any],
    context: Any = None,
    *,
    storage: Any = None,
    state: Any = None,
) -> dict[str, Any]:
    """Run the Process stage and write the staging transformed artifact."""
    storage, state = resolve_adapters(event, storage, state)
    payload = dict(event)

    execution_id = str(event.get("execution_id") or "").strip()
    batch_id = str(event.get("batch_id") or "").strip()
    pipeline_type = normalize_pipeline_type(event.get("pipeline_type"))
    input_key = str(event.get("input_key") or "").strip()

    if not execution_id:
        raise LaneAError("execution_id is required before process", failure_category="INVALID_EVENT")
    if not batch_id:
        raise LaneAError("batch_id is required before process", failure_category="INVALID_EVENT")

    log_json(
        "INFO",
        "process_started",
        execution_id=execution_id,
        batch_id=batch_id,
        pipeline_type=pipeline_type,
    )
    checksum_in = str(event.get("checksum") or "")
    try:
        bucket = get_input_bucket(payload)
        if pipeline_type not in ALLOWED_PIPELINE_TYPES:
            raise LaneAError(
                f"Unknown pipeline_type: {pipeline_type}", failure_category="UNKNOWN_PIPELINE_TYPE"
            )
        fmt = detect_format(input_key)
        try:
            body = storage.get_object(bucket, input_key)
        except KeyError:
            raise InputObjectNotFoundError(f"Object not found: s3://{bucket}/{input_key}") from None
        if not checksum_in:
            checksum_in = sha256_bytes(body)

        headers, records = parse_records(fmt, body)
        evaluation = evaluate_records(headers, records)
        if evaluation["failure_category"]:
            raise LaneAError(
                "Batch has invalid rows: " + evaluation["failure_category"],
                failure_category=evaluation["failure_category"],
            )

        salt = deid_salt()
        transformed = [
            transform_record(
                record, pipeline_type=pipeline_type, batch_id=batch_id, salt=salt
            )
            for record in evaluation["valid_records"]
        ]
        artifact = {
            "execution_id": execution_id,
            "batch_id": batch_id,
            "pipeline_type": pipeline_type,
            "record_count": len(transformed),
            "records": transformed,
        }
        body_out = json_bytes(artifact)
        staging_key = f"{PREFIX_STAGING}{execution_id}/{batch_id}.json"
        storage.put_object(
            bucket,
            staging_key,
            body_out,
            metadata={
                "execution_id": execution_id,
                "batch_id": batch_id,
                "pipeline_type": pipeline_type,
            },
        )
        out_checksum = sha256_bytes(body_out)
        count = len(transformed)
        update_execution_state(
            state,
            execution_id,
            stage=STAGE,
            status=STATUS_PROCESSED,
            record_count=count,
            valid_count=count,
            invalid_count=0,
            failure_category="",
            checksum=out_checksum,
            batch_id=batch_id,
            pipeline_type=pipeline_type,
            staging_key=staging_key,
        )
        payload.update(
            {
                "record_count": count,
                "valid_count": count,
                "invalid_count": 0,
                "checksum": out_checksum,
                "staging_key": staging_key,
                "status": STATUS_PROCESSED,
                "failure_category": "",
                "input_format": fmt,
            }
        )
        log_json(
            "INFO",
            "processed",
            execution_id=execution_id,
            batch_id=batch_id,
            pipeline_type=pipeline_type,
            record_count=count,
            checksum=out_checksum,
            status=STATUS_PROCESSED,
        )
        return payload
    except LaneAError as exc:
        update_execution_state(
            state,
            execution_id,
            stage=STAGE,
            status=STATUS_FAILED,
            failure_category=exc.failure_category,
            checksum=checksum_in,
            batch_id=batch_id,
            pipeline_type=pipeline_type,
        )
        log_json(
            "ERROR",
            "process_failed",
            execution_id=execution_id,
            batch_id=batch_id,
            failure_category=exc.failure_category,
            error=str(exc),
        )
        raise


def lambda_handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    """AWS Lambda entry point."""
    return handle_process(event, context)
