"""Deterministic failure detection on a queue message.

The detector reads only observed features and monitoring telemetry. It never
reads ground-truth fields (``ground_truth``, ``is_corrupted``,
``simulated_failure_class``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from detection.catalog import (
    DELIVERY_ERRORS,
    FAILURE_SPECS,
    INGESTION_LAG_THRESHOLD_HOURS,
)


@dataclass(frozen=True)
class Detection:
    failure_class: str | None
    evidence: dict[str, Any] = field(default_factory=dict)

    @property
    def detected(self) -> bool:
        return self.failure_class is not None

    @property
    def auto_recover(self) -> bool:
        if self.failure_class is None:
            return True
        return FAILURE_SPECS[self.failure_class].auto_recover

    @property
    def severity(self) -> str:
        if self.failure_class is None:
            return "low"
        return FAILURE_SPECS[self.failure_class].severity


def _is_false(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"false", "0", "no"}
    return value is False or value == 0


def _num(value: Any) -> float | None:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if f == f else None  # NaN -> None


def detect_failure(message: Mapping[str, Any]) -> Detection:
    """Detect the failure class of one message. First matching rule wins."""
    # 1. Privacy signal: never treated as a retryable data error.
    if message.get("privacy_breach") or message.get("contains_direct_identifiers"):
        return Detection("privacy_violation", {"privacy_signal": True})

    # 2. Payload does not parse.
    if "schema_valid" in message and _is_false(message.get("schema_valid")):
        return Detection("invalid_format", {"schema_valid": False})

    # 3. Metadata lost in processing.
    enc_class = str(message.get("encounter_class_observed", "")).strip().lower()
    if enc_class == "unknown":
        return Detection("processing_error", {"encounter_class_observed": "unknown"})

    # 4. Partial record on a known class -> storage/dependency fetch loss.
    completeness = _num(message.get("completeness_ratio"))
    if completeness is not None and completeness < 1.0:
        return Detection("storage_failure", {"completeness_ratio": completeness})

    # 5. Transport failure reported by the delivery layer.
    delivery = str(message.get("delivery_error") or "").strip().lower()
    if delivery in DELIVERY_ERRORS:
        return Detection("network_interruption", {"delivery_error": delivery})

    # 6. Upstream dependency unavailable.
    if message.get("dependency_error"):
        return Detection("dependency_failure", {"dependency_error": str(message.get("dependency_error"))})

    # 7. Late or stale arrival.
    lag = _num(message.get("ingestion_lag_hours"))
    if lag is not None and lag > INGESTION_LAG_THRESHOLD_HOURS:
        return Detection("ingestion_failure", {"ingestion_lag_hours": lag})

    return Detection(None, {})
