import copy

from orchestrator.benchmark import build_benchmark_workload
from orchestrator.evaluation import (
    CLINICAL_PRIORITY_ONLY,
    CONFIGURATIONS,
    FIFO_BASELINE,
    GENERIC_SELF_HEALING,
    PROPOSED_FRAMEWORK,
    assert_rule_isolation,
    evaluate_benchmark,
)
from orchestrator.router import (
    ReplayConfig,
    ai_prioritized_replay,
    clinical_priority_only_replay,
    fifo_replay,
    generic_self_healing_replay,
    heuristic_urgency,
    routing_view,
)


def _msg(
    mid,
    seq,
    tier,
    *,
    enc="wellness",
    vas=0.0,
    schema=True,
    comp=1.0,
    corrupted=False,
    sim_cls="none",
    corrupt_type="none",
    **extra,
):
    return {
        "message_id": mid,
        "fifo_sequence": seq,
        "sensitivity_label": "PHI",
        "is_corrupted": corrupted,
        "simulated_failure_class": sim_cls,
        "corruption_type": corrupt_type,
        "features": {
            "encounter_class_observed": enc,
            "vital_abnormality_score": vas,
            "record_age_hours": 1000.0,
            "completeness_ratio": comp,
            "phi_field_count": 20,
            "payload_size_bytes": 900,
            "schema_valid": schema,
        },
        "ground_truth": {"urgency_label": tier},
        **extra,
    }


def _messages():
    return [
        _msg("m1", 1, "P2"),
        _msg("m2", 2, "P2"),
        _msg("m3", 3, "P2"),
        _msg("m4", 4, "P1", enc="urgentcare"),
        _msg("m5", 5, "P0", enc="emergency", vas=1.0),
        _msg(
            "m6", 6, "P0", enc="inpatient", vas=0.9, schema=False, corrupted=True,
            sim_cls="invalid_format", corrupt_type="format_anomaly",
        ),
        _msg(
            "m7", 7, "P1", enc="unknown", vas=0.2, corrupted=True,
            sim_cls="processing", corrupt_type="masked_encounter_class",
        ),
    ]


def test_ai_prioritized_delivers_p0_before_fifo():
    msgs = _messages()
    _, fifo_m = fifo_replay(msgs)
    _, ai_m = ai_prioritized_replay(msgs)
    assert fifo_m.p0_mean_position is not None and ai_m.p0_mean_position is not None
    assert ai_m.p0_mean_position < fifo_m.p0_mean_position
    # m6 is corrupted (invalid payload): neither path delivers it, so 1 P0 is delivered.
    assert ai_m.p0_delivered == fifo_m.p0_delivered == 1


def test_invalid_format_is_not_delivered_by_ai_path():
    results, metrics = ai_prioritized_replay(_messages())
    by_id = {r.message_id: r for r in results}
    assert by_id["m6"].outcome == "quarantined"
    assert not by_id["m6"].delivered
    assert metrics.delivered == 6
    assert metrics.corrupted_recovered == 1  # m7 recovered (processing_error)


def test_fifo_has_no_recovery_and_fails_invalid_payload():
    results, metrics = fifo_replay(_messages())
    by_id = {r.message_id: r for r in results}
    assert by_id["m6"].outcome == "failed_invalid_payload"
    assert not by_id["m6"].delivered
    assert metrics.corrupted_recovered == 0


def test_ai_routing_does_not_depend_on_ground_truth_labels():
    msgs = _messages()
    seen_keys = []

    def model_like(features):
        seen_keys.append(set(features))
        return "P0" if features.get("vital_abnormality_score", 0.0) >= 0.999 else "P2"

    results_a, _ = ai_prioritized_replay(msgs, urgency_fn=model_like)
    ids_a = [r.message_id for r in results_a if r.delivered]

    swapped = copy.deepcopy(msgs)
    for m in swapped:
        m["ground_truth"] = {"urgency_label": "P2"}
        m["recommended_queue"] = "standard"
        m["priority_rank"] = 2
    results_b, _ = ai_prioritized_replay(swapped, urgency_fn=model_like)
    ids_b = [r.message_id for r in results_b if r.delivered]
    assert ids_a == ids_b
    for keys in seen_keys:
        assert "ground_truth" not in keys
        assert "urgency_label" not in keys
        assert "urgency_id" not in keys
        assert "recommended_queue" not in keys


def test_privacy_block_in_both_paths():
    msgs = _messages() + [_msg("m8", 8, "P0", contains_direct_identifiers=True)]
    _, fifo_m = fifo_replay(msgs)
    results, ai_m = ai_prioritized_replay(msgs)
    assert fifo_m.privacy_blocked == 1
    assert ai_m.privacy_blocked == 1
    blocked = [r for r in results if r.outcome == "blocked_privacy"]
    assert blocked[0].message_id == "m8"


