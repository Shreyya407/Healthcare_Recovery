import dataclasses

import pytest

from orchestrator.router import ReplayConfig, ai_prioritized_replay
from privacy.policy import DataRequest, PolicyDecision, PrivacyPolicyGate


def make_request(**overrides):
    base = dict(
        message_id="m1",
        sensitivity_label="PHI",
        destination="internal_clinical",
        iam_role="clinical-recovery-agent",
        encryption="AES-256-KMS",
        kms_key_id="alias/hc-recovery-local",
        contains_direct_identifiers=False,
    )
    base.update(overrides)
    return DataRequest(**base)


def test_allowed_request_passes():
    decision = PrivacyPolicyGate().evaluate(make_request())
    assert decision.allowed and decision.reasons == ()


@pytest.mark.parametrize(
    "overrides,reason",
    [
        ({"destination": "research"}, "destination_not_allowed_for_sensitivity"),
        ({"sensitivity_label": "PHI", "destination": "analytics"}, "destination_not_allowed_for_sensitivity"),
        ({"iam_role": "guest"}, "iam_role_not_allowed"),
        ({"encryption": "none"}, "encryption_required"),
        ({"kms_key_id": None}, "kms_key_required"),
        ({"contains_direct_identifiers": True}, "direct_identifiers_present"),
        ({"sensitivity_label": "Unknown"}, "unknown_sensitivity_label"),
    ],
)
def test_policy_violations_are_blocked(overrides, reason):
    decision = PrivacyPolicyGate().evaluate(make_request(**overrides))
    assert not decision.allowed
    assert reason in decision.reasons


def test_deidentified_can_go_to_research():
    decision = PrivacyPolicyGate().evaluate(
        make_request(sensitivity_label="De-identified", destination="research")
    )
    assert decision.allowed


def test_gate_cannot_be_overridden_by_keyword():
    gate = PrivacyPolicyGate()
    with pytest.raises(TypeError):
        gate.evaluate(make_request(), override=True)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        gate.evaluate(make_request(), True)  # type: ignore[misc]
    with pytest.raises(TypeError):
        gate.evaluate({"override": True, "sensitivity_label": "PHI"})  # type: ignore[arg-type]


def test_decision_is_immutable():
    decision = PolicyDecision(allowed=False, reasons=("destination_not_allowed_for_sensitivity",))
    with pytest.raises(dataclasses.FrozenInstanceError):
        decision.allowed = True  # type: ignore[misc]


def test_priority_or_ml_output_cannot_deliver_blocked_message():
    msg = {
        "message_id": "m-priv",
        "fifo_sequence": 1,
        "sensitivity_label": "PHI",
        "features": {
            "encounter_class_observed": "emergency",
            "vital_abnormality_score": 1.0,
            "schema_valid": True,
            "completeness_ratio": 1.0,
        },
        "contains_direct_identifiers": True,
    }
    cfg = ReplayConfig(destination="research")
    results, metrics = ai_prioritized_replay(
        [msg], cfg=cfg, urgency_fn=lambda f: "P0"  # highest possible urgency
    )
    assert metrics.delivered == 0
    assert metrics.privacy_blocked == 1
    assert results[0].outcome == "blocked_privacy"
    assert results[0].recovery_action == "block_and_escalate"
