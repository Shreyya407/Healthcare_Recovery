"""Recovery plan for one message.

A denied privacy decision always wins: the record is blocked and escalated,
never retried automatically, whatever the failure class or priority score.
"""

from __future__ import annotations

from dataclasses import dataclass

from detection.catalog import FAILURE_SPECS
from detection.detectors import Detection
from privacy.policy import PolicyDecision

MAX_ATTEMPTS_BY_ACTION: dict[str, int] = {
    "none": 0,
    "retry_with_backoff": 3,
    "replay_from_ingestion": 2,
    "replay_from_raw_source": 1,
    "refetch_from_store": 2,
    "retry_dependency": 3,
    "quarantine_and_dlq": 0,
    "block_and_escalate": 0,
}


@dataclass(frozen=True)
class RecoveryPlan:
    action: str
    auto_recover: bool
    max_attempts: int
    reason: str


def plan_recovery(detection: Detection, policy: PolicyDecision | None = None) -> RecoveryPlan:
    """Choose the recovery action. Policy denial overrides everything."""
    if policy is not None and policy.blocked:
        return RecoveryPlan(
            action="block_and_escalate",
            auto_recover=False,
            max_attempts=0,
            reason="privacy_policy_denied:" + ",".join(policy.reasons),
        )
    if detection.failure_class is None:
        return RecoveryPlan(action="none", auto_recover=True, max_attempts=0, reason="no_failure")

    spec = FAILURE_SPECS[detection.failure_class]
    return RecoveryPlan(
        action=spec.recovery_action,
        auto_recover=spec.auto_recover,
        max_attempts=MAX_ATTEMPTS_BY_ACTION.get(spec.recovery_action, 1),
        reason=spec.detection_signal,
    )
