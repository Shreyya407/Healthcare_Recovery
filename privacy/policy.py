"""Hard privacy policy gate for data delivery.

The gate is a pure function of a frozen :class:`DataRequest`. It takes no
model score, no LLM text and no override argument, so no upstream component
can bypass a denial. A denied request is blocked before any delivery,
whatever the clinical priority says.

Rules (all must pass):
  1. IAM role must be on the least-privilege allow list.
  2. Destination must be allowed for the record's sensitivity label.
  3. Encryption must be the required KMS scheme and a key id must be present.
  4. Records with direct identifiers are never deliverable.
  5. Unknown sensitivity labels are denied (fail closed).
"""

from __future__ import annotations

from dataclasses import dataclass

POLICY_VERSION = "privacy-gate-v1"

REQUIRED_ENCRYPTION = "AES-256-KMS"
ALLOWED_IAM_ROLES: frozenset[str] = frozenset({"pipeline-processor", "clinical-recovery-agent"})
ALLOWED_DESTINATIONS: dict[str, frozenset[str]] = {
    "PHI": frozenset({"internal_clinical"}),
    "De-identified": frozenset({"internal_clinical", "research", "analytics"}),
}


@dataclass(frozen=True)
class DataRequest:
    message_id: str
    sensitivity_label: str
    destination: str
    iam_role: str
    encryption: str
    kms_key_id: str | None = None
    contains_direct_identifiers: bool = False


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    reasons: tuple[str, ...]
    policy_version: str = POLICY_VERSION

    @property
    def blocked(self) -> bool:
        return not self.allowed


class PrivacyPolicyGate:
    """Fail-closed gate. Do not subclass it or add an override path."""

    def evaluate(self, request: DataRequest, /) -> PolicyDecision:
        # Positional-only: calls such as evaluate(req, override=True) raise
        # TypeError instead of silently changing the outcome.
        if not isinstance(request, DataRequest):
            raise TypeError("PrivacyPolicyGate.evaluate accepts only a DataRequest")

        reasons: list[str] = []
        label = str(request.sensitivity_label or "").strip()
        role = str(request.iam_role or "").strip()
        dest = str(request.destination or "").strip()

        if role not in ALLOWED_IAM_ROLES:
            reasons.append("iam_role_not_allowed")

        if label not in ALLOWED_DESTINATIONS:
            reasons.append("unknown_sensitivity_label")
        elif dest not in ALLOWED_DESTINATIONS[label]:
            reasons.append("destination_not_allowed_for_sensitivity")

        if str(request.encryption or "") != REQUIRED_ENCRYPTION:
            reasons.append("encryption_required")
        if not str(request.kms_key_id or "").strip():
            reasons.append("kms_key_required")

        if request.contains_direct_identifiers:
            reasons.append("direct_identifiers_present")

        return PolicyDecision(allowed=not reasons, reasons=tuple(reasons))
