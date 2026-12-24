"""Lambda 1 (Security Gate): Hard fail-closed privacy policy check.

Reuses ``privacy.policy.PrivacyPolicyGate`` verbatim. There is no override
parameter and no ML score can bypass a denied decision.
"""

from __future__ import annotations

from typing import Any, Mapping

from cloud_pipeline.adapters import CloudResources
from cloud_pipeline.contracts import STATUS_PRIVACY_BLOCKED, validate_record_envelope
from privacy.policy import DataRequest, PrivacyPolicyGate


_DEFAULT_GATE = PrivacyPolicyGate()


def handle(
    event: Mapping[str, Any],
    context: Any = None,
    *,
    resources: CloudResources | None = None,
) -> dict[str, Any]:
    res = resources or CloudResources.from_aws_env(component="privacy_lambda")
    cfg = res.config
    env = validate_record_envelope(event)
    record_id = env["record_id"]

    # Check both top-level and observed features for direct-identifier flag.
    feats = dict(env.get("features") or {})
    has_direct = bool(
        env.get("contains_direct_identifiers", False)
        or feats.get("contains_direct_identifiers", False)
    )
    privacy_breach = bool(env.get("privacy_breach", False) or feats.get("privacy_breach", False))

    req = DataRequest(
        message_id=record_id,
        sensitivity_label=str(env.get("sensitivity_label", "")),
        destination=str(env.get("destination", cfg.default_destination)),
        iam_role=str(env.get("iam_role", cfg.iam_role)),
        encryption=str(env.get("encryption", cfg.encryption)),
        kms_key_id=env.get("kms_key_id", cfg.kms_key_id),
        contains_direct_identifiers=has_direct,
    )
    # Positional-only call preserves fail-closed guarantee.
    decision = _DEFAULT_GATE.evaluate(req)
    reasons = list(decision.reasons)
    if privacy_breach and "privacy_breach_signal" not in reasons:
        reasons.append("privacy_breach_signal")
    allowed = decision.allowed and not privacy_breach

    privacy_payload = {
        "allowed": allowed,
        "blocked": not allowed,
        "reasons": reasons,
        "policy_version": decision.policy_version,
        "checked_destination": req.destination,
        "checked_iam_role": req.iam_role,
        "checked_encryption": req.encryption,
    }
    res.metrics.put_metric(
        "PrivacyAllowed" if allowed else "PrivacyBlocked",
        1.0,
        dimensions={"Sensitivity": req.sensitivity_label or "unknown"},
    )
    if not allowed:
        res.state_repo.update_status(
            record_id,
            {
                "execution_id": env["execution_id"],
                "status": STATUS_PRIVACY_BLOCKED,
                "privacy_allowed": False,
                "privacy_reasons": reasons,
                "failure_class": "privacy_violation",
                "recovery_action": "block_and_escalate",
            },
        )
        res.logger.warning(
            "privacy_policy_blocked",
            record_id=record_id,
            execution_id=env["execution_id"],
            reasons=reasons,
        )
    else:
        res.logger.info(
            "privacy_policy_allowed",
            record_id=record_id,
            execution_id=env["execution_id"],
            policy_version=decision.policy_version,
        )

    out = dict(env)
    out["privacy"] = privacy_payload
    out["privacy_allowed"] = allowed
    return out


def lambda_handler(event: Mapping[str, Any], context: Any = None) -> dict[str, Any]:
    return handle(event, context)
