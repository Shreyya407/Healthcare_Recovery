"""Unit tests for Phase 1 labeling rules and audit path scrubbing (no data files)."""

from pipeline.audit import _sanitize
from pipeline.labeling import classify_urgency, count_phi_fields, sensitivity_label


def test_emergency_encounter_is_p0():
    tier, reason = classify_urgency("emergency", {})
    assert tier == "P0"
    assert reason == "encounter_class:emergency"


def test_critical_vital_is_p0():
    tier, reason = classify_urgency("wellness", {"heart_rate": 150.0})
    assert tier == "P0"
    assert "critical_vital" in reason


def test_urgent_class_is_p1():
    tier, _ = classify_urgency("urgentcare", {})
    assert tier == "P1"


def test_routine_visit_is_p2():
    tier, reason = classify_urgency("wellness", {})
    assert tier == "P2"
    assert reason == "routine"


def test_phi_count_and_sensitivity_label():
    assert count_phi_fields({}) == 0
    assert sensitivity_label(0) == "De-identified"
    assert count_phi_fields({"FIRST": "A", "LAST": "B", "SSN": "1"}) == 3
    assert sensitivity_label(3) == "PHI"


def test_sanitize_removes_machine_paths():
    assert "Alice" not in _sanitize(r"C:\Users\Alice\secret.txt")
    assert "alice" not in _sanitize("/home/alice/secret.txt")
    assert _sanitize("repo/relative/file.py") == "repo/relative/file.py"
