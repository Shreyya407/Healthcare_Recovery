"""Phase 3: AWS Cloud Integration for Healthcare_Recovery.

Reuses Phase 2 ML urgency scoring, failure detection, deterministic priority
scoring, fail-closed privacy gate, recovery planning and verification without
modifying any Phase 1 or Phase 2 module.

All data processed by this package must be synthetic (Synthea).
No AWS credentials are ever hardcoded; AWS clients rely solely on the
standard AWS SDK credential chain (IAM execution roles in Lambda, SSO/profile
locally).
"""

__all__ = [
    "adapters",
    "config",
    "contracts",
    "ingestion",
    "local_runner",
    "telemetry",
]
