"""Lane A Validate Lambda.

Enforces the Lane A schema, a non-null patient_id, an allowed pipeline_type,
ISO date/timestamp format, and duplicate-record detection. Invalid rows or
batches go to s3://<bucket>/invalid/ (quarantine) with failure reason tags.

Returns ``validation_status: "VALID" | "INVALID"`` for the Step Functions
Choice state. An empty file is a FAILED execution.
"""

from __future__ import annotations

from typing import Any

from aws.lane_a.common import (
    ALLOWED_PIPELINE_TYPES,
    EmptyFileError,
    InputObjectNotFoundError,
    InvalidPayloadError,
    LaneAError,
    PREFIX_INVALID,
    STATUS_FAILED,
    STATUS_INVALID,
    STATUS_VALID,
    detect_format,
    evaluate_records,
    get_input_bucket,
    json_bytes,
    log_json,
    new_id,
    normalize_pipeline_type,
    parse_records,
    rejected_rows_bytes,
    resolve_adapters,
    sha256_bytes,
    update_execution_state,
)

STAGE = "validate"


def _basename(input_key: str, batch_id: str, fmt: str) -> str:
    name = str(input_key or "").rsplit("/", 1)[-1].strip()
    if not name or name in (".", ".."):
        return f"{batch_id}.{fmt}"
    return name


def _finish(
    payload: dict[str, Any],
    state: Any,
    *,
    execution_id: str,
    batch_id: str,
    pipeline_type: str,
    validation_status: str,
    record_count: int,
    valid_count: int,
    invalid_count: int,
    failure_category: str,
    checksum: str,
    invalid_key: str,
    manifest_key: str,
    input_format: str,
) -> dict[str, Any]:
    update_execution_state(
        state,
        execution_id,
        stage=STAGE,
        status=validation_status,
        record_count=record_count,
        valid_count=valid_count,
        invalid_count=invalid_count,
        failure_category=failure_category,
        checksum=checksum,
        batch_id=batch_id,
        pipeline_type=pipeline_type,
        validation_status=validation_status,
        invalid_key=invalid_key,
        quarantine_manifest_key=manifest_key,
    )
    payload.update(
        {
            "validation_status": validation_status,
            "status": validation_status,
            "record_count": record_count,
            "valid_count": valid_count,
            "invalid_count": invalid_count,
            "failure_category": failure_category,
            "checksum": checksum,
            "invalid_key": invalid_key,
            "quarantine_manifest_key": manifest_key,
            "input_format": input_format,
        }
    )
    level = "INFO" if validation_status == STATUS_VALID else "WARNING"
    log_json(
        level,
        "validated",
        execution_id=execution_id,
        batch_id=batch_id,
        validation_status=validation_status,
        record_count=record_count,
        valid_count=valid_count,
        invalid_count=invalid_count,
        failure_category=failure_category,
    )
    return payload


