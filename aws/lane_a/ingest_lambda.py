"""Lane A Ingest Lambda.

Reads one CSV or JSON batch from s3://<bucket>/input/, checks the file and
its headers, keeps or assigns execution_id and batch_id, and records the
INGESTED status in DynamoDB. The state machine then calls Validate.
"""

from __future__ import annotations

from typing import Any

from aws.lane_a.common import (
    EmptyFileError,
    InputObjectNotFoundError,
    InvalidHeaderError,
    InvalidInputKeyError,
    LaneAError,
    PREFIX_INPUT,
    STATUS_FAILED,
    STATUS_INGESTED,
    detect_format,
    get_input_bucket,
    log_json,
    missing_required_columns,
    new_id,
    normalize_pipeline_type,
    parse_records,
    resolve_adapters,
    sha256_bytes,
    update_execution_state,
)

STAGE = "ingest"


def handle_ingest(
    event: dict[str, Any],
    context: Any = None,
    *,
    storage: Any = None,
    state: Any = None,
) -> dict[str, Any]:
    """Run the Ingest stage and return the enriched event."""
    storage, state = resolve_adapters(event, storage, state)
    payload = dict(event)

    execution_id = str(event.get("execution_id") or "").strip() or new_id("exec")
    batch_id = str(event.get("batch_id") or "").strip() or new_id("batch")
    pipeline_type = normalize_pipeline_type(event.get("pipeline_type"))
    input_key = str(event.get("input_key") or "").strip()

    payload["execution_id"] = execution_id
    payload["batch_id"] = batch_id
    payload["pipeline_type"] = pipeline_type

    log_json("INFO", "ingest_started", execution_id=execution_id, batch_id=batch_id, input_key=input_key)
    checksum = ""
    try:
        bucket = get_input_bucket(payload)
        payload["input_bucket"] = bucket
        if not input_key or not input_key.startswith(PREFIX_INPUT):
            raise InvalidInputKeyError(f"input_key must start with {PREFIX_INPUT}")
        fmt = detect_format(input_key)
        try:
            body = storage.get_object(bucket, input_key)
        except KeyError:
            raise InputObjectNotFoundError(f"Object not found: s3://{bucket}/{input_key}") from None

        checksum = sha256_bytes(body)
        if not body.strip():
            raise EmptyFileError("Input object is empty")

        headers, records = parse_records(fmt, body)
        missing = missing_required_columns(headers)
        if missing:
            raise InvalidHeaderError("Missing required headers: " + ", ".join(missing))

        count = len(records)
        update_execution_state(
            state,
            execution_id,
            stage=STAGE,
            status=STATUS_INGESTED,
            record_count=count,
            valid_count=0,
            invalid_count=0,
            failure_category="",
            checksum=checksum,
            batch_id=batch_id,
            pipeline_type=pipeline_type,
            input_bucket=bucket,
            input_key=input_key,
        )
        payload.update(
            {
                "input_format": fmt,
                "record_count": count,
                "valid_count": 0,
                "invalid_count": 0,
                "checksum": checksum,
                "status": STATUS_INGESTED,
                "failure_category": "",
            }
        )
        log_json(
            "INFO",
            "ingested",
            execution_id=execution_id,
            batch_id=batch_id,
            input_key=input_key,
            record_count=count,
            checksum=checksum,
            status=STATUS_INGESTED,
        )
        return payload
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
            "ingest_failed",
            execution_id=execution_id,
            batch_id=batch_id,
            failure_category=exc.failure_category,
            error=str(exc),
        )
        raise


def lambda_handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    """AWS Lambda entry point."""
    return handle_ingest(event, context)
