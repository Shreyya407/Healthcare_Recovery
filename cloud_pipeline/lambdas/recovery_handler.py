"""Lambda 5: Real S3-backed autonomous record recovery.

Unlike Phase 2's simulated recovery (which only set schema_valid/completeness
flags in memory), this handler:
  1. Re-evaluates the hard fail-closed PrivacyPolicyGate (defense in depth).
  2. Fetches the actual authoritative record bytes from S3 ``original/``.
  3. Verifies the SHA-256 checksum against the expected original digest.
  4. Parses and enforces the synthetic-data tag.
  5. Runs Phase 2 post-recovery verification (``verification.checks.verify_record``).
  6. Writes the verified recovered record (with lineage metadata) to S3 ``recovered/``
     using KMS encryption (SSE-KMS).
  7. Persists the recovery attempt in DynamoDB ``RecoveryAttemptsTable`` and updates
     ``RecordStatusTable`` to ``RECOVERED``.
"""

from __future__ import annotations

import json
import time
from typing import Any, Mapping

from cloud_pipeline.adapters import CloudResources, ObjectNotFoundError
from cloud_pipeline.contracts import (
    STATUS_RECOVERED,
    STATUS_RECOVERING,
    assert_synthetic_record,
    format_s3_uri,
    parse_s3_uri,
    sha256_bytes,
    utc_now_iso,
    validate_record_envelope,
)
from privacy.policy import DataRequest, PolicyDecision, PrivacyPolicyGate
from verification.checks import verify_record


_GATE = PrivacyPolicyGate()


class RecoveryError(RuntimeError):
    """Raised when authoritative recovery fails verification or retrieval."""

    def __init__(self, message: str, *, error_type: str = "recovery_failed"):
        super().__init__(message)
        self.error_type = error_type


def _resolve_original_location(event: Mapping[str, Any], res: CloudResources) -> tuple[str, str]:
    uri = event.get("original_uri")
    if uri:
        return parse_s3_uri(str(uri))
    record_id = str(event["record_id"])
    return res.config.bucket_for("original"), res.config.key_for("original", record_id)


def _record_attempt(
    res: CloudResources,
    *,
    record_id: str,
    execution_id: str,
    attempt_number: int,
    action: str,
    source_uri: str,
    target_uri: str,
    status: str,
    latency_ms: float,
    checksum_matched: bool | None,
    error_type: str | None = None,
    error_message: str | None = None,
) -> None:
    res.state_repo.put_attempt(
        {
            "record_id": record_id,
            "attempt_number": int(attempt_number),
            "execution_id": execution_id,
            "action": action,
            "source_uri": source_uri,
            "target_uri": target_uri,
            "status": status,
            "latency_ms": round(float(latency_ms), 3),
            "checksum_matched": checksum_matched,
            "error_type": error_type or "",
            "error_message": error_message or "",
            "timestamp_utc": utc_now_iso(),
        }
    )


