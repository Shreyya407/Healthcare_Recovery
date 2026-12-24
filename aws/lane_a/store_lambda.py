"""Lane A Store Lambda.

Reads the staging transformed artifact from Process, writes the final copy to
s3://<bucket>/processed/, writes an immutable recovery copy to
s3://<bucket>/backup/, recomputes record count and SHA-256 checksum, and marks
the execution COMPLETED in DynamoDB.
"""

from __future__ import annotations

import json
from typing import Any

from aws.lane_a.common import (
    LaneAError,
    MissingStagingObjectError,
    PREFIX_BACKUP,
    PREFIX_PROCESSED,
    PREFIX_STAGING,
    STATUS_COMPLETED,
    STATUS_FAILED,
    get_input_bucket,
    log_json,
    normalize_pipeline_type,
    resolve_adapters,
    sha256_bytes,
    update_execution_state,
)

STAGE = "store"


def handle_store(
    event: dict[str, Any],
    context: Any = None,
    *,
    storage: Any = None,
    state: Any = None,
) -> dict[str, Any]:
    """Run the Store stage and return the event with output keys."""
    storage, state = resolve_adapters(event, storage, state)
    payload = dict(event)

    execution_id = str(event.get("execution_id") or "").strip()
    batch_id = str(event.get("batch_id") or "").strip()
    pipeline_type = normalize_pipeline_type(event.get("pipeline_type"))

    if not execution_id:
        raise LaneAError("execution_id is required before store", failure_category="INVALID_EVENT")
    if not batch_id:
        raise LaneAError("batch_id is required before store", failure_category="INVALID_EVENT")

    log_json(
        "INFO",
        "store_started",
        execution_id=execution_id,
        batch_id=batch_id,
        pipeline_type=pipeline_type,
    )
    checksum = ""
    try:
        bucket = get_input_bucket(payload)
        staging_key = str(event.get("staging_key") or "").strip()
        if not staging_key:
            staging_key = f"{PREFIX_STAGING}{execution_id}/{batch_id}.json"
        try:
            body = storage.get_object(bucket, staging_key)
        except KeyError:
            raise MissingStagingObjectError(f"Staging object not found: s3://{bucket}/{staging_key}") from None

        checksum = sha256_bytes(body)
        expected_checksum = str(event.get("checksum") or "")
        if expected_checksum and expected_checksum != checksum:
            raise LaneAError(
                "Transformed artifact checksum mismatch", failure_category="CHECKSUM_MISMATCH"
            )
        try:
            artifact = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise LaneAError(
                "Transformed artifact is not valid JSON",
                failure_category="INVALID_TRANSFORMED_ARTIFACT",
            ) from None
        records = artifact.get("records")
        if not isinstance(records, list):
            raise LaneAError(
                "Transformed artifact has no records list",
                failure_category="INVALID_TRANSFORMED_ARTIFACT",
            )
        count = len(records)
        artifact_count = int(artifact.get("record_count", count))
        if artifact_count != count:
            raise LaneAError(
                "Transformed record count does not match artifact",
                failure_category="RECORD_COUNT_MISMATCH",
            )

        processed_key = f"{PREFIX_PROCESSED}{pipeline_type}/{batch_id}.json"
        backup_key = f"{PREFIX_BACKUP}{execution_id}/{batch_id}-{checksum[:12]}.json"
        metadata = {
            "execution_id": execution_id,
            "batch_id": batch_id,
            "pipeline_type": pipeline_type,
            "checksum_sha256": checksum,
            "record_count": str(count),
        }

        # Immutable backup: a key that already exists must hold the same bytes.
        if storage.exists(bucket, backup_key) and storage.get_object(bucket, backup_key) != body:
            raise LaneAError(
                "Backup key exists with different content", failure_category="BACKUP_CONFLICT"
            )

        storage.put_object(bucket, processed_key, body, metadata=metadata)
        storage.put_object(
            bucket, backup_key, body, metadata={**metadata, "immutable_copy": "true"}
        )

        # Remove the transient staging object; a cleanup error does not fail Store.
        try:
            storage.delete_object(bucket, staging_key)
        except Exception as exc:  # pragma: no cover - depends on AWS behaviour
            log_json(
                "WARNING",
                "staging_cleanup_failed",
                execution_id=execution_id,
                batch_id=batch_id,
                error=str(exc),
            )

        update_execution_state(
            state,
            execution_id,
            stage=STAGE,
            status=STATUS_COMPLETED,
            record_count=count,
            valid_count=count,
            invalid_count=int(event.get("invalid_count") or 0),
            failure_category="",
            checksum=checksum,
            batch_id=batch_id,
            pipeline_type=pipeline_type,
            processed_key=processed_key,
            backup_key=backup_key,
        )
        payload.update(
            {
                "record_count": count,
                "valid_count": count,
                "checksum": checksum,
                "processed_key": processed_key,
                "backup_key": backup_key,
                "status": STATUS_COMPLETED,
                "failure_category": "",
            }
        )
        log_json(
            "INFO",
            "stored",
            execution_id=execution_id,
            batch_id=batch_id,
            pipeline_type=pipeline_type,
            processed_key=processed_key,
            backup_key=backup_key,
            record_count=count,
            checksum=checksum,
            status=STATUS_COMPLETED,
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
            "store_failed",
            execution_id=execution_id,
            batch_id=batch_id,
            failure_category=exc.failure_category,
            error=str(exc),
        )
        raise


def lambda_handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    """AWS Lambda entry point."""
    return handle_store(event, context)
