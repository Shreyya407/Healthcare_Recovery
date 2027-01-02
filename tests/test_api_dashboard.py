"""Lane B API tests: health, metrics, local pipeline status, simulator, replay.

The simulator test includes a privacy-blocked case that confirms zero bypass:
an unapproved destination for PHI must return BLOCKED and never a recovery
delivery.
"""

from __future__ import annotations

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from api.main import app  # noqa: E402

client = TestClient(app)


def test_health_returns_status_mode_and_baseline():
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["data_mode"] in {"local_mock", "live_aws"}
    assert body["main_baseline"] == "e3b6777"


def test_metrics_summary_returns_verified_baseline_numbers():
    resp = client.get("/api/metrics/summary")
    assert resp.status_code == 200
    body = resp.json()
    assert body["patients"] == 1133
    assert body["encounters"] == 68840
    assert body["corrupted_rows"] == 1417
    assert body["dataset_checks_passed"] == body["dataset_checks_total"]
    assert body["dataset_checks_total"] == 24
    assert body["pytest_baseline"] == 94
    assert body["stale_rows_detected"] == 18
    assert body["stale_rows_total"] == 18
    assert body["privacy_violations"] == 0
    assert body["privacy_blocked"] == 35
    assert body["detection_detected"] == 132
    assert body["detection_total"] == 132
    assert body["detection_classes"] == 7


