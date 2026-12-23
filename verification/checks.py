"""Post-recovery verification on one record.

Checks that a recovered record is structurally valid, keeps its sensitivity
label consistent with its PHI count, and never reaches a destination that the
privacy gate denied.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from privacy.policy import PolicyDecision


@dataclass(frozen=True)
class VerificationResult:
    passed: bool
    checks: dict[str, bool]
    failed: tuple[str, ...]


def _is_true(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes"}
    return bool(value)


def expected_sensitivity(phi_field_count: Any) -> str:
    try:
        n = float(phi_field_count)
    except (TypeError, ValueError):
        return "PHI"
    return "De-identified" if n == 0 else "PHI"


def verify_record(
    after: Mapping[str, Any],
    *,
    before: Mapping[str, Any] | None = None,
    policy: PolicyDecision | None = None,
    delivered: bool = True,
) -> VerificationResult:
    checks: dict[str, bool] = {}

    checks["schema_valid"] = _is_true(after.get("schema_valid", False))

    try:
        comp = float(after.get("completeness_ratio"))
        checks["completeness_in_range"] = 0.0 <= comp <= 1.0 and comp == comp
    except (TypeError, ValueError):
        checks["completeness_in_range"] = False

    label = str(after.get("sensitivity_label", ""))
    checks["sensitivity_matches_phi_count"] = label == expected_sensitivity(after.get("phi_field_count"))

    if before is not None:
        checks["sensitivity_unchanged"] = str(before.get("sensitivity_label", label)) == label
        try:
            checks["phi_count_not_increased"] = float(after.get("phi_field_count", 0)) <= float(
                before.get("phi_field_count", 0)
            )
        except (TypeError, ValueError):
            checks["phi_count_not_increased"] = False
    else:
        checks["sensitivity_unchanged"] = True
        checks["phi_count_not_increased"] = True

    if policy is not None and policy.blocked:
        # A blocked record must never be marked as delivered.
        checks["privacy_policy_respected"] = not delivered
    else:
        checks["privacy_policy_respected"] = True

    failed = tuple(k for k, ok in checks.items() if not ok)
    return VerificationResult(passed=not failed, checks=checks, failed=failed)
