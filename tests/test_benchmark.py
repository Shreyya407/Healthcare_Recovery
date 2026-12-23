from detection.detectors import detect_failure
from orchestrator.benchmark import (
    FAILURE_CLASS_ORDER,
    build_benchmark_workload,
    detection_truth_counts,
)


def _base_msg(i, *, sim_cls="none", enc="wellness", comp=1.0, schema=True):
    return {
        "message_id": f"m{i}",
        "fifo_sequence": i,
        "sensitivity_label": "PHI",
        "is_corrupted": sim_cls != "none",
        "simulated_failure_class": sim_cls,
        "corruption_type": {
            "processing": "masked_encounter_class",
            "storage_dependency": "vital_dropout",
            "ingestion": "stale_timestamp",
            "invalid_format": "format_anomaly",
        }.get(sim_cls, "none"),
        "features": {
            "encounter_class_observed": enc,
            "vital_abnormality_score": 0.0,
            "record_age_hours": 1000.0,
            "completeness_ratio": comp,
            "phi_field_count": 20,
            "payload_size_bytes": 900,
            "schema_valid": schema,
        },
        "ground_truth": {"urgency_label": "P2"},
    }


def _workload_messages():
    msgs = [
        _base_msg(1, sim_cls="processing", enc="unknown"),
        _base_msg(2, sim_cls="storage_dependency", comp=0.8),
        _base_msg(3, sim_cls="ingestion"),
        _base_msg(4, sim_cls="invalid_format", schema=False),
    ]
    msgs += [_base_msg(i) for i in range(5, 13)]
    return msgs


def test_benchmark_workload_covers_and_detects_seven_failure_classes():
    msgs, meta = build_benchmark_workload(
        _workload_messages(),
        seed=42,
        injections={"network": 1, "dependency": 1, "privacy": 1, "policy": 1},
    )
    counts = detection_truth_counts(meta)
    assert set(counts) == set(FAILURE_CLASS_ORDER)
    assert all(counts[cls] >= 1 for cls in FAILURE_CLASS_ORDER)
    assert set(meta["truth"].values()) == set(FAILURE_CLASS_ORDER)

    by_id = {m["message_id"]: m for m in msgs}
    for mid, expected in meta["truth"].items():
        assert detect_failure(by_id[mid]["features"]).failure_class == expected


def test_policy_only_messages_are_not_in_detection_truth():
    msgs, meta = build_benchmark_workload(
        _workload_messages(),
        seed=42,
        injections={"network": 0, "dependency": 0, "privacy": 0, "policy": 2},
    )
    assert len(meta["policy_violation_ids"]) == 2
    for mid in meta["policy_violation_ids"]:
        assert mid not in meta["truth"]
    policy_msgs = [m for m in msgs if m["message_id"] in meta["policy_violation_ids"]]
    assert all(m.get("encryption") == "none" for m in policy_msgs)
    assert all(m.get("kms_key_id") is None for m in policy_msgs)
