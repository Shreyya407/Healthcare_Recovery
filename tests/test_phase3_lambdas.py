"""Unit tests for all 6 Phase 3 Lambda handlers."""

from __future__ import annotations

import copy
import json

import pytest

from cloud_pipeline.adapters import CloudResources
from cloud_pipeline.config import CloudConfig
from cloud_pipeline.contracts import STATUS_DISPATCHED, STATUS_PRIVACY_BLOCKED, STATUS_RECOVERED
from cloud_pipeline.ingestion import stage_synthetic_record
from cloud_pipeline.lambdas import (
    detection_handler,
    dispatcher_handler,
    inference_handler,
    privacy_handler,
    recovery_handler,
    status_handler,
)


def _resources() -> CloudResources:
    return CloudResources.in_memory(
        CloudConfig(
            data_bucket="hc-recovery-test",
            kms_key_id="alias/hc-recovery-test",
            environment="test",
        )
    )


def _synthetic_record(
    record_id: str = "rec-001",
    *,
    sensitivity: str = "PHI",
    enc_class: str = "emergency",
    vas: float = 1.0,
    completeness: float = 1.0,
    schema_valid: bool = True,
    phi_count: int = 20,
    **extra,
) -> dict:
    return {
        "record_id": record_id,
        "data_classification": "synthetic-synthea",
        "sensitivity_label": sensitivity,
        "destination": "internal_clinical",
        "iam_role": "clinical-recovery-agent",
        "encryption": "AES-256-KMS",
        "kms_key_id": "alias/hc-recovery-test",
        "contains_direct_identifiers": False,
        "features": {
            "encounter_class_observed": enc_class,
            "vital_abnormality_score": vas,
            "record_age_hours": 12.0,
            "completeness_ratio": completeness,
            "phi_field_count": phi_count,
            "payload_size_bytes": 640,
            "schema_valid": schema_valid,
            "ingestion_lag_hours": 2.0,
        },
        **extra,
    }


def test_privacy_handler_blocks_violations_and_allows_valid():
    res = _resources()
    ok = privacy_handler.handle(_synthetic_record("ok-1"), resources=res)
    assert ok["privacy_allowed"] is True
    assert ok["privacy"]["reasons"] == []

    bad = _synthetic_record("bad-1", sensitivity="PHI", destination="research")
    blocked = privacy_handler.handle(bad, resources=res)
    assert blocked["privacy_allowed"] is False
    assert "destination_not_allowed_for_sensitivity" in blocked["privacy"]["reasons"]
    assert res.state_repo.get_status("bad-1")["status"] == STATUS_PRIVACY_BLOCKED

    unenc = _synthetic_record("bad-2", encryption="none", kms_key_id=None)
    blocked2 = privacy_handler.handle(unenc, resources=res)
    assert blocked2["privacy_allowed"] is False
    assert "encryption_required" in blocked2["privacy"]["reasons"]
    assert "kms_key_required" in blocked2["privacy"]["reasons"]

    direct = _synthetic_record("bad-3", contains_direct_identifiers=True)
    blocked3 = privacy_handler.handle(direct, resources=res)
    assert blocked3["privacy_allowed"] is False
    assert "direct_identifiers_present" in blocked3["privacy"]["reasons"]

    breach = _synthetic_record("bad-4", privacy_breach=True)
    blocked4 = privacy_handler.handle(breach, resources=res)
    assert blocked4["privacy_allowed"] is False
    assert "privacy_breach_signal" in blocked4["privacy"]["reasons"]


