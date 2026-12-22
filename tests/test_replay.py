import copy

from orchestrator.router import ai_prioritized_replay, fifo_replay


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