def handle(
    event: Mapping[str, Any],
    context: Any = None,
    *,
    resources: CloudResources | None = None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    res = resources or CloudResources.from_aws_env(component="recovery_lambda")
    cfg = res.config
    env = validate_record_envelope(event)
    record_id = env["record_id"]
    exec_id = env["execution_id"]
    action = str(env.get("recovery_action") or "replay_from_raw_source")

    existing_attempts = res.state_repo.list_attempts(record_id)
    attempt_number = len(existing_attempts) + 1
    orig_bucket, orig_key = _resolve_original_location(env, res)
    orig_uri = format_s3_uri(orig_bucket, orig_key)
    rec_bucket = cfg.bucket_for("recovered")
    rec_key = cfg.key_for("recovered", record_id)
    rec_uri = format_s3_uri(rec_bucket, rec_key)

    res.state_repo.update_status(
        record_id,
        {
            "execution_id": exec_id,
            "status": STATUS_RECOVERING,
            "recovery_action": action,
            "attempt_count": attempt_number,
        },
    )

    # 1. Defense-in-depth privacy check before reading or writing recovered output.
    feats_before = dict(env.get("features") or {})
    has_direct = bool(
        env.get("contains_direct_identifiers", False)
        or feats_before.get("contains_direct_identifiers", False)
    )
    decision: PolicyDecision = _GATE.evaluate(
        DataRequest(
            message_id=record_id,
            sensitivity_label=str(env.get("sensitivity_label", "")),
            destination=str(env.get("destination", cfg.default_destination)),
            iam_role=str(env.get("iam_role", cfg.iam_role)),
            encryption=str(env.get("encryption", cfg.encryption)),
            kms_key_id=env.get("kms_key_id", cfg.kms_key_id),
            contains_direct_identifiers=has_direct,
        )
    )
    if decision.blocked:
        latency_ms = (time.perf_counter() - t0) * 1000.0
        _record_attempt(
            res,
            record_id=record_id,
            execution_id=exec_id,
            attempt_number=attempt_number,
            action=action,
            source_uri=orig_uri,
            target_uri=rec_uri,
            status="blocked_privacy",
            latency_ms=latency_ms,
            checksum_matched=None,
            error_type="privacy_policy_denied",
            error_message=",".join(decision.reasons),
        )
        raise RecoveryError(
            f"Recovery blocked by privacy policy: {','.join(decision.reasons)}",
            error_type="privacy_policy_denied",
        )

    # 2. Fetch ACTUAL authoritative original record bytes from S3.
    try:
        orig_bytes = res.object_store.get_bytes(orig_bucket, orig_key)
    except ObjectNotFoundError as exc:
        latency_ms = (time.perf_counter() - t0) * 1000.0
        _record_attempt(
            res,
            record_id=record_id,
            execution_id=exec_id,
            attempt_number=attempt_number,
            action=action,
            source_uri=orig_uri,
            target_uri=rec_uri,
            status="failed",
            latency_ms=latency_ms,
            checksum_matched=False,
            error_type="original_not_found",
            error_message=str(exc),
        )
        res.metrics.put_metric("RecoveryFailures", 1.0, dimensions={"ErrorType": "original_not_found"})
        raise RecoveryError(f"Authoritative record missing at {orig_uri}", error_type="original_not_found") from exc

    # 3. Verify SHA-256 checksum integrity against expected digest (from DynamoDB or event).
    fetched_sha = sha256_bytes(orig_bytes)
    status_row = res.state_repo.get_status(record_id) or {}
    expected_sha = str(env.get("original_sha256") or status_row.get("original_sha256") or "").strip()
    checksum_matched = (fetched_sha == expected_sha) if expected_sha else True
    if not checksum_matched:
        latency_ms = (time.perf_counter() - t0) * 1000.0
        _record_attempt(
            res,
            record_id=record_id,
            execution_id=exec_id,
            attempt_number=attempt_number,
            action=action,
            source_uri=orig_uri,
            target_uri=rec_uri,
            status="failed",
            latency_ms=latency_ms,
            checksum_matched=False,
            error_type="checksum_mismatch",
            error_message="Fetched original bytes SHA-256 did not match expected digest",
        )
        res.metrics.put_metric("ChecksumMismatchCount", 1.0)
        raise RecoveryError(
            f"SHA-256 mismatch retrieving {orig_uri}",
            error_type="checksum_mismatch",
        )

    # 4. Parse JSON & enforce synthetic data tag.
    try:
        orig_record = json.loads(orig_bytes.decode("utf-8"))
        if not isinstance(orig_record, dict):
            raise ValueError("Original record must be a JSON object")
    except Exception as exc:
        latency_ms = (time.perf_counter() - t0) * 1000.0
        _record_attempt(
            res,
            record_id=record_id,
            execution_id=exec_id,
            attempt_number=attempt_number,
            action=action,
            source_uri=orig_uri,
            target_uri=rec_uri,
            status="failed",
            latency_ms=latency_ms,
            checksum_matched=checksum_matched,
            error_type="invalid_original_json",
            error_message=str(exc),
        )
        raise RecoveryError(
            f"Original record at {orig_uri} is invalid JSON",
            error_type="invalid_original_json",
        ) from exc

    assert_synthetic_record(orig_record, required=cfg.require_synthetic_tag)

    # 5. Post-recovery verification using existing Phase 2 verification.checks.
    restored_features = dict(orig_record.get("features") or {})
    after_check = {
        **restored_features,
        "sensitivity_label": orig_record.get("sensitivity_label", env.get("sensitivity_label", "")),
        "schema_valid": restored_features.get("schema_valid", True),
    }
    before_check = (
        {
            **feats_before,
            "sensitivity_label": env.get("sensitivity_label", after_check["sensitivity_label"]),
        }
        if feats_before
        else None
    )
    verification = verify_record(after_check, before=before_check, policy=decision, delivered=True)
    if not verification.passed:
        latency_ms = (time.perf_counter() - t0) * 1000.0
        _record_attempt(
            res,
            record_id=record_id,
            execution_id=exec_id,
            attempt_number=attempt_number,
            action=action,
            source_uri=orig_uri,
            target_uri=rec_uri,
            status="failed",
            latency_ms=latency_ms,
            checksum_matched=checksum_matched,
            error_type="verification_failed",
            error_message=",".join(verification.failed),
        )
        res.metrics.put_metric("RecoveryFailures", 1.0, dimensions={"ErrorType": "verification_failed"})
        raise RecoveryError(
            f"Post-recovery verification failed: {','.join(verification.failed)}",
            error_type="verification_failed",
        )

    # 6. Write actually restored record + lineage metadata to S3 recovered/ (SSE-KMS).
    recovered_at = utc_now_iso()
    recovered_document = {
        **orig_record,
        "recovery_lineage": {
            "recovered_from_uri": orig_uri,
            "incoming_uri": env.get("incoming_uri", ""),
            "original_sha256": fetched_sha,
            "checksum_matched": checksum_matched,
            "failure_class": env.get("failure_class"),
            "recovery_action": action,
            "attempt_number": attempt_number,
            "verification_passed": True,
            "verification_checks": dict(verification.checks),
            "recovered_at_utc": recovered_at,
            "execution_id": exec_id,
        },
    }
    put_meta = res.object_store.put_json(
        rec_bucket,
        rec_key,
        recovered_document,
        metadata={
            "record_id": record_id,
            "data_classification": str(orig_record.get("data_classification", "synthetic-synthea")),
            "stage": "recovered",
            "original_sha256": fetched_sha,
            "recovery_action": action,
        },
        kms_key_id=cfg.kms_key_id,
    )
    latency_ms = (time.perf_counter() - t0) * 1000.0

    # 7. Persist attempt & status in DynamoDB + emit CloudWatch metrics.
    _record_attempt(
        res,
        record_id=record_id,
        execution_id=exec_id,
        attempt_number=attempt_number,
        action=action,
        source_uri=orig_uri,
        target_uri=rec_uri,
        status="success",
        latency_ms=latency_ms,
        checksum_matched=checksum_matched,
    )
    res.state_repo.update_status(
        record_id,
        {
            "execution_id": exec_id,
            "status": STATUS_RECOVERED,
            "recovered_uri": rec_uri,
            "original_sha256": fetched_sha,
            "recovered_sha256": put_meta["sha256"],
            "checksum_matched": checksum_matched,
            "verification_passed": True,
            "recovery_latency_ms": round(latency_ms, 3),
            "recovered_at_utc": recovered_at,
            "outcome": "recovered",
        },
    )
    res.metrics.put_metric(
        "RecordsRecovered",
        1.0,
        dimensions={"FailureClass": str(env.get("failure_class") or "unknown")},
    )
    res.metrics.put_metric(
        "RecoveryLatencyMs",
        latency_ms,
        unit="Milliseconds",
        dimensions={"RecoveryAction": action},
    )
    res.logger.info(
        "record_recovered_from_s3",
        record_id=record_id,
        execution_id=exec_id,
        original_uri=orig_uri,
        recovered_uri=rec_uri,
        checksum_matched=checksum_matched,
        attempt_number=attempt_number,
        latency_ms=round(latency_ms, 3),
    )

    out = dict(env)
    out["outcome"] = "recovered"
    out["status"] = STATUS_RECOVERED
    out["recovered_uri"] = rec_uri
    out["recovered_sha256"] = put_meta["sha256"]
    out["checksum_matched"] = checksum_matched
    out["verification"] = {
        "passed": True,
        "checks": dict(verification.checks),
        "failed": [],
    }
    out["recovery_latency_ms"] = round(latency_ms, 3)
    out["attempt_number"] = attempt_number
    return out


def lambda_handler(event: Mapping[str, Any], context: Any = None) -> dict[str, Any]:
    return handle(event, context)