def test_generic_self_healing_recovers_in_fifo_order():
    msgs = _messages()
    results, metrics = generic_self_healing_replay(msgs)
    delivered_order = [r.message_id for r in results if r.delivered]
    assert delivered_order == ["m1", "m2", "m3", "m4", "m5", "m7"]
    assert metrics.corrupted_recovered == 1
    assert metrics.p0_in_first_100 == 1


def test_clinical_priority_only_prioritizes_but_does_not_recover():
    msgs = _messages()
    results, metrics = clinical_priority_only_replay(msgs)
    by_id = {r.message_id: r for r in results}
    assert by_id["m5"].position == 1
    assert by_id["m7"].outcome == "delivered"
    assert not by_id["m7"].outcome.startswith("recovered")
    assert by_id["m6"].outcome == "failed_invalid_payload"
    assert not by_id["m6"].delivered
    assert metrics.corrupted_recovered == 0
    assert metrics.delivered == 6


def test_routing_view_strips_evaluation_and_rule_fields():
    msg = {
        **_msg("m1", 1, "P0"),
        "recommended_queue": "critical",
        "priority_rank": 0,
        "simulated_failure_class": "none",
        "expected_failure_class": "invalid_format",
        "payload": "{big}",
    }
    view = routing_view(msg)
    for key in (
        "ground_truth",
        "is_corrupted",
        "recommended_queue",
        "priority_rank",
        "simulated_failure_class",
        "expected_failure_class",
        "payload",
    ):
        assert key not in view
    assert view["features"]["encounter_class_observed"] == "wellness"


def test_enforcement_flag_controls_privacy_gate():
    msg = _msg(
        "p1", 1, "P0", enc="emergency", sensitivity_label="PHI",
        destination="research", encryption="none", kms_key_id=None,
    )
    blocked_results, blocked_m = ai_prioritized_replay([msg], enforce_privacy=True)
    assert blocked_m.privacy_blocked == 1
    assert blocked_results[0].outcome == "blocked_privacy"

    open_results, open_m = ai_prioritized_replay([msg], enforce_privacy=False)
    assert open_m.privacy_blocked == 0
    assert open_results[0].delivered


def _eval_messages():
    return _messages() + [_msg(f"x{i}", 7 + i, "P2") for i in range(1, 11)]


def _small_eval():
    workload, meta = build_benchmark_workload(
        _eval_messages(), seed=1, injections={"network": 1, "dependency": 1, "privacy": 1, "policy": 1}
    )
    results = evaluate_benchmark(workload, meta, heuristic_urgency, trials=2, seed=11)
    return results


def test_rule_isolation_check_passes_on_fixture():
    workload, _ = build_benchmark_workload(
        _eval_messages(), seed=1, injections={"network": 1, "dependency": 1, "privacy": 1, "policy": 1}
    )
    assert_rule_isolation(workload, heuristic_urgency)


def test_four_configurations_metrics_and_privacy():
    results = _small_eval()
    configs = results["configs"]
    assert set(configs) == set(CONFIGURATIONS)
    proposed = configs[PROPOSED_FRAMEWORK]
    fifo = configs[FIFO_BASELINE]
    generic = configs[GENERIC_SELF_HEALING]
    priority = configs[CLINICAL_PRIORITY_ONLY]

    assert proposed["privacy_violations"] == 0
    assert proposed["privacy_blocked"] >= 2  # privacy detection + policy-only payloads
    assert fifo["privacy_violations"] > 0
    assert generic["privacy_violations"] > 0
    assert priority["privacy_violations"] > 0
    assert proposed["privacy_violations"] < min(generic["privacy_violations"], priority["privacy_violations"])

    assert proposed["recovery_success_rate"] == 1.0
    assert generic["recovery_success_rate"] == 1.0
    assert fifo["recovery_success_rate"] == 0.0
    assert priority["recovery_success_rate"] == 0.0

    assert proposed["data_integrity_rate"] > fifo["data_integrity_rate"]
    assert proposed["p0_mean_position"] < fifo["p0_mean_position"]
    assert proposed["mttr_minutes_mean_overall"] is not None
    assert proposed["mttr_minutes_p99_overall"] is not None
    assert fifo["mttr_minutes_mean_overall"] is None
    assert proposed["p0_deadline_success_rate"] >= fifo["p0_deadline_success_rate"]
    assert len(results["trials"]) == len(CONFIGURATIONS) * 2


def test_evaluation_is_deterministic_with_same_seed():
    a = _small_eval()
    b = _small_eval()
    assert a == b