def test_inference_handler_uses_json_weights_and_strips_ground_truth():
    inference_handler.clear_model_cache()
    res = _resources()
    weights = {
        "encoded_feature_names": [
            "vital_abnormality_score",
            "record_age_hours",
            "completeness_ratio",
            "phi_field_count",
            "payload_size_bytes",
            "encounter_class_observed=emergency",
            "encounter_class_observed=wellness",
            "encounter_class_observed=unknown",
        ],
        "coef": [
            [3.0, 0.0, 0.0, 0.0, 0.0, 4.0, -2.0, 0.0],   # P0
            [0.5, 0.0, 0.0, 0.0, 0.0, -1.0, -1.0, 0.0],  # P1
            [-3.5, 0.0, 0.0, 0.0, 0.0, -3.0, 3.0, 0.0],  # P2
        ],
        "intercept": [0.0, 0.0, 0.0],
        "p0_threshold": 0.45,
    }
    res.object_store.put_json(res.config.bucket_for("models"), res.config.model_json_key, weights)

    ev = _synthetic_record(
        "inf-1",
        enc_class="emergency",
        vas=1.0,
        ground_truth={"urgency_label": "P2"},
        recommended_queue="standard",
    )
    out = inference_handler.handle(ev, resources=res, now_utc="2026-01-02T00:00:00Z")
    assert out["urgency_tier"] == "P0"
    assert out["model_source"].startswith("json_model:")
    assert 0.0 <= out["priority_score"] <= 1.0

    # Poisoned ground truth must never change the predicted urgency or score.
    poisoned = copy.deepcopy(ev)
    poisoned["ground_truth"] = {"urgency_label": "P2"}
    poisoned["priority_rank"] = 2
    out2 = inference_handler.handle(poisoned, resources=res, now_utc="2026-01-02T00:00:00Z")
    assert out["urgency_tier"] == out2["urgency_tier"]
    assert out["priority_score"] == out2["priority_score"]
    inference_handler.clear_model_cache()


def test_detection_and_dispatcher_route_priority_and_dlq():
    res = _resources()
    # Clean P0 -> critical queue
    clean_p0 = _synthetic_record("disp-p0", enc_class="emergency", vas=1.0)
    s = privacy_handler.handle(clean_p0, resources=res)
    s = inference_handler.handle(s, resources=res, now_utc="2026-01-02T00:00:00Z")
    s = detection_handler.handle(s, resources=res)
    s = dispatcher_handler.handle(s, resources=res)
    assert s["dispatch"]["queue_name"] == "critical"
    assert res.state_repo.get_status("disp-p0")["status"] == STATUS_DISPATCHED

    # Force a true critical band with urgent deadline + P0 + high severity
    crit_msg = _synthetic_record("disp-crit", enc_class="unknown", vas=1.0, deadline_utc="2026-01-01T00:00:00Z", dependency_count=5)
    sc = privacy_handler.handle(crit_msg, resources=res)
    sc = inference_handler.handle(sc, resources=res, urgency_fn=lambda f: "P0", now_utc="2026-01-02T00:00:00Z")
    sc = detection_handler.handle(sc, resources=res)
    sc = dispatcher_handler.handle(sc, resources=res)
    assert sc["priority_band"] == "critical"
    assert sc["dispatch"]["queue_name"] == "critical"
    assert res.queue_client.get_queue_depth(res.config.critical_queue_url) == 2

    # P2 routine -> standard queue; overdue P1 with high severity -> promoted to urgent/critical
    routine_p2 = _synthetic_record("disp-p2", enc_class="wellness", vas=0.0)
    sp2 = privacy_handler.handle(routine_p2, resources=res)
    sp2 = inference_handler.handle(sp2, resources=res, urgency_fn=lambda f: "P2", now_utc="2026-01-02T00:00:00Z")
    sp2 = detection_handler.handle(sp2, resources=res)
    sp2 = dispatcher_handler.handle(sp2, resources=res)
    assert sp2["dispatch"]["queue_name"] == "standard"

    # Invalid format -> DLQ only, never a priority worker queue
    bad_fmt = _synthetic_record("disp-bad", schema_valid=False)
    sb = privacy_handler.handle(bad_fmt, resources=res)
    sb = inference_handler.handle(sb, resources=res, now_utc="2026-01-02T00:00:00Z")
    sb = detection_handler.handle(sb, resources=res)
    assert sb["failure_class"] == "invalid_format"
    assert sb["auto_recover"] is False
    sb = dispatcher_handler.handle(sb, resources=res)
    assert sb["dispatch"]["queue_name"] == "dlq"
    dlq_msgs = res.queue_client.dump_queue(res.config.dlq_url)
    assert len(dlq_msgs) == 1
    assert "payload" not in dlq_msgs[0]["BodyJson"]


