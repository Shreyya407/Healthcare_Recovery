"""Deterministic Phase 2 benchmark workload.

Starts from the Phase 1 queue backlog (3,000 messages, 72 corrupted). The base
backlog covers four failure classes: processing_error, storage_failure,
ingestion_failure and invalid_format. The benchmark adds observed telemetry for
the remaining three classes on the same workload:

  * network_interruption: ``delivery_error`` in timeout/connection_reset/
    network_unreachable.
  * dependency_failure (resource unavailability): ``dependency_error`` =
    resource_unavailable.
  * privacy_violation: ``privacy_breach = True`` plus unauthorized delivery
    attributes (PHI to research destination, or encryption = none).

It also injects policy-only privacy violations (unauthorized destination or
unencrypted payload, with no ``privacy_breach`` flag). These messages are clean
operationally. Only the Proposed Framework privacy gate blocks them; the other
configurations deliver them and the evaluator counts privacy violations.

Selection and order use SHA-256 of (seed, purpose, message_id), so the workload
and failure schedule are identical across configurations and trials.

``meta`` is evaluation-only truth and must never reach routing:
  * ``truth``: message_id -> expected failure class (7-class detection truth)
  * ``corrupted_types``: message_id -> Phase 1 corruption type
  * ``policy_violation_ids``: message ids with injected policy violations
"""

from __future__ import annotations

import copy
import hashlib
from typing import Any, Iterable, Mapping

from detection.catalog import INGESTION_LAG_THRESHOLD_HOURS, map_phase1_failure

DEFAULT_INJECTIONS: dict[str, int] = {
    "network": 20,
    "dependency": 20,
    "privacy": 20,
    "policy": 15,
}

FAILURE_CLASS_ORDER: tuple[str, ...] = (
    "network_interruption",
    "storage_failure",
    "ingestion_failure",
    "processing_error",
    "invalid_format",
    "dependency_failure",
    "privacy_violation",
)

FAILURE_CLASS_LABELS: dict[str, str] = {
    "network_interruption": "network interruption",
    "storage_failure": "storage failure",
    "ingestion_failure": "ingestion failure",
    "processing_error": "processing error",
    "invalid_format": "invalid format",
    "dependency_failure": "resource unavailability (dependency)",
    "privacy_violation": "privacy violation",
}


def _hash_hex(*parts: Any) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()


def _hash_int(*parts: Any) -> int:
    return int(_hash_hex(*parts)[:12], 16)


def _mid(msg: Mapping[str, Any]) -> str:
    return str(msg.get("message_id", ""))


def build_benchmark_workload(
    messages: Iterable[Mapping[str, Any]],
    *,
    seed: int = 42,
    injections: Mapping[str, int] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return (benchmark messages, evaluation-only truth metadata)."""
    counts = dict(DEFAULT_INJECTIONS)
    if injections:
        counts.update({k: int(v) for k, v in injections.items()})

    msgs = [copy.deepcopy(dict(m)) for m in messages]
    truth: dict[str, str] = {}
    corrupted_types: dict[str, str] = {}

    # --- 1. base backlog: add observed telemetry, keep 4 base classes ------
    for msg in msgs:
        mid = _mid(msg)
        feats = dict(msg.get("features") or {})
        # Normal arrivals have a small lag (1.00-6.99 h). Phase 1 queue export
        # already supplies ingestion_lag_hours; fill it only when absent.
        if "ingestion_lag_hours" not in feats:
            feats["ingestion_lag_hours"] = round(
                1.0 + (_hash_int(seed, "lag", mid) % 600) / 100.0, 2
            )
        expected: str | None = None
        if msg.get("is_corrupted"):
            sim_class = str(msg.get("simulated_failure_class") or "")
            expected = map_phase1_failure(sim_class)
            ctype = str(msg.get("corruption_type") or "")
            if not ctype:
                ctype = {
                    "processing": "masked_encounter_class",
                    "storage_dependency": "vital_dropout",
                    "ingestion": "stale_timestamp",
                    "invalid_format": "format_anomaly",
                }.get(sim_class, "")
            if ctype:
                corrupted_types[mid] = ctype
            if expected == "ingestion_failure":
                # Late/stale arrival telemetry (48-167 h lag). Keep exported
                # telemetry when it is already over the threshold.
                try:
                    exported_lag = float(feats.get("ingestion_lag_hours"))
                except (TypeError, ValueError):
                    exported_lag = 0.0
                if exported_lag <= INGESTION_LAG_THRESHOLD_HOURS:
                    feats["ingestion_lag_hours"] = float(
                        48 + (_hash_int(seed, "ingest", mid) % 120)
                    )
        msg["features"] = feats
        if expected:
            truth[mid] = expected

    # --- 2. deterministic injection sets on clean messages -----------------
    used: set[str] = set()

    def pick(count: int, purpose: str) -> list[dict[str, Any]]:
        pool = [m for m in msgs if not m.get("is_corrupted") and _mid(m) not in used]
        pool.sort(key=lambda m: _hash_hex(seed, purpose, _mid(m)))
        chosen = pool[:count]
        used.update(_mid(m) for m in chosen)
        return chosen

    for i, msg in enumerate(pick(counts["network"], "network")):
        msg["features"]["delivery_error"] = ("timeout", "connection_reset", "network_unreachable")[
            i % 3
        ]
        truth[_mid(msg)] = "network_interruption"

    for msg in pick(counts["dependency"], "dependency"):
        msg["features"]["dependency_error"] = "resource_unavailable"
        truth[_mid(msg)] = "dependency_failure"

    for msg in pick(counts["privacy"], "privacy"):
        msg["features"]["privacy_breach"] = True
        msg["encryption"] = "none"
        msg["kms_key_id"] = None
        if str(msg.get("sensitivity_label", "")) == "PHI":
            msg["destination"] = "research"
        truth[_mid(msg)] = "privacy_violation"

    policy_ids: list[str] = []
    for msg in pick(counts["policy"], "policy"):
        msg["encryption"] = "none"
        msg["kms_key_id"] = None
        if str(msg.get("sensitivity_label", "")) == "PHI":
            msg["destination"] = "research"
        policy_ids.append(_mid(msg))

    meta: dict[str, Any] = {
        "seed": seed,
        "total": len(msgs),
        "base_corrupted": sum(1 for m in msgs if m.get("is_corrupted")),
        "injections": counts,
        "truth": truth,
        "corrupted_types": corrupted_types,
        "stale_corrupted_ids": sorted(
            mid for mid, ctype in corrupted_types.items() if ctype == "stale_timestamp"
        ),
        "policy_violation_ids": sorted(policy_ids),
    }
    return msgs, meta


def detection_truth_counts(meta: Mapping[str, Any]) -> dict[str, int]:
    """Count messages per expected failure class."""
    counts: dict[str, int] = {cls: 0 for cls in FAILURE_CLASS_ORDER}
    for cls in meta["truth"].values():
        counts[cls] = counts.get(cls, 0) + 1
    return counts
