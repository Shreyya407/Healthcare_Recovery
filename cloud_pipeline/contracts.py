"""Contracts, checksums, URI helpers and synthetic-data guards for Phase 3."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Mapping

from orchestrator.router import EVALUATION_ONLY_FIELDS, routing_view


SYNTHETIC_CLASSIFICATIONS: frozenset[str] = frozenset({"synthetic-synthea", "synthetic"})

# Lifecycle statuses persisted in DynamoDB RecordStatusTable.
STATUS_RECEIVED = "RECEIVED"
STATUS_SCORED = "SCORED"
STATUS_PRIVACY_BLOCKED = "PRIVACY_BLOCKED"
STATUS_DISPATCHED = "DISPATCHED"
STATUS_RECOVERING = "RECOVERING"
STATUS_RECOVERED = "RECOVERED"
STATUS_QUARANTINED = "QUARANTINED"
STATUS_DELIVERED = "DELIVERED"
STATUS_FAILED = "FAILED"

VALID_STATUSES: frozenset[str] = frozenset(
    {
        STATUS_RECEIVED,
        STATUS_SCORED,
        STATUS_PRIVACY_BLOCKED,
        STATUS_DISPATCHED,
        STATUS_RECOVERING,
        STATUS_RECOVERED,
        STATUS_QUARANTINED,
        STATUS_DELIVERED,
        STATUS_FAILED,
    }
)


def utc_now_iso() -> str:
    """Return current UTC time in compact ISO-8601 format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def canonical_json(obj: Any) -> str:
    """Deterministic compact JSON encoding for hashing and storage."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def sha256_json(obj: Any) -> str:
    return sha256_text(canonical_json(obj))


def format_s3_uri(bucket: str, key: str) -> str:
    clean_key = str(key).lstrip("/")
    return f"s3://{bucket}/{clean_key}"


def parse_s3_uri(uri: str) -> tuple[str, str]:
    text = str(uri or "").strip()
    if not text.startswith("s3://"):
        raise ValueError(f"Invalid S3 URI: {uri!r}")
    rest = text[5:]
    if "/" not in rest:
        raise ValueError(f"S3 URI missing key: {uri!r}")
    bucket, key = rest.split("/", 1)
    if not bucket or not key:
        raise ValueError(f"Invalid S3 URI components: {uri!r}")
    return bucket, key


def assert_synthetic_record(record: Mapping[str, Any], *, required: bool = True) -> None:
    """Guard ensuring only synthetic healthcare records enter Phase 3 cloud storage."""
    classification = str(
        record.get("data_classification")
        or (record.get("metadata") or {}).get("data_classification")
        or ""
    ).strip().lower()
    if not classification:
        if required:
            raise ValueError(
                "Missing required data_classification tag; Phase 3 accepts synthetic data only"
            )
        return
    if classification not in SYNTHETIC_CLASSIFICATIONS:
        raise ValueError(
            f"Refusing non-synthetic data_classification={classification!r}; "
            "Phase 3 permits only synthetic healthcare data"
        )


def strip_evaluation_fields(msg: Mapping[str, Any]) -> dict[str, Any]:
    """Return a routing-safe copy with all ground-truth / rule fields removed."""
    cleaned = routing_view(msg)
    # Also ensure top-level dict carries no forbidden evaluation keys.
    for key in EVALUATION_ONLY_FIELDS:
        cleaned.pop(key, None)
    return cleaned


def validate_record_envelope(event: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and normalize the input event contract for Phase 3 Lambdas."""
    record_id = str(event.get("record_id") or event.get("message_id") or "").strip()
    if not record_id:
        raise ValueError("Event missing required 'record_id' (or 'message_id')")
    execution_id = str(event.get("execution_id") or f"exec-{record_id}").strip()
    normalized = dict(event)
    normalized["record_id"] = record_id
    normalized["message_id"] = record_id
    normalized["execution_id"] = execution_id
    return normalized


def sanitized_dlq_payload(
    event: Mapping[str, Any],
    *,
    reason: str,
    failure_class: str | None = None,
    stage: str = "workflow",
    error_type: str | None = None,
    quarantined_uri: str | None = None,
) -> dict[str, Any]:
    """Build a PHI-free DLQ message suitable for triage and alerting."""
    return {
        "record_id": str(event.get("record_id") or event.get("message_id") or ""),
        "execution_id": str(event.get("execution_id") or ""),
        "stage": stage,
        "reason": reason,
        "failure_class": failure_class,
        "error_type": error_type,
        "sensitivity_label": str(event.get("sensitivity_label") or "unknown"),
        "urgency_tier": str(event.get("urgency_tier") or "unknown"),
        "priority_band": str(event.get("priority_band") or "unknown"),
        "quarantined_uri": quarantined_uri,
        "timestamp_utc": utc_now_iso(),
    }
