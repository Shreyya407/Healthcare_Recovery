"""Unit tests for the Phase 2 -> Lane A integration bridge.

All tests use the in-memory adapter. No AWS call, no model artifact and no
network access are needed.
"""

from __future__ import annotations

import json

from integration.lane_a_bridge import (
    InMemoryLaneAAdapter,
    classify_lane_a_failure,
    make_recovery_execution_id,
    normalize_failure_category,
    resolve_urgency_fn,
    run_recovery,
)

NOW = "2026-12-24T09:00:00Z"


def _urgency(features):
    """Deterministic stand-in for the trained model (CI has no artifact)."""
    return "P0" if features.get("encounter_class_observed") == "emergency" else "P2"


def _adapter():
    executions = [
        {
            "execution_id": "exec-int-t1-1-routine-invalid",
            "batch_id": "batch-int-t1-1",
            "pipeline_type": "routine",
            "status": "INVALID",
            "stage": "quarantine",
            "failure_category": "MISSING_PATIENT_ID",
            "record_count": 1,
            "valid_count": 0,
            "invalid_count": 1,
            "input_bucket": "lane-a-test-bucket",
            "input_key": "input/int/routine-missing.csv",
            "updated_at": "2026-12-24T08:50:00Z",
        },
        {
            "execution_id": "exec-int-t1-2-emergency-duplicate",
            "batch_id": "batch-int-t1-2",
            "pipeline_type": "emergency",
            "status": "INVALID",
            "stage": "quarantine",
            "failure_category": "DUPLICATE_RECORD",
            "record_count": 2,
            "valid_count": 1,
            "invalid_count": 1,
            "input_bucket": "lane-a-test-bucket",
            "input_key": "input/int/emergency-duplicate.csv",
            "updated_at": "2026-12-24T08:51:00Z",
        },
        {
            "execution_id": "exec-int-t1-3-research-bad-date",
            "batch_id": "batch-int-t1-3",
            "pipeline_type": "research",
            "status": "INVALID",
            "stage": "quarantine",
            "failure_category": "INVALID_DATE_FORMAT",
            "record_count": 1,
            "valid_count": 0,
            "invalid_count": 1,
            "input_bucket": "lane-a-test-bucket",
            "input_key": "input/int/research-bad-date.csv",
            "updated_at": "2026-12-24T08:52:00Z",
        },
        {
            "execution_id": "exec-int-t1-4-empty",
            "batch_id": "batch-int-t1-4",
            "pipeline_type": "emergency",
            "status": "FAILED",
            "stage": "failed",
            "failure_category": "EMPTY_FILE",
            "record_count": 0,
            "valid_count": 0,
            "invalid_count": 0,
            "input_bucket": "lane-a-test-bucket",
            "input_key": "input/int/emergency-empty.csv",
            "updated_at": "2026-12-24T08:53:00Z",
        },
        {
            # FIFO-first recoverable case. Ingest failed before it stored the
            # input key, so the bridge must enrich from the execution input.
            "execution_id": "exec-int-t1-5-late-routine",
            "batch_id": "batch-int-t1-5",
            "pipeline_type": "routine",
            "status": "FAILED",
            "stage": "failed",
            "failure_category": "INPUT_NOT_FOUND",
            "record_count": 0,
            "valid_count": 0,
            "invalid_count": 0,
            "updated_at": "2026-12-24T08:54:00Z",
        },
        {
            "execution_id": "exec-int-t1-6-late-emergency",
            "batch_id": "batch-int-t1-6",
            "pipeline_type": "emergency",
            "status": "FAILED",
            "stage": "failed",
            "failure_category": "INPUT_NOT_FOUND",
            "record_count": 0,
            "valid_count": 0,
            "invalid_count": 0,
            "updated_at": "2026-12-24T08:55:00Z",
        },
        {
            "execution_id": "exec-other-1-unrelated",
            "status": "FAILED",
            "failure_category": "EMPTY_FILE",
            "pipeline_type": "routine",
            "updated_at": "2026-12-24T08:00:00Z",
        },
        {
            "execution_id": "exec-int-t1-done",
            "status": "COMPLETED",
            "failure_category": "",
            "pipeline_type": "emergency",
            "updated_at": "2026-12-24T08:00:00Z",
        },
    ]
    inputs = {
        "exec-int-t1-5-late-routine": {
            "execution_id": "exec-int-t1-5-late-routine",
            "batch_id": "batch-int-t1-5",
            "pipeline_type": "routine",
            "input_bucket": "lane-a-test-bucket",
            "input_key": "input/int/routine-late.csv",
        },
        "exec-int-t1-6-late-emergency": {
            "execution_id": "exec-int-t1-6-late-emergency",
            "batch_id": "batch-int-t1-6",
            "pipeline_type": "emergency",
            "input_bucket": "lane-a-test-bucket",
            "input_key": "input/int/emergency-late.csv",
        },
    }
    sizes = {
        "input/int/routine-late.csv": 210,
        "input/int/emergency-late.csv": 240,
    }
    return InMemoryLaneAAdapter(
        executions=executions, execution_inputs=inputs, object_sizes=sizes
    )


