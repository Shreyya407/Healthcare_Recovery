"""Lambda 3: Deterministic 7-class failure detection and recovery planning.

Reuses ``detection.detectors.detect_failure`` and ``recovery.plans.plan_recovery``.
Reads only observed features and operational telemetry (never ground truth).
"""

from __future__ import annotations

from typing import Any, Mapping

from cloud_pipeline.adapters import CloudResources
from cloud_pipeline.contracts import strip_evaluation_fields, validate_record_envelope
from detection.detectors import detect_failure
from privacy.policy import PolicyDecision
from recovery.plans import plan_recovery


def _policy_from_event(event: Mapping[str, Any]) -> PolicyDecision | None:
    priv = event.get("privacy")
    if not isinstance(priv, Mapping):
        return None
    allowed = bool(priv.get("allowed", False))
    reasons = tuple(str(r) for r in (priv.get("reasons") or ()))
    version = str(priv.get("policy_version") or "privacy-gate-v1")
    return PolicyDecision(allowed=allowed, reasons=reasons, policy_version=version)


def handle(
    event: Mapping[str, Any],
    context: Any = None,
    *,
    resources: CloudResources | None = None,
) -> dict[str, Any]:
    res = resources or CloudResources.from_aws_env(component="detection_lambda")
    env = validate_record_envelope(event)
    record_id = env["record_id"]

    safe_view = strip_evaluation_fields(env)
    observed = dict(safe_view.get("features") or {})
    for key in ("privacy_breach", "contains_direct_identifiers", "delivery_error", "dependency_error", "ingestion_lag_hours"):
        if key in safe_view and safe_view[key] is not None:
            if key == "ingestion_lag_hours" and key in observed and observed[key] is not None:
                try:
                    observed[key] = max(float(observed[key]), float(safe_view[key]))
                except (TypeError, ValueError):
                    observed[key] = safe_view[key]
            elif key in ("privacy_breach", "contains_direct_identifiers"):
                observed[key] = bool(observed.get(key)) or bool(safe_view[key])
            else:
                observed[key] = safe_view[key]

    detection = detect_failure(observed)
    policy = _policy_from_event(env)
    plan = plan_recovery(detection, policy)

    # Privacy violation always maps to block_and_escalate.
    failure_class = detection.failure_class
    if policy is not None and policy.blocked:
        failure_class = "privacy_violation"

    res.state_repo.update_status(
        record_id,
        {
            "execution_id": env["execution_id"],
            "failure_class": failure_class or "none",
            "failure_detected": bool(failure_class),
            "failure_severity": detection.severity if failure_class != "privacy_violation" else "critical",
            "recovery_action": plan.action,
            "auto_recover": plan.auto_recover,
            "max_attempts": plan.max_attempts,
        },
    )
    if failure_class:
        res.metrics.put_metric(
            "FailureDetected",
            1.0,
            dimensions={"FailureClass": failure_class},
        )
    res.logger.info(
        "failure_detection_completed",
        record_id=record_id,
        execution_id=env["execution_id"],
        failure_class=failure_class or "none",
        recovery_action=plan.action,
        auto_recover=plan.auto_recover,
    )

    out = dict(env)
    out["detection"] = {
        "detected": bool(failure_class),
        "failure_class": failure_class,
        "severity": "critical" if failure_class == "privacy_violation" else detection.severity,
        "evidence": dict(detection.evidence),
    }
    out["recovery_plan"] = {
        "action": plan.action,
        "auto_recover": plan.auto_recover,
        "max_attempts": plan.max_attempts,
        "reason": plan.reason,
    }
    out["failure_class"] = failure_class
    out["recovery_action"] = plan.action
    out["auto_recover"] = plan.auto_recover
    return out


def lambda_handler(event: Mapping[str, Any], context: Any = None) -> dict[str, Any]:
    return handle(event, context)