def handle_validate(
    event: dict[str, Any],
    context: Any = None,
    *,
    storage: Any = None,
    state: Any = None,
) -> dict[str, Any]:
    """Run the Validate stage and return the event with validation_status."""
    storage, state = resolve_adapters(event, storage, state)
    payload = dict(event)

    execution_id = str(event.get("execution_id") or "").strip()
    batch_id = str(event.get("batch_id") or "").strip()
    pipeline_type = normalize_pipeline_type(event.get("pipeline_type"))
    input_key = str(event.get("input_key") or "").strip()

    if not execution_id:
        raise LaneAError("execution_id is required before validate", failure_category="INVALID_EVENT")
    if not batch_id:
        batch_id = new_id("batch")
        payload["batch_id"] = batch_id

    log_json(
        "INFO",
        "validate_started",
        execution_id=execution_id,
        batch_id=batch_id,
        pipeline_type=pipeline_type,
    )
    checksum = ""
    try:
        bucket = get_input_bucket(payload)
        payload["input_bucket"] = bucket
        fmt = detect_format(input_key)
        try:
            body = storage.get_object(bucket, input_key)
        except KeyError:
            raise InputObjectNotFoundError(f"Object not found: s3://{bucket}/{input_key}") from None

        checksum = sha256_bytes(body)
        if not body.strip():
            raise EmptyFileError("Input object is empty")

        name = _basename(input_key, batch_id, fmt)
        rejected_key = f"{PREFIX_INVALID}{batch_id}/{name}"
        manifest_key = f"{PREFIX_INVALID}{batch_id}/manifest.json"
        reason_meta = {
            "execution_id": execution_id,
            "batch_id": batch_id,
            "pipeline_type": pipeline_type,
        }

        # --- Parse errors become INVALID (schema) and are quarantined --------
        try:
            headers, records = parse_records(fmt, body)
        except EmptyFileError:
            raise
        except InvalidPayloadError as exc:
            category = "INVALID_SCHEMA"
            manifest = {
                "execution_id": execution_id,
                "batch_id": batch_id,
                "pipeline_type": pipeline_type,
                "input_key": input_key,
                "record_count": 0,
                "valid_count": 0,
                "invalid_count": 0,
                "failure_category": category,
                "failure_reasons": {category: 1},
                "checksum": checksum,
                "error": str(exc),
            }
            storage.put_object(
                bucket,
                manifest_key,
                json_bytes(manifest),
                metadata={**reason_meta, "failure_category": category},
            )
            return _finish(
                payload,
                state,
                execution_id=execution_id,
                batch_id=batch_id,
                pipeline_type=pipeline_type,
                validation_status=STATUS_INVALID,
                record_count=0,
                valid_count=0,
                invalid_count=0,
                failure_category=category,
                checksum=checksum,
                invalid_key=manifest_key,
                manifest_key=manifest_key,
                input_format=fmt,
            )

        total = len(records)

        # --- Pipeline type must be allowed ----------------------------------
        if pipeline_type not in ALLOWED_PIPELINE_TYPES:
            category = "UNKNOWN_PIPELINE_TYPE"
            storage.put_object(
                bucket,
                rejected_key,
                body,
                metadata={**reason_meta, "failure_category": category},
            )
            manifest = {
                "execution_id": execution_id,
                "batch_id": batch_id,
                "pipeline_type": pipeline_type,
                "input_key": input_key,
                "record_count": total,
                "valid_count": 0,
                "invalid_count": total,
                "failure_category": category,
                "failure_reasons": {category: total},
                "checksum": checksum,
                "rejected_key": rejected_key,
            }
            storage.put_object(
                bucket,
                manifest_key,
                json_bytes(manifest),
                metadata={**reason_meta, "failure_category": category},
            )
            return _finish(
                payload,
                state,
                execution_id=execution_id,
                batch_id=batch_id,
                pipeline_type=pipeline_type,
                validation_status=STATUS_INVALID,
                record_count=total,
                valid_count=0,
                invalid_count=total,
                failure_category=category,
                checksum=checksum,
                invalid_key=rejected_key,
                manifest_key=manifest_key,
                input_format=fmt,
            )

        # --- Row rules ------------------------------------------------------
        evaluation = evaluate_records(headers, records)
        category = evaluation["failure_category"]
        if category:
            rejected_body = rejected_rows_bytes(fmt, headers, evaluation["invalid_rows"])
            storage.put_object(
                bucket,
                rejected_key,
                rejected_body,
                metadata={**reason_meta, "failure_category": category},
            )
            manifest = {
                "execution_id": execution_id,
                "batch_id": batch_id,
                "pipeline_type": pipeline_type,
                "input_key": input_key,
                "record_count": evaluation["record_count"],
                "valid_count": evaluation["valid_count"],
                "invalid_count": evaluation["invalid_count"],
                "failure_category": category,
                "failure_reasons": evaluation["failure_reasons"],
                "checksum": checksum,
                "rejected_key": rejected_key,
            }
            storage.put_object(
                bucket,
                manifest_key,
                json_bytes(manifest),
                metadata={**reason_meta, "failure_category": category},
            )
            return _finish(
                payload,
                state,
                execution_id=execution_id,
                batch_id=batch_id,
                pipeline_type=pipeline_type,
                validation_status=STATUS_INVALID,
                record_count=evaluation["record_count"],
                valid_count=evaluation["valid_count"],
                invalid_count=evaluation["invalid_count"],
                failure_category=category,
                checksum=checksum,
                invalid_key=rejected_key,
                manifest_key=manifest_key,
                input_format=fmt,
            )

        # --- Valid batch ----------------------------------------------------
        return _finish(
            payload,
            state,
            execution_id=execution_id,
            batch_id=batch_id,
            pipeline_type=pipeline_type,
            validation_status=STATUS_VALID,
            record_count=evaluation["record_count"],
            valid_count=evaluation["valid_count"],
            invalid_count=0,
            failure_category="",
            checksum=checksum,
            invalid_key="",
            manifest_key="",
            input_format=fmt,
        )
    except LaneAError as exc:
        update_execution_state(
            state,
            execution_id,
            stage=STAGE,
            status=STATUS_FAILED,
            failure_category=exc.failure_category,
            checksum=checksum,
            batch_id=batch_id,
            pipeline_type=pipeline_type,
        )
        log_json(
            "ERROR",
            "validate_failed",
            execution_id=execution_id,
            batch_id=batch_id,
            failure_category=exc.failure_category,
            error=str(exc),
        )
        raise


def lambda_handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    """AWS Lambda entry point."""
    return handle_validate(event, context)