def _collector(logs=None):
    def collect(level, event, **fields):
        if logs is not None:
            logs.append({"level": level, "event": event, **fields})

    return collect


def _run(adapter, logs=None):
    return run_recovery(
        adapter,
        now_utc=NOW,
        execution_id_prefix="exec-int-t1-",
        urgency_fn=_urgency,
        run_id="run-int-test-1",
        token_factory=lambda: "abcd",
        log=_collector(logs),
    )


def test_failure_category_mapping_uses_phase2_detector():
    expected = {
        "EMPTY_FILE": "invalid_format",
        "INVALID_HEADER": "invalid_format",
        "INVALID_SCHEMA": "invalid_format",
        "UNSUPPORTED_FORMAT": "invalid_format",
        "UNKNOWN_PIPELINE_TYPE": "invalid_format",
        "MISSING_PATIENT_ID": "invalid_format",
        "MISSING_REQUIRED_FIELD": "invalid_format",
        "INVALID_DATE_FORMAT": "invalid_format",
        "DUPLICATE_RECORD": "invalid_format",
        "INVALID_INPUT_KEY": "invalid_format",
        "INPUT_NOT_FOUND": "dependency_failure",
        "STAGING_NOT_FOUND": "storage_failure",
        "CHECKSUM_MISMATCH": "storage_failure",
        "BACKUP_CONFLICT": "storage_failure",
        "RECORD_COUNT_MISMATCH": "storage_failure",
        "INVALID_TRANSFORMED_ARTIFACT": "storage_failure",
        "": "invalid_format",
        "SOMETHING_NEW": "invalid_format",
    }
    for category, failure_class in expected.items():
        detection = classify_lane_a_failure(category)
        assert detection.failure_class == failure_class, category
    assert classify_lane_a_failure("EMPTY_FILE").auto_recover is False
    assert classify_lane_a_failure("INPUT_NOT_FOUND").auto_recover is True
    assert classify_lane_a_failure("STAGING_NOT_FOUND").auto_recover is True
    assert normalize_failure_category("EmptyFileError") == "EMPTY_FILE"
    assert normalize_failure_category("MissingStagingObjectError") == "STAGING_NOT_FOUND"


def test_prefix_filter_skips_completed_and_unrelated_executions():
    adapter = _adapter()
    logs = []
    summary = _run(adapter, logs)
    assert summary["scanned_failed_executions"] == 6
    ids = {d["source_execution_id"] for d in summary["decisions"]}
    assert "exec-other-1-unrelated" not in ids
    assert "exec-int-t1-done" not in ids


def test_metadata_only_replay_is_allowed_by_privacy_gate():
    adapter = _adapter()
    summary = _run(adapter)
    by_id = {d["source_execution_id"]: d for d in summary["decisions"]}
    for source_id in (
        "exec-int-t1-5-late-routine",
        "exec-int-t1-6-late-emergency",
    ):
        decision = by_id[source_id]
        assert decision["privacy_verdict"] == "allowed"
        assert decision["privacy_reasons"] == []
        assert decision["proposal_kind"] == "metadata_event"
        assert decision["recovery_status"] == "triggered"
        assert decision["recovery_action"] == "retry_dependency"
        assert decision["detected_failure_class"] == "dependency_failure"

    assert len(adapter.started_executions) == 2
    allowed_event_keys = {
        "execution_id",
        "batch_id",
        "pipeline_type",
        "input_bucket",
        "input_key",
        "recovery_of",
        "recovery_run_id",
    }
    for event in adapter.started_executions:
        assert set(event) == allowed_event_keys
        assert event["input_key"].startswith("input/")
        assert event["input_bucket"] == "lane-a-test-bucket"
        assert event["recovery_run_id"] == "run-int-test-1"
    assert {e["recovery_of"] for e in adapter.started_executions} == {
        "exec-int-t1-5-late-routine",
        "exec-int-t1-6-late-emergency",
    }
    # Enriched metadata from the Step Functions execution input.
    assert by_id["exec-int-t1-5-late-routine"]["batch_id"] == "batch-int-t1-5"
    assert by_id["exec-int-t1-6-late-emergency"]["pipeline_type"] == "emergency"