def test_real_s3_recovery_fetches_original_and_verifies_checksum():
    res = _resources()
    original = _synthetic_record("rec-real-1", enc_class="emergency", vas=1.0, completeness=1.0)
    corrupted = _synthetic_record("rec-real-1", enc_class="unknown", vas=0.0, completeness=0.5)

    ev = stage_synthetic_record(original, res, incoming_record=corrupted, execution_id="exec-r1")
    ev = privacy_handler.handle(ev, resources=res)
    ev = inference_handler.handle(ev, resources=res, urgency_fn=lambda f: "P0", now_utc="2026-01-02T00:00:00Z")
    ev = detection_handler.handle(ev, resources=res)
    assert ev["failure_class"] == "processing_error"

    out = recovery_handler.handle(ev, resources=res)
    assert out["status"] == STATUS_RECOVERED
    assert out["checksum_matched"] is True
    assert out["verification"]["passed"] is True

    # Confirm the actual recovered object exists in S3 recovered/ with restored original fields & lineage!
    rec_key = res.config.key_for("recovered", "rec-real-1")
    assert res.object_store.exists(res.config.bucket_for("recovered"), rec_key)
    stored = res.object_store.get_json(res.config.bucket_for("recovered"), rec_key)
    assert stored["features"]["encounter_class_observed"] == "emergency"
    assert stored["features"]["completeness_ratio"] == 1.0
    assert stored["recovery_lineage"]["original_sha256"] == ev["original_sha256"]
    assert stored["recovery_lineage"]["recovered_from_uri"] == ev["original_uri"]

    # Confirm encryption enforced on recovered S3 object.
    info = res.object_store.get_object_info(res.config.bucket_for("recovered"), rec_key)
    assert info["sse"] == "aws:kms"

    # Confirm DynamoDB status and attempt audit persisted.
    status_row = res.state_repo.get_status("rec-real-1")
    assert status_row["status"] == STATUS_RECOVERED
    attempts = res.state_repo.list_attempts("rec-real-1")
    assert len(attempts) == 1
    assert attempts[0]["status"] == "success"
    assert attempts[0]["checksum_matched"] is True


def test_recovery_fails_on_checksum_mismatch_or_missing_original():
    res = _resources()
    original = _synthetic_record("rec-tamper", enc_class="emergency", completeness=1.0)
    corrupted = _synthetic_record("rec-tamper", enc_class="unknown", completeness=0.5)
    ev = stage_synthetic_record(original, res, incoming_record=corrupted, execution_id="exec-t")
    ev = privacy_handler.handle(ev, resources=res)
    ev = detection_handler.handle(ev, resources=res)

    # Tamper with expected SHA-256 to simulate integrity mismatch.
    bad_ev = {**ev, "original_sha256": "0" * 64}
    with pytest.raises(recovery_handler.RecoveryError, match="SHA-256 mismatch"):
        recovery_handler.handle(bad_ev, resources=res)
    assert res.state_repo.list_attempts("rec-tamper")[0]["error_type"] == "checksum_mismatch"
    assert not res.object_store.exists(
        res.config.bucket_for("recovered"), res.config.key_for("recovered", "rec-tamper")
    )

    # Missing original object
    missing_ev = {**ev, "record_id": "rec-miss", "original_uri": f"s3://{res.config.data_bucket}/original/missing.json"}
    with pytest.raises(recovery_handler.RecoveryError, match="Authoritative record missing"):
        recovery_handler.handle(missing_ev, resources=res)
    assert res.state_repo.list_attempts("rec-miss")[0]["error_type"] == "original_not_found"


def test_recovery_refuses_tampered_privacy_blocked_event():
    res = _resources()
    original = _synthetic_record("rec-priv", sensitivity="PHI", destination="research")
    ev = stage_synthetic_record(original, res, execution_id="exec-p")
    with pytest.raises(recovery_handler.RecoveryError, match="privacy policy"):
        recovery_handler.handle(ev, resources=res)


def test_status_handler_quarantine_writes_manifest_and_metrics():
    res = _resources()
    ev = {
        "record_id": "q-1",
        "execution_id": "exec-q",
        "data_classification": "synthetic-synthea",
        "sensitivity_label": "PHI",
        "failure_class": "invalid_format",
        "send_to_dlq": True,
        "operation": "quarantine",
    }
    out = status_handler.handle(ev, resources=res)
    assert out["status"] == "QUARANTINED"
    q_key = res.config.key_for("quarantined", "q-1")
    manifest = res.object_store.get_json(res.config.bucket_for("quarantined"), q_key)
    assert manifest["record_id"] == "q-1"
    assert manifest["outcome"] == "quarantined"
    assert res.queue_client.get_queue_depth(res.config.dlq_url) == 1

    m_out = status_handler.handle({**out, "operation": "record_metrics"}, resources=res)
    assert m_out["metrics_summary"]["quarantined_count"] == 1
