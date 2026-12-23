"""Controlled failure scenarios from the architecture spec.

Every failure class names the pipeline stage, the signal that detects it, the
recovery action and whether the orchestrator may recover it without a human.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class FailureSpec:
    failure_class: str
    stage: str
    detection_signal: str
    recovery_action: str
    auto_recover: bool
    severity: str  # low | medium | high | critical


FAILURE_SPECS: dict[str, FailureSpec] = {
    "network_interruption": FailureSpec(
        "network_interruption",
        "transport",
        "delivery_error in {timeout, connection_reset, network_unreachable}",
        "retry_with_backoff",
        True,
        "medium",
    ),
    "ingestion_failure": FailureSpec(
        "ingestion_failure",
        "ingestion",
        "ingestion_lag_hours > 24 (late or stale arrival)",
        "replay_from_ingestion",
        True,
        "medium",
    ),
    "processing_error": FailureSpec(
        "processing_error",
        "processing",
        "encounter_class_observed == unknown (metadata lost in processing)",
        "replay_from_raw_source",
        True,
        "high",
    ),
    "invalid_format": FailureSpec(
        "invalid_format",
        "validation",
        "schema_valid == False (payload does not parse)",
        "quarantine_and_dlq",
        False,
        "high",
    ),
    "storage_failure": FailureSpec(
        "storage_failure",
        "storage",
        "completeness_ratio < 1 on a known encounter class (partial fetch)",
        "refetch_from_store",
        True,
        "high",
    ),
    "dependency_failure": FailureSpec(
        "dependency_failure",
        "dependency",
        "dependency_error is set (upstream service unavailable)",
        "retry_dependency",
        True,
        "medium",
    ),
    "privacy_violation": FailureSpec(
        "privacy_violation",
        "privacy",
        "direct identifiers present or destination not allowed for PHI",
        "block_and_escalate",
        False,
        "critical",
    ),
}

FAILURE_CLASSES: tuple[str, ...] = tuple(FAILURE_SPECS)

# Phase 1 injection names (pipeline/noise.py) -> Phase 2 failure classes.
PHASE1_TO_FAILURE_CLASS: dict[str, str] = {
    "processing": "processing_error",
    "storage_dependency": "storage_failure",
    "ingestion": "ingestion_failure",
    "invalid_format": "invalid_format",
    "none": "",
}

DELIVERY_ERRORS: frozenset[str] = frozenset({"timeout", "connection_reset", "network_unreachable"})
INGESTION_LAG_THRESHOLD_HOURS = 24.0


def map_phase1_failure(name: str | None) -> str | None:
    """Map a Phase 1 simulated_failure_class value to a Phase 2 failure class."""
    if name is None:
        return None
    mapped = PHASE1_TO_FAILURE_CLASS.get(str(name).strip().lower())
    return mapped or None