def test_hard_privacy_gate_blocks_identifier_rewrites():
    adapter = _adapter()
    summary = _run(adapter)
    by_id = {d["source_execution_id"]: d for d in summary["decisions"]}

    emergency_duplicate = by_id["exec-int-t1-2-emergency-duplicate"]
    assert emergency_duplicate["privacy_verdict"] == "blocked"
    assert "direct_identifiers_present" in emergency_duplicate["privacy_reasons"]
    assert emergency_duplicate["proposal_kind"] == "quarantined_batch_rewrite"
    assert emergency_duplicate["recovery_action"] == "block_and_escalate"
    assert emergency_duplicate["recovery_status"] == "blocked"

    research = by_id["exec-int-t1-3-research-bad-date"]
    assert research["privacy_verdict"] == "blocked"
    assert "direct_identifiers_present" in research["privacy_reasons"]
    assert "destination_not_allowed_for_sensitivity" in research["privacy_reasons"]
    assert research["recovery_status"] == "blocked"

    empty = by_id["exec-int-t1-4-empty"]
    assert empty["detected_failure_class"] == "invalid_format"
    assert empty["recovery_status"] == "blocked"
    assert empty["recovery_action"] == "block_and_escalate"

    routine_missing = by_id["exec-int-t1-1-routine-invalid"]
    assert routine_missing["privacy_verdict"] == "blocked"

    started_sources = {e["recovery_of"] for e in adapter.started_executions}
    for blocked_id in (
        "exec-int-t1-1-routine-invalid",
        "exec-int-t1-2-emergency-duplicate",
        "exec-int-t1-3-research-bad-date",
        "exec-int-t1-4-empty",
    ):
        assert blocked_id not in started_sources
        plan_key = f"recovery-plans/{blocked_id}.json"
        assert plan_key in adapter.plans
        plan = adapter.plans[plan_key]
        assert plan["dry_run"] is True
        assert plan["privacy"]["verdict"] == "blocked"
        assert plan["privacy"]["policy_version"] == "privacy-gate-v1"


def test_urgency_order_puts_emergency_before_routine_not_fifo():
    adapter = _adapter()
    summary = _run(adapter)
    ordered = [d["source_execution_id"] for d in summary["decisions"]]
    by_id = {d["source_execution_id"]: d for d in summary["decisions"]}

    routine_late = by_id["exec-int-t1-5-late-routine"]
    emergency_late = by_id["exec-int-t1-6-late-emergency"]
    assert emergency_late["urgency_tier"] == "P0"
    assert routine_late["urgency_tier"] == "P2"
    assert emergency_late["ranked_position"] < routine_late["ranked_position"]
    # FIFO order would have put the routine failure first.
    assert ordered.index("exec-int-t1-6-late-emergency") < ordered.index(
        "exec-int-t1-5-late-routine"
    )
    assert [d["ranked_position"] for d in summary["decisions"]] == [1, 2, 3, 4, 5, 6]
    scores = [d["urgency_score"] for d in summary["decisions"]]
    assert scores == sorted(scores, reverse=True)
    # Emergency duplicate (P0) ranks ahead of every routine batch too.
    assert by_id["exec-int-t1-2-emergency-duplicate"]["ranked_position"] < routine_late[
        "ranked_position"
    ]