def test_pipelines_status_local_returns_eight_scenarios_and_queue_sample():
    resp = client.get("/api/pipelines/status", params={"mode": "local"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["mode"] == "local_mock"
    assert body["fallback"] is False
    scenarios = body["scenarios"]
    assert len(scenarios) == 8
    names = {s["name"] for s in scenarios}
    assert names == {
        "valid_emergency",
        "valid_routine",
        "valid_research",
        "missing_patient_id",
        "unknown_pipeline_type",
        "bad_date_format",
        "duplicate_record",
        "empty_file",
    }
    by_name = {s["name"]: s for s in scenarios}
    assert by_name["valid_emergency"]["status"] == "COMPLETED"
    assert by_name["valid_research"]["outcome"] == "delivered_to_processed"
    assert by_name["missing_patient_id"]["status"] == "INVALID"
    assert by_name["missing_patient_id"]["quarantined"] is True
    assert by_name["unknown_pipeline_type"]["failure_category"] == "UNKNOWN_PIPELINE_TYPE"
    assert by_name["bad_date_format"]["failure_category"] == "INVALID_DATE_FORMAT"
    assert by_name["duplicate_record"]["failure_category"] == "DUPLICATE_RECORD"
    assert by_name["empty_file"]["status"] == "FAILED"
    assert by_name["empty_file"]["failure_category"] == "EMPTY_FILE"
    assert isinstance(body["replay_queue_sample"], list)
    assert len(body["replay_queue_sample"]) >= 1


def test_pipelines_status_aws_falls_back_cleanly_without_credentials(monkeypatch):
    monkeypatch.delenv("LANE_A_TABLE", raising=False)
    monkeypatch.delenv("LANE_A_BUCKET", raising=False)
    resp = client.get("/api/pipelines/status", params={"mode": "aws"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["mode"] == "local_mock"
    assert body["fallback"] is True
    assert body["banner"]
    assert len(body["scenarios"]) == 8


def test_pipelines_status_rejects_unknown_mode():
    resp = client.get("/api/pipelines/status", params={"mode": "something"})
    assert resp.status_code == 400


def test_simulate_network_failure_with_phi_allowed_returns_retry_and_verifies():
    resp = client.post(
        "/api/recovery/simulate",
        json={
            "failure_type": "network_interruption",
            "urgency": "P0",
            "has_phi": True,
            "destination_approved": True,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["detected_failure_class"] == "network_interruption"
    assert body["privacy"]["decision"] == "ALLOWED"
    assert body["recovery"]["action"] == "retry"
    assert body["recovery"]["delivered"] is True
    assert body["verification"]["status"] == "passed_after_recovery"
    assert body["verification"]["passed"] is True
    assert body["priority"]["rank"] == 1
    assert body["priority"]["score"] > 0
    assert body["audit_entry"]["action_type"] == "recovery_simulate"
    step_names = [s["step"] for s in body["steps"]]
    assert step_names == [
        "Detect",
        "Diagnose",
        "Priority Score",
        "Privacy Gate",
        "Recovery Action",
        "Verify",
    ]


def test_simulate_privacy_blocked_phi_to_unapproved_destination_has_no_bypass():
    resp = client.post(
        "/api/recovery/simulate",
        json={
            "failure_type": "processing_error",
            "urgency": "P0",
            "has_phi": True,
            "destination_approved": False,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["privacy"]["decision"] == "BLOCKED"
    assert body["privacy"]["blocked"] is True
    assert "destination_not_allowed_for_sensitivity" in body["privacy"]["reasons"]
    # Even with P0 urgency, the gate wins: no delivery, quarantined/escalated.
    assert body["recovery"]["action"] == "quarantine"
    assert body["recovery"]["engine_action"] == "block_and_escalate"
    assert body["recovery"]["delivered"] is False
    assert body["verification"]["status"] == "blocked_not_delivered"
    assert body["verification"]["checks"]["privacy_policy_respected"] is True
    assert body["audit_entry"]["status"] == "blocked"
    gate_step = next(s for s in body["steps"] if s["step"] == "Privacy Gate")
    assert gate_step["result"].startswith("BLOCKED")


def test_simulate_direct_identifiers_are_always_blocked():
    resp = client.post(
        "/api/recovery/simulate",
        json={
            "failure_type": "privacy_violation",
            "urgency": "P0",
            "has_phi": True,
            "destination_approved": True,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["detected_failure_class"] == "privacy_violation"
    assert body["privacy"]["decision"] == "BLOCKED"
    assert "direct_identifiers_present" in body["privacy"]["reasons"]
    assert body["recovery"]["delivered"] is False


def test_simulate_rejects_unknown_failure_type():
    resp = client.post(
        "/api/recovery/simulate",
        json={"failure_type": "meteor_strike", "urgency": "P1", "has_phi": False, "destination_approved": True},
    )
    assert resp.status_code == 400


def test_evaluation_replay_returns_four_configurations_with_headlines():
    resp = client.get("/api/evaluation/replay")
    assert resp.status_code == 200
    body = resp.json()
    configs = body["configs"]
    assert [c["configuration"] for c in configs] == [
        "fifo_baseline",
        "generic_self_healing",
        "clinical_priority_only",
        "proposed_framework",
    ]
    assert [c["display_name"] for c in configs] == [
        "FIFO",
        "Generic Self-Healing",
        "Clinical-Priority-Only",
        "Proposed Framework",
    ]
    by_name = {c["configuration"]: c for c in configs}
    assert by_name["fifo_baseline"]["p0_deadline_success_rate"] == pytest.approx(0.446, abs=0.001)
    assert by_name["proposed_framework"]["p0_deadline_success_rate"] == pytest.approx(0.9667, abs=0.001)
    assert by_name["generic_self_healing"]["p0_mttr_minutes"] == pytest.approx(105.64, abs=0.01)
    assert by_name["proposed_framework"]["p0_mttr_minutes"] == pytest.approx(14.813, abs=0.01)
    assert by_name["fifo_baseline"]["privacy_violations"] == 35
    assert by_name["proposed_framework"]["privacy_violations"] == 0
    assert body["headline"]["privacy_violations_proposed"] == 0


def test_audit_endpoint_returns_sanitized_entries_and_actor_filter():
    resp = client.get("/api/audit", params={"actor": "Prashil"})
    assert resp.status_code == 200
    body = resp.json()
    assert isinstance(body["entries"], list)
    assert body["total"] > 0
    assert body["source"] in {"logs/action_audit_log.jsonl", "ACTION_LOG.md"}
    for entry in body["entries"]:
        assert entry["actor"] == "Prashil"
        for forbidden in ("sha256_checksums", "input_artifacts", "output_artifacts"):
            assert forbidden not in entry
