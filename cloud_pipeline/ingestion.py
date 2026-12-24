"""Synthetic record seeding helpers for S3 original/ and incoming/ prefixes."""

from __future__ import annotations

from typing import Any, Mapping

from cloud_pipeline.adapters import CloudResources
from cloud_pipeline.contracts import (
    STATUS_RECEIVED,
    assert_synthetic_record,
    format_s3_uri,
    sha256_bytes,
    utc_now_iso,
    validate_record_envelope,
)


def stage_synthetic_record(
    original_record: Mapping[str, Any],
    resources: CloudResources,
    *,
    incoming_record: Mapping[str, Any] | None = None,
    incoming_raw_bytes: bytes | None = None,
    execution_id: str | None = None,
    event_overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Upload synthetic authoritative original and incoming copies to S3.

    Returns the initial event envelope ready for the Step Functions workflow.
    """
    cfg = resources.config
    env_in = {**dict(original_record)}
    if execution_id:
        env_in["execution_id"] = execution_id
    env = validate_record_envelope(env_in)
    record_id = env["record_id"]
    exec_id = env["execution_id"]

    # Refuse non-synthetic records before touching S3.
    assert_synthetic_record(original_record, required=cfg.require_synthetic_tag)
    if incoming_record is not None:
        assert_synthetic_record(incoming_record, required=cfg.require_synthetic_tag)

    orig_bucket = cfg.bucket_for("original")
    orig_key = cfg.key_for("original", record_id)
    orig_put = resources.object_store.put_json(
        orig_bucket,
        orig_key,
        original_record,
        metadata={
            "data_classification": str(original_record.get("data_classification", "synthetic-synthea")),
            "record_id": record_id,
            "stage": "original",
        },
        kms_key_id=cfg.kms_key_id,
    )
    orig_uri = format_s3_uri(orig_bucket, orig_key)

    inc_bucket = cfg.bucket_for("incoming")
    inc_key = cfg.key_for("incoming", record_id)
    if incoming_raw_bytes is not None:
        inc_put = resources.object_store.put_bytes(
            inc_bucket,
            inc_key,
            incoming_raw_bytes,
            content_type="application/json",
            metadata={
                "data_classification": str(original_record.get("data_classification", "synthetic-synthea")),
                "record_id": record_id,
                "stage": "incoming",
            },
            kms_key_id=cfg.kms_key_id,
        )
    else:
        payload_in = incoming_record if incoming_record is not None else original_record
        inc_put = resources.object_store.put_json(
            inc_bucket,
            inc_key,
            payload_in,
            metadata={
                "data_classification": str(payload_in.get("data_classification", "synthetic-synthea")),
                "record_id": record_id,
                "stage": "incoming",
            },
            kms_key_id=cfg.kms_key_id,
        )
    inc_uri = format_s3_uri(inc_bucket, inc_key)

    now = utc_now_iso()
    resources.state_repo.put_status(
        {
            "record_id": record_id,
            "execution_id": exec_id,
            "status": STATUS_RECEIVED,
            "original_uri": orig_uri,
            "incoming_uri": inc_uri,
            "original_sha256": orig_put["sha256"],
            "incoming_sha256": inc_put["sha256"],
            "sensitivity_label": str(original_record.get("sensitivity_label", "")),
            "data_classification": str(original_record.get("data_classification", "synthetic-synthea")),
            "created_at_utc": now,
            "updated_at_utc": now,
        }
    )

    observed_features = dict(
        (incoming_record or original_record).get("features") or {}
    )
    event: dict[str, Any] = {
        "record_id": record_id,
        "message_id": record_id,
        "execution_id": exec_id,
        "data_classification": str(original_record.get("data_classification", "synthetic-synthea")),
        "sensitivity_label": str(
            (incoming_record or original_record).get("sensitivity_label", "")
        ),
        "destination": str(
            (incoming_record or original_record).get("destination", cfg.default_destination)
        ),
        "iam_role": str((incoming_record or original_record).get("iam_role", cfg.iam_role)),
        "encryption": str((incoming_record or original_record).get("encryption", cfg.encryption)),
        "kms_key_id": (incoming_record or original_record).get("kms_key_id", cfg.kms_key_id),
        "contains_direct_identifiers": bool(
            (incoming_record or original_record).get("contains_direct_identifiers", False)
        ),
        "original_uri": orig_uri,
        "incoming_uri": inc_uri,
        "original_sha256": orig_put["sha256"],
        "incoming_sha256": (
            sha256_bytes(incoming_raw_bytes)
            if incoming_raw_bytes is not None
            else inc_put["sha256"]
        ),
        "features": observed_features,
    }
    for opt_key in (
        "deadline_utc",
        "dependency_count",
        "delivery_error",
        "dependency_error",
        "ingestion_lag_hours",
        "privacy_breach",
        "fifo_sequence",
    ):
        src = incoming_record if incoming_record is not None else original_record
        if opt_key in src:
            event[opt_key] = src[opt_key]
    if event_overrides:
        event.update(dict(event_overrides))
    return event
