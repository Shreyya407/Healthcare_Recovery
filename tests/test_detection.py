import pytest

from detection.catalog import FAILURE_CLASSES, map_phase1_failure
from detection.detectors import detect_failure
from privacy.policy import DataRequest, PrivacyPolicyGate
from recovery.plans import plan_recovery
from verification.checks import expected_sensitivity, verify_record


@pytest.mark.parametrize(
    "message,expected",
    [
        ({"privacy_breach": True}, "privacy_violation"),
        ({"contains_direct_identifiers": True}, "privacy_violation"),
        ({"schema_valid": False}, "invalid_format"),
        ({"encounter_class_observed": "unknown", "schema_valid": True}, "processing_error"),
        ({"encounter_class_observed": "emergency", "completeness_ratio": 0.8}, "storage_failure"),
        ({"delivery_error": "timeout"}, "network_interruption"),
        ({"dependency_error": "lab-service-503"}, "dependency_failure"),
        ({"ingestion_lag_hours": 48}, "ingestion_failure"),
    ],
)
def test_each_failure_class_is_detected(message, expected):
    det = detect_failure(message)
    assert det.failure_class == expected
    assert det.failure_class in FAILURE_CLASSES


def test_clean_message_has_no_failure():
    det = detect_failure(
        {
            "schema_valid": True,
            "encounter_class_observed": "emergency",
            "completeness_ratio": 1.0,
            "ingestion_lag_hours": 1.0,
        }
    )
    assert not det.detected
    assert det.auto_recover


def test_detector_ignores_ground_truth_fields():
    msg = {
        "schema_valid": True,
        "encounter_class_observed": "wellness",
        "completeness_ratio": 1.0,
        "ground_truth": {"urgency_label": "P0"},
        "is_corrupted": True,
        "simulated_failure_class": "invalid_format",
    }
    assert not detect_failure(msg).detected


def test_privacy_denial_overrides_recovery_plan():
    req = DataRequest(
        message_id="m1",
        sensitivity_label="PHI",
        destination="research",
        iam_role="clinical-recovery-agent",
        encryption="AES-256-KMS",
        kms_key_id="alias/k",
    )
    decision = PrivacyPolicyGate().evaluate(req)
    plan = plan_recovery(detect_failure({"schema_valid": False}), decision)
    assert plan.action == "block_and_escalate"
    assert not plan.auto_recover
    assert "privacy_policy_denied" in plan.reason


def test_invalid_format_is_quarantined_not_auto_recovered():
    plan = plan_recovery(detect_failure({"schema_valid": False}))
    assert plan.action == "quarantine_and_dlq"
    assert not plan.auto_recover


def test_processing_error_auto_recovers():
    plan = plan_recovery(detect_failure({"encounter_class_observed": "unknown"}))
    assert plan.action == "replay_from_raw_source"
    assert plan.auto_recover
    assert plan.max_attempts >= 1


def test_phase1_failure_mapping():
    assert map_phase1_failure("format_anomaly") is None
    assert map_phase1_failure("processing") == "processing_error"
    assert map_phase1_failure("storage_dependency") == "storage_failure"
    assert map_phase1_failure("none") is None


def test_verification_checks():
    good = {
        "schema_valid": True,
        "completeness_ratio": 1.0,
        "sensitivity_label": "PHI",
        "phi_field_count": 25,
    }
    assert expected_sensitivity(25) == "PHI"
    assert expected_sensitivity(0) == "De-identified"
    assert verify_record(good).passed

    bad = dict(good, sensitivity_label="De-identified")
    assert not verify_record(bad).passed
    assert "sensitivity_matches_phi_count" in verify_record(bad).failed

    blocked = PrivacyPolicyGate().evaluate(
        DataRequest("m1", "PHI", "research", "clinical-recovery-agent", "AES-256-KMS", "alias/k")
    )
    res = verify_record(good, policy=blocked, delivered=True)
    assert not res.passed
    assert "privacy_policy_respected" in res.failed
    assert verify_record(good, policy=blocked, delivered=False).checks["privacy_policy_respected"]
