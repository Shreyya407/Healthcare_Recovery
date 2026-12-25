import pandas as pd
import pytest

from build_dataset import build_queue_backlog
from detection.detectors import detect_failure
from orchestrator.benchmark import build_benchmark_workload
from orchestrator.evaluation import FIFO_BASELINE, PROPOSED_FRAMEWORK, evaluate_benchmark
from orchestrator.router import heuristic_urgency, routing_view
from pipelines.features import ABLATION_FEATURES, REQUIRED_FEATURES, validate_feature_list

ANCHOR = pd.Timestamp("2026-01-02T00:00:00Z")


def _queue_df():
    rows = []
    for i in range(10):
        stale = i < 2
        rows.append(
            {
                "encounter_id": f"e{i}",
                "patient_id": f"p{i}",
                "urgency_label": "P0" if i == 0 else "P2",
                "urgency_reason": "test",
                "encounter_start_utc": pd.Timestamp("2026-01-01T00:00:00Z"),
                "payload_text": '{"a":1}',
                "sensitivity_label": "PHI",
                "is_corrupted": stale,
                "corruption_type": "stale_timestamp" if stale else "none",
                "simulated_failure_class": "ingestion" if stale else "none",
                "encounter_class_observed": "emergency" if i == 0 else "wellness",
                "vital_abnormality_score": 1.0 if i == 0 else 0.0,
                "record_age_hours": 100.0,
                "completeness_ratio": 1.0,
                "phi_field_count": 3,
                "payload_size_bytes": 7,
                "schema_valid": True,
                "vital_count": 1,
                "critical_vital_count": 0,
                "condition_count": 0,
            }
        )
    return pd.DataFrame(rows)


def _queue():
    return build_queue_backlog(_queue_df(), ANCHOR, 42, 10, "test-salt")


def test_queue_export_includes_ingestion_lag_telemetry():
    flat, messages = _queue()
    assert "ingestion_lag_hours" in flat.columns
    stale = [m for m in messages if m["simulated_failure_class"] == "ingestion"]
    normal = [m for m in messages if m["simulated_failure_class"] != "ingestion"]
    assert len(stale) == 2
    assert all(m["features"]["ingestion_lag_hours"] > 24.0 for m in stale)
    assert all(1.0 <= m["features"]["ingestion_lag_hours"] < 24.0 for m in normal)
    for m in stale:
        view = routing_view(m)
        assert view["features"]["ingestion_lag_hours"] == m["features"]["ingestion_lag_hours"]
        assert "is_corrupted" not in view
        assert "simulated_failure_class" not in view
        assert "ground_truth" not in view
        assert detect_failure(view["features"]).failure_class == "ingestion_failure"


def test_ingestion_lag_is_forbidden_model_feature():
    for features in (REQUIRED_FEATURES, ABLATION_FEATURES):
        assert "ingestion_lag_hours" not in features
    with pytest.raises(ValueError, match="Leakage guard"):
        validate_feature_list(REQUIRED_FEATURES + ["ingestion_lag_hours"])


def test_benchmark_keeps_exported_lag_and_evaluation_tracks_stale():
    _, messages = _queue()
    workload, meta = build_benchmark_workload(
        messages,
        seed=42,
        injections={"network": 0, "dependency": 0, "privacy": 0, "policy": 0},
    )
    exported = {m["message_id"]: m for m in messages}
    for m in workload:
        assert (
            m["features"]["ingestion_lag_hours"]
            == exported[m["message_id"]]["features"]["ingestion_lag_hours"]
        )
    assert len(meta["stale_corrupted_ids"]) == 2

    results = evaluate_benchmark(workload, meta, heuristic_urgency, trials=1, seed=42)
    proposed = results["configs"][PROPOSED_FRAMEWORK]
    fifo = results["configs"][FIFO_BASELINE]
    assert proposed["stale_corrupted_total"] == 2
    assert proposed["stale_with_lag_telemetry_total"] == 2
    assert proposed["stale_detected_total"] == 2
    assert proposed["privacy_violations"] == 0
    assert fifo["stale_detected_total"] == 0


def test_benchmark_fills_missing_lag_for_old_backlog():
    msg = {
        "message_id": "m1",
        "fifo_sequence": 1,
        "sensitivity_label": "PHI",
        "is_corrupted": True,
        "simulated_failure_class": "ingestion",
        "corruption_type": "stale_timestamp",
        "features": {
            "encounter_class_observed": "wellness",
            "vital_abnormality_score": 0.0,
            "record_age_hours": 1000.0,
            "completeness_ratio": 1.0,
            "phi_field_count": 20,
            "payload_size_bytes": 900,
            "schema_valid": True,
        },
        "ground_truth": {"urgency_label": "P2"},
    }
    workload, _ = build_benchmark_workload([msg], seed=42)
    assert workload[0]["features"]["ingestion_lag_hours"] > 24.0
