import copy

from orchestrator.evaluation import (
    CLINICAL_IMPACT_PRIVACY_RECOVERY,
    CONFIGURATIONS,
    assert_rule_isolation,
    evaluate_all,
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


def _msg(mid, seq, tier, *, enc="wellness", vas=0.0, schema=True, comp=1.0, corrupted=False, **extra):
    return {
        "message_id": mid,
        "fifo_sequence": seq,
        "sensitivity_label": "PHI",
        "is_corrupted": corrupted,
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
        _msg("m6", 6, "P0", enc="inpatient", vas=0.9, schema=False, corrupted=True),
        _msg("m7", 7, "P1", enc="unknown", vas=0.2, corrupted=True),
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
    results_a, _ = ai_prioritized_replay(msgs)
    ids_a = [r.message_id for r in results_a if r.delivered]

    swapped = copy.deepcopy(msgs)
    for m in swapped:
        m["ground_truth"] = {"urgency_label": "P2"}
    results_b, _ = ai_prioritized_replay(swapped)
    ids_b = [r.message_id for r in results_b if r.delivered]
    assert ids_a == ids_b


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
        "payload": "{big}",
    }
    view = routing_view(msg)
    for key in ("ground_truth", "is_corrupted", "recommended_queue", "priority_rank", "simulated_failure_class", "payload"):
        assert key not in view
    assert view["features"]["encounter_class_observed"] == "wellness"


def test_rule_isolation_check_passes_on_fixture():
    assert_rule_isolation(_messages(), heuristic_urgency)


def test_evaluate_all_four_configurations_and_zero_privacy_violations():
    msgs = _messages() + [_msg("m8", 8, "P0", contains_direct_identifiers=True)]
    results = evaluate_all(msgs, heuristic_urgency)
    assert set(results) == set(CONFIGURATIONS)
    for name in CONFIGURATIONS:
        m = results[name]
        assert m["strategy"] == name
        assert m["privacy_violations"] == 0
        assert m["privacy_blocked"] == 1
    full = results[CLINICAL_IMPACT_PRIVACY_RECOVERY]
    fifo = results["fifo"]
    assert full["corrupted_recovered"] == 1
    assert fifo["corrupted_recovered"] == 0
    assert full["recovery_success_rate"] == 0.5  # m6 quarantined, m7 recovered
    assert full["data_integrity_rate"] > fifo["data_integrity_rate"]
    assert full["p0_mean_position"] < fifo["p0_mean_position"]
    assert full["mttr_minutes"] is not None
    assert fifo["mttr_minutes"] is None
    assert full["corrupted_delivered_unrecovered"] == 0
    assert fifo["corrupted_delivered_unrecovered"] == 1  # m7 delivered unrecovered


def test_evaluate_all_blocks_phi_to_research_with_zero_violations():
    msgs = _messages()
    results = evaluate_all(msgs, heuristic_urgency, cfg=ReplayConfig(destination="research"))
    for name in CONFIGURATIONS:
        m = results[name]
        assert m["delivered"] == 0
        assert m["privacy_blocked"] == len(msgs)
        assert m["privacy_violations"] == 0
