"""Static infrastructure, IAM least-privilege, KMS, ASL and build-stage tests."""

from __future__ import annotations

from pathlib import Path

from scripts.phase3_build_stage import build_stage
from scripts.phase3_validate_template import (
    load_asl,
    load_template,
    scan_for_hardcoded_secrets,
    validate_asl,
    validate_template_security,
)


def test_sam_template_passes_security_and_architecture_checks():
    tpl = load_template()
    errors = validate_template_security(tpl)
    assert errors == [], f"Template validation errors: {errors}"

    resources = tpl["Resources"]
    for fn_name in (
        "PrivacyCheckFunction",
        "InferenceFunction",
        "DetectionFunction",
        "DispatcherFunction",
        "RecoveryFunction",
        "StatusFunction",
    ):
        assert fn_name in resources
        assert resources[fn_name]["Type"] == "AWS::Serverless::Function"
    assert "RecoveryStateMachine" in resources
    assert "RecoveryDashboard" in resources


def test_step_functions_asl_is_valid_and_complete():
    asl = load_asl()
    errors = validate_asl(asl)
    assert errors == [], f"ASL validation errors: {errors}"
    states = asl["States"]
    assert states["RunPrivacyCheck"]["Type"] == "Task"
    assert states["IsPrivacyAllowed"]["Type"] == "Choice"
    assert states["ExecuteRecoveryFromS3"]["Type"] == "Task"
    assert "Retry" in states["ExecuteRecoveryFromS3"]
    assert "Catch" in states["ExecuteRecoveryFromS3"]


def test_no_hardcoded_aws_credentials_in_phase3_files():
    hits = scan_for_hardcoded_secrets()
    assert hits == [], f"Secret scan hits: {hits}"


def test_build_stage_bundles_runtime_packages_only(tmp_path: Path):
    stage = build_stage(target=tmp_path / "build_code")
    for expected in (
        "cloud_pipeline",
        "detection",
        "orchestrator",
        "pipelines",
        "priority",
        "privacy",
        "recovery",
        "verification",
    ):
        assert (stage / expected).is_dir()
    # Must never include data dumps, model binaries, or tests
    assert not list(stage.rglob("*.csv"))
    assert not list(stage.rglob("*.pkl"))
    assert not (stage / "tests").exists()