def test_tracking_records_do_not_mutate_original_lane_a_items():
    adapter = _adapter()
    before = json.dumps(adapter.executions, sort_keys=True)
    summary = _run(adapter)
    assert json.dumps(adapter.executions, sort_keys=True) == before

    for decision in summary["decisions"]:
        source_id = decision["source_execution_id"]
        key = f"recovery#{source_id}"
        assert key in adapter.tracking_records
        record = adapter.tracking_records[key]
        assert record["record_type"] == "lane_a_recovery_tracking"
        assert record["source_execution_id"] == source_id
        assert record["run_id"] == "run-int-test-1"
        assert record["privacy_verdict"] in {"allowed", "blocked"}
        assert record["privacy_policy_version"] == "privacy-gate-v1"
        # No original execution key was overwritten.
        assert source_id not in adapter.tracking_records


def test_tracking_records_and_plans_store_execution_arn_only_in_state():
    adapter = _adapter()
    summary = _run(adapter)
    record = adapter.tracking_records["recovery#exec-int-t1-6-late-emergency"]
    assert record["recovery_execution_id"]
    assert record["recovery_execution_arn"].startswith("local-execution:")
    dump = json.dumps(summary, sort_keys=True)
    assert "local-execution:" not in dump
    assert "lane-a-test-bucket" not in dump


def test_no_payload_or_patient_fields_reach_logs_tracking_or_plans():
    adapter = _adapter()
    logs = []
    summary = _run(adapter, logs)
    blob = json.dumps(
        {
            "summary": summary,
            "logs": logs,
            "tracking": adapter.tracking_records,
            "plans": adapter.plans,
            "replay_events": adapter.started_executions,
        },
        sort_keys=True,
        default=str,
    )
    lowered = blob.lower()
    for forbidden in (
        '"patient_id"',
        '"encounter_id"',
        '"first"',
        '"last"',
        '"birthdate"',
        '"ssn"',
        '"payload":',
        '"encounter_start_utc":',
    ):
        assert forbidden not in lowered, forbidden
    for log in logs:
        assert "input_bucket" not in log
        assert "recovery_execution_arn" not in log
        assert log.get("event") == "recovery_decision" or log.get("event") == "recovery_run_completed"


def test_heuristic_fallback_when_model_artifact_missing(monkeypatch):
    import integration.lane_a_bridge as bridge

    def _missing(_path=None):
        raise FileNotFoundError("no model in CI")

    monkeypatch.setattr(bridge, "load_model_urgency_fn", _missing)
    fn, source = resolve_urgency_fn()
    assert source == "heuristic"
    assert fn({"encounter_class_observed": "emergency"}) == "P0"
    assert fn({"encounter_class_observed": "outpatient"}) == "P2"

    adapter = _adapter()
    summary = run_recovery(
        adapter,
        now_utc=NOW,
        execution_id_prefix="exec-int-t1-",
        model_path="does-not-exist.pkl",
        run_id="run-int-test-2",
        token_factory=lambda: "beef",
        log=lambda *a, **k: None,
    )
    assert summary["urgency_source"] == "heuristic"
    by_id = {d["source_execution_id"]: d for d in summary["decisions"]}
    assert (
        by_id["exec-int-t1-6-late-emergency"]["ranked_position"]
        < by_id["exec-int-t1-5-late-routine"]["ranked_position"]
    )


def test_auto_recoverable_without_input_key_is_blocked_by_gate():
    adapter = InMemoryLaneAAdapter(
        executions=[
            {
                "execution_id": "exec-int-x-1",
                "batch_id": "batch-x-1",
                "pipeline_type": "emergency",
                "status": "FAILED",
                "failure_category": "STAGING_NOT_FOUND",
                "record_count": 2,
                "valid_count": 2,
                "input_key": "",
                "updated_at": NOW,
            }
        ],
        execution_inputs={"exec-int-x-1": {}},
    )
    summary = run_recovery(
        adapter,
        now_utc=NOW,
        execution_id_prefix="exec-int-x-",
        urgency_fn=_urgency,
        run_id="run-int-test-3",
        token_factory=lambda: "cafe",
        log=lambda *a, **k: None,
    )
    decision = summary["decisions"][0]
    assert decision["detected_failure_class"] == "storage_failure"
    assert decision["privacy_verdict"] == "blocked"
    assert decision["recovery_status"] == "blocked"
    assert adapter.started_executions == []


def test_recovery_execution_id_is_valid_step_functions_name():
    rid = make_recovery_execution_id("exec-int-" + "a" * 90, "ab12")
    assert len(rid) <= 80
    assert rid.startswith("rec-exec-int-")
    assert rid.endswith("-ab12")
    assert all(ch.isalnum() or ch in "-_" for ch in rid)
