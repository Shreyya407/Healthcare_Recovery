"""Repeated-trial evaluation of the four Phase 2 recovery configurations.

Methodology configurations:
  (i)   ``fifo_baseline`` - arrival order, no recovery, no privacy gate.
  (ii)  ``generic_self_healing`` - FIFO order + failure detection and recovery,
        no clinical priority, no privacy gate.
  (iii) ``clinical_priority_only`` - ML urgency + deterministic clinical
        priority score, no recovery, no privacy gate.
  (iv)  ``proposed_framework`` - ML urgency + clinical-impact priority score +
        failure detection/recovery + hard privacy policy gate.

Routing always receives :func:`orchestrator.router.routing_view`, which removes
ground truth, corruption flags, Phase 1 rule outputs and benchmark truth. The
trained model predicts urgency only from observed features. Ground truth is read
only after delivery to compute metrics.

The benchmark runs repeated trials on the same workload and failure schedule.
Only timing jitter changes between trials (seeded by seed + trial + message id),
so the timing distribution is deterministic and reproducible. The resource
budget is identical for all configurations: one processing step per message and
the per-action retry limit in ``recovery.plans.MAX_ATTEMPTS_BY_ACTION``.
"""

from __future__ import annotations

import copy
import hashlib
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping

import numpy as np

from detection.catalog import FAILURE_SPECS, INGESTION_LAG_THRESHOLD_HOURS
from orchestrator.benchmark import FAILURE_CLASS_ORDER
from orchestrator.router import (
    ReplayConfig,
    UrgencyFn,
    ai_prioritized_replay,
    clinical_priority_only_replay,
    fifo_replay,
    generic_self_healing_replay,
    routing_view,
    summarise_results,
)
from privacy.policy import DataRequest, PrivacyPolicyGate
from recovery.plans import MAX_ATTEMPTS_BY_ACTION
from verification.checks import verify_record

FIFO_BASELINE = "fifo_baseline"
GENERIC_SELF_HEALING = "generic_self_healing"
CLINICAL_PRIORITY_ONLY = "clinical_priority_only"
PROPOSED_FRAMEWORK = "proposed_framework"

CONFIGURATIONS: tuple[str, ...] = (
    FIFO_BASELINE,
    GENERIC_SELF_HEALING,
    CLINICAL_PRIORITY_ONLY,
    PROPOSED_FRAMEWORK,
)

CONFIGURATION_DESCRIPTIONS: dict[str, str] = {
    FIFO_BASELINE: "Arrival order, no recovery, no privacy gate.",
    GENERIC_SELF_HEALING: "FIFO order + detection/recovery, no clinical priority, no privacy gate.",
    CLINICAL_PRIORITY_ONLY: "ML urgency + deterministic priority score, no recovery, no privacy gate.",
    PROPOSED_FRAMEWORK: "ML urgency + clinical-impact priority + detection/recovery + hard privacy gate.",
}

# Simulated timing model (deterministic, single worker). Per-trial jitter is a
# fixed fraction so repeated trials share workload and failure schedule.
SERVICE_MINUTES_PER_MESSAGE = 0.05  # 3 s per message
TIMING_JITTER_FRACTION = 0.20
DEFAULT_TRIALS = 5
DEFAULT_SEED = 42
SLA_HOURS_BY_TIER: dict[str, float] = {"P0": 1.0, "P1": 1.5, "P2": 4.0}
RECOVERY_DELAY_MINUTES: dict[str, float] = {
    "retry_with_backoff": 3.0,
    "replay_from_ingestion": 2.0,
    "replay_from_raw_source": 2.0,
    "refetch_from_store": 2.0,
    "retry_dependency": 3.0,
    "quarantine_and_dlq": 0.0,
    "block_and_escalate": 0.0,
    "none": 0.0,
}


def _gate_request(msg: Mapping[str, Any], cfg: ReplayConfig) -> DataRequest:
    return DataRequest(
        message_id=str(msg.get("message_id", "")),
        sensitivity_label=str(msg.get("sensitivity_label", "")),
        destination=str(msg.get("destination", cfg.destination)),
        iam_role=str(msg.get("iam_role", cfg.iam_role)),
        encryption=str(msg.get("encryption", cfg.encryption)),
        kms_key_id=msg.get("kms_key_id", cfg.kms_key_id),
        contains_direct_identifiers=bool(msg.get("contains_direct_identifiers", False)),
    )


def _gate_blocks(msg: Mapping[str, Any], cfg: ReplayConfig, gate: PrivacyPolicyGate) -> bool:
    return gate.evaluate(_gate_request(msg, cfg)).blocked


def _lag_over_threshold(msg: Mapping[str, Any]) -> bool:
    """True when observed ingestion-lag telemetry is over the 24 h threshold."""
    try:
        lag = float((msg.get("features") or {}).get("ingestion_lag_hours"))
    except (TypeError, ValueError):
        return False
    return lag > INGESTION_LAG_THRESHOLD_HOURS


def _payload_checksum_ok(msg: Mapping[str, Any]) -> bool:
    """Transport checksum check when payload text and hash are present."""
    payload = msg.get("payload")
    stored = msg.get("payload_sha256")
    if isinstance(payload, str) and stored:
        return hashlib.sha256(payload.encode("utf-8")).hexdigest() == stored
    return True


def _record_intact(
    msg: Mapping[str, Any], result: Any, failure_class: str | None = None
) -> bool | None:
    """True/False for delivered records; None when the record was not delivered."""
    if not result.delivered:
        return None
    features = dict(msg.get("features") or {})
    record = {
        **features,
        "sensitivity_label": msg.get("sensitivity_label"),
    }
    if result.outcome.startswith("recovered_"):
        # Recovery restores a complete, parseable record from the source.
        record["schema_valid"] = True
        record["completeness_ratio"] = 1.0
        return verify_record(record).passed and _payload_checksum_ok(msg)
    if msg.get("is_corrupted") or failure_class:
        return False
    return verify_record(record).passed and _payload_checksum_ok(msg)


def _jitter(seed: int, trial: int, msg_id: str, purpose: str) -> float:
    digest = hashlib.sha256(f"{seed}:{trial}:{msg_id}:{purpose}".encode("utf-8")).hexdigest()
    unit = int(digest[:12], 16) / float(16**12)  # [0, 1)
    return 1.0 + (2.0 * unit - 1.0) * TIMING_JITTER_FRACTION


def _recovery_attempts(results: list[Any]) -> int:
    attempts = 0
    for result in results:
        action = result.recovery_action
        if action and action not in {"none", "quarantine_and_dlq", "block_and_escalate"}:
            attempts += MAX_ATTEMPTS_BY_ACTION.get(action, 1)
    return attempts


def _ordered_results(name: str, routing: list[dict[str, Any]], cfg: ReplayConfig, gate: PrivacyPolicyGate, urgency_fn: UrgencyFn | None):
    if name == FIFO_BASELINE:
        return fifo_replay(routing, cfg, gate, enforce_privacy=False)
    if name == GENERIC_SELF_HEALING:
        return generic_self_healing_replay(routing, cfg, gate, enforce_privacy=False)
    if name == CLINICAL_PRIORITY_ONLY:
        return clinical_priority_only_replay(
            routing, cfg, gate, urgency_fn=urgency_fn, enforce_privacy=False
        )
    if name == PROPOSED_FRAMEWORK:
        return ai_prioritized_replay(routing, cfg, gate, urgency_fn=urgency_fn, enforce_privacy=True)
    raise ValueError(f"Unknown configuration: {name}")


def _detection_rates(results: list[Any], truth: Mapping[str, str]) -> dict[str, Any]:
    by_id = {r.message_id: r for r in results}
    per_class: dict[str, dict[str, Any]] = {}
    total = detected = 0
    for cls in FAILURE_CLASS_ORDER:
        ids = [mid for mid, expected in truth.items() if expected == cls]
        hits = sum(1 for mid in ids if by_id.get(mid) is not None and by_id[mid].failure_class == cls)
        per_class[cls] = {
            "total": len(ids),
            "detected": hits,
            "rate": round(hits / len(ids), 4) if ids else 0.0,
        }
        total += len(ids)
        detected += hits
    return {
        "overall_total": total,
        "overall_detected": detected,
        "overall_rate": round(detected / total, 4) if total else 0.0,
        "by_class": per_class,
    }


def _simulate_trial(
    results: list[Any],
    original: Mapping[str, Mapping[str, Any]],
    truth: Mapping[str, str],
    *,
    seed: int,
    trial: int,
) -> dict[str, Any]:
    clock = 0.0
    delivered_at: dict[str, float] = {}
    recovered_times: list[float] = []
    p0_recovered_times: list[float] = []

    for result in results:
        msg_id = result.message_id
        msg = original.get(msg_id, {})
        clock += SERVICE_MINUTES_PER_MESSAGE * _jitter(seed, trial, msg_id, "service")
        own_delay = 0.0
        action = result.recovery_action
        if result.outcome.startswith("recovered_"):
            action = result.outcome[len("recovered_") :]
            own_delay = RECOVERY_DELAY_MINUTES.get(action, 0.0) * _jitter(
                seed, trial, msg_id, "recovery"
            )
        if result.delivered:
            delivered_at[msg_id] = clock + own_delay
            if msg_id in truth and result.outcome.startswith("recovered_"):
                completion = clock + own_delay
                recovered_times.append(completion)
                tier = str((msg.get("ground_truth") or {}).get("urgency_label", ""))
                if tier == "P0":
                    p0_recovered_times.append(completion)

    deadline_total = deadline_ok = 0
    p0_total = p0_ok = 0
    for msg_id, msg in original.items():
        tier = str((msg.get("ground_truth") or {}).get("urgency_label", ""))
        if tier not in SLA_HOURS_BY_TIER:
            continue
        deadline_minutes = SLA_HOURS_BY_TIER[tier] * 60.0
        delivered_time = delivered_at.get(str(msg_id))
        ok = delivered_time is not None and delivered_time <= deadline_minutes
        deadline_total += 1
        deadline_ok += int(ok)
        if tier == "P0":
            p0_total += 1
            p0_ok += int(ok)

    def _pct(values: list[float], q: float) -> float | None:
        if not values:
            return None
        return round(float(np.percentile(values, q)), 3)

    def _mean(values: list[float]) -> float | None:
        if not values:
            return None
        return round(float(sum(values) / len(values)), 3)

    return {
        "mttr_minutes_overall": _mean(recovered_times),
        "mttr_p99_overall": _pct(recovered_times, 99),
        "mttr_minutes_p0": _mean(p0_recovered_times),
        "mttr_p99_p0": _pct(p0_recovered_times, 99),
        "recovered_times": recovered_times,
        "p0_recovered_times": p0_recovered_times,
        "deadline_success_rate": round(deadline_ok / deadline_total, 4) if deadline_total else 0.0,
        "p0_deadline_success_rate": round(p0_ok / p0_total, 4) if p0_total else 0.0,
        "p0_sla_violation_rate": round(1.0 - (p0_ok / p0_total), 4) if p0_total else 0.0,
    }


MULTISEED_METRICS: tuple[str, ...] = (
    "mttr_minutes_mean_overall",
    "mttr_minutes_p99_overall",
    "mttr_minutes_mean_p0",
    "mttr_minutes_p99_p0",
    "deadline_success_rate",
    "p0_deadline_success_rate",
    "p0_sla_violation_rate",
    "recovery_success_rate",
    "data_integrity_rate",
    "checksum_match_rate",
    "privacy_blocked",
    "privacy_violations",
    "needs_review_total",
    "p0_mean_position",
    "p0_in_first_100",
    "recovery_attempts_total",
    "processing_steps_per_message",
)


def summarise_multiseed(
    per_seed: Mapping[int, Mapping[str, Any]],
    *,
    configurations: Iterable[str] = CONFIGURATIONS,
    metrics: Iterable[str] = MULTISEED_METRICS,
) -> dict[str, Any]:
    """Aggregate per-seed evaluation results into mean, std and 95% CI.

    ``per_seed`` maps seed -> result dict from :func:`evaluate_benchmark`.
    For each configuration and metric: mean, sample std, 95% CI half-width
    (normal approximation, None when fewer than two seeds), min and max.
    Privacy violations also report the total and an all-zero flag.
    """
    seeds = sorted(int(s) for s in per_seed)
    out: dict[str, Any] = {"seeds": seeds, "n_seeds": len(seeds), "configs": {}}
    for name in configurations:
        per_metric: dict[str, dict[str, Any]] = {}
        for key in metrics:
            vals = [
                per_seed[s]["configs"][name].get(key)
                for s in seeds
                if per_seed[s]["configs"][name].get(key) is not None
            ]
            nums = [float(v) for v in vals]
            n = len(nums)
            if n == 0:
                per_metric[key] = {
                    "n": 0,
                    "mean": None,
                    "std": None,
                    "ci95_half_width": None,
                    "min": None,
                    "max": None,
                }
                continue
            mean = float(np.mean(nums))
            std = float(np.std(nums, ddof=1)) if n > 1 else None
            half = float(1.96 * std / np.sqrt(n)) if std is not None else None
            per_metric[key] = {
                "n": n,
                "mean": round(mean, 4),
                "std": round(std, 4) if std is not None else None,
                "ci95_half_width": round(half, 4) if half is not None else None,
                "ci95_low": round(mean - half, 4) if half is not None else None,
                "ci95_high": round(mean + half, 4) if half is not None else None,
                "min": round(min(nums), 4),
                "max": round(max(nums), 4),
            }
            if key == "privacy_violations":
                per_metric[key]["total"] = int(sum(nums))
                per_metric[key]["all_zero"] = all(v == 0 for v in nums)
        out["configs"][name] = {"metrics": per_metric}
    return out


def evaluate_benchmark(
    messages: Iterable[Mapping[str, Any]],
    meta: Mapping[str, Any],
    urgency_fn: UrgencyFn | None,
    *,
    trials: int = DEFAULT_TRIALS,
    seed: int = DEFAULT_SEED,
    cfg: ReplayConfig | None = None,
    gate: PrivacyPolicyGate | None = None,
    run_metadata: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Run all four configurations over repeated trials and return metrics."""
    if trials < 1:
        raise ValueError("trials must be >= 1")
    cfg = cfg or ReplayConfig()
    gate = gate or PrivacyPolicyGate()
    original = [dict(m) for m in messages]
    original_by_id = {str(m.get("message_id", "")): m for m in original}
    routing = [routing_view(m) for m in original]
    truth: dict[str, str] = dict(meta["truth"])

    auto_recoverable = {
        mid for mid, cls in truth.items() if FAILURE_SPECS.get(cls) and FAILURE_SPECS[cls].auto_recover
    }
    base_corrupted_ids = {
        str(m.get("message_id", "")) for m in original if m.get("is_corrupted")
    }
    stale_ids = sorted(
        mid
        for mid, ctype in (meta.get("corrupted_types") or {}).items()
        if ctype == "stale_timestamp"
    )
    stale_with_lag = [mid for mid in stale_ids if _lag_over_threshold(original_by_id.get(mid, {}))]

    configs: dict[str, dict[str, Any]] = {}
    trial_rows: list[dict[str, Any]] = []

    for name in CONFIGURATIONS:
        results, _ = _ordered_results(name, routing, cfg, gate, urgency_fn)
        by_id = {r.message_id: r for r in results}
        delivered_ids = {r.message_id for r in results if r.delivered}
        recovered_ids = {
            r.message_id
            for r in results
            if r.delivered and r.outcome.startswith("recovered_") and r.message_id in truth
        }

        # privacy evaluation: check the gate on every delivered message
        privacy_blocked = sum(1 for r in results if r.outcome == "blocked_privacy")
        privacy_violations = 0
        for r in results:
            if r.delivered:
                msg = original_by_id.get(r.message_id, {})
                if _gate_blocks(msg, cfg, gate) or getattr(r, "policy_blocked", False):
                    privacy_violations += 1
        if name == PROPOSED_FRAMEWORK and privacy_violations != 0:
            raise AssertionError(
                f"Privacy violations detected in {name}: {privacy_violations}"
            )

        # data integrity
        integrity_checks: list[bool] = []
        checksum_checks: list[bool] = []
        recovered_verified = 0
        for r in results:
            if not r.delivered:
                continue
            msg = original_by_id.get(r.message_id, {})
            intact = _record_intact(msg, r, truth.get(r.message_id))
            checksum_ok = _payload_checksum_ok(msg)
            integrity_checks.append(bool(intact))
            checksum_checks.append(checksum_ok)
            if r.outcome.startswith("recovered_") and intact:
                recovered_verified += 1

        detection = _detection_rates(results, truth)
        summary = summarise_results(name, original, results)
        attempts = _recovery_attempts(results)
        stale_detected = sum(
            1
            for mid in stale_ids
            if by_id.get(mid) is not None and by_id[mid].failure_class == "ingestion_failure"
        )

        trial_metrics: list[dict[str, Any]] = []
        all_recovered_times: list[float] = []
        all_p0_recovered_times: list[float] = []
        for trial in range(trials):
            sim = _simulate_trial(results, original_by_id, truth, seed=seed, trial=trial)
            all_recovered_times.extend(sim["recovered_times"])
            all_p0_recovered_times.extend(sim["p0_recovered_times"])
            row = {
                "configuration": name,
                "trial": trial,
                "mttr_minutes_overall": sim["mttr_minutes_overall"],
                "mttr_p99_overall": sim["mttr_p99_overall"],
                "mttr_minutes_p0": sim["mttr_minutes_p0"],
                "mttr_p99_p0": sim["mttr_p99_p0"],
                "deadline_success_rate": sim["deadline_success_rate"],
                "p0_deadline_success_rate": sim["p0_deadline_success_rate"],
                "p0_sla_violation_rate": sim["p0_sla_violation_rate"],
                "recovery_success_rate": (
                    round(len(recovered_ids) / len(auto_recoverable), 4) if auto_recoverable else 0.0
                ),
                "data_integrity_rate": (
                    round(sum(integrity_checks) / len(integrity_checks), 4)
                    if integrity_checks
                    else 0.0
                ),
                "checksum_match_rate": (
                    round(sum(checksum_checks) / len(checksum_checks), 4)
                    if checksum_checks
                    else 0.0
                ),
                "recovered_records": len(recovered_ids),
                "recovered_verified_records": recovered_verified,
                "privacy_violations": privacy_violations,
                "privacy_blocked": privacy_blocked,
                "detection_rate_overall": detection["overall_rate"],
                "recovery_attempts_total": attempts,
                "processing_steps_total": len(original) + attempts,
                "processing_steps_per_message": round((len(original) + attempts) / len(original), 4)
                if original
                else 0.0,
                "retries_per_message": round(attempts / len(original), 4) if original else 0.0,
            }
            trial_metrics.append(row)
            trial_rows.append(row)

        def _mean_key(key: str) -> float | None:
            vals = [m[key] for m in trial_metrics if m[key] is not None]
            return round(float(sum(vals) / len(vals)), 4) if vals else None

        configs[name] = {
            "configuration": name,
            "description": CONFIGURATION_DESCRIPTIONS[name],
            "trials": trials,
            "total_messages": len(original),
            "delivered": len(delivered_ids),
            "p0_total": summary.p0_total,
            "p0_delivered": summary.p0_delivered,
            "p0_mean_position": summary.p0_mean_position,
            "p0_in_first_100": summary.p0_in_first_100,
            "corrupted_base_total": len(base_corrupted_ids),
            "failure_total": len(truth),
            "auto_recoverable_total": len(auto_recoverable),
            "recovered_records": len(recovered_ids),
            "recovered_verified_records": recovered_verified,
            "recovery_success_rate": (
                round(len(recovered_ids) / len(auto_recoverable), 4) if auto_recoverable else 0.0
            ),
            "mttr_minutes_mean_overall": _mean_key("mttr_minutes_overall"),
            "mttr_minutes_p99_overall": (
                round(float(np.percentile(all_recovered_times, 99)), 3)
                if all_recovered_times
                else None
            ),
            "mttr_minutes_mean_p0": _mean_key("mttr_minutes_p0"),
            "mttr_minutes_p99_p0": (
                round(float(np.percentile(all_p0_recovered_times, 99)), 3)
                if all_p0_recovered_times
                else None
            ),
            "deadline_success_rate": _mean_key("deadline_success_rate"),
            "p0_deadline_success_rate": _mean_key("p0_deadline_success_rate"),
            "p0_sla_violation_rate": _mean_key("p0_sla_violation_rate"),
            "data_integrity_rate": _mean_key("data_integrity_rate"),
            "checksum_match_rate": _mean_key("checksum_match_rate"),
            "privacy_blocked": privacy_blocked,
            "privacy_violations": privacy_violations,
            "needs_review_total": summary.needs_review_total,
            "detection_rate_overall": detection["overall_rate"],
            "detection_overall_detected": detection["overall_detected"],
            "detection_overall_total": detection["overall_total"],
            "detection_by_class": detection["by_class"],
            "stale_corrupted_total": len(stale_ids),
            "stale_with_lag_telemetry_total": len(stale_with_lag),
            "stale_detected_total": stale_detected,
            "recovery_attempts_total": attempts,
            "processing_steps_total": len(original) + attempts,
            "processing_steps_per_message": round((len(original) + attempts) / len(original), 4)
            if original
            else 0.0,
            "retries_per_message": round(attempts / len(original), 4) if original else 0.0,
        }

    meta_out: dict[str, Any] = {
        "seed": int(seed),
        "trials": int(trials),
        "workload_messages": len(original),
    }
    if run_metadata:
        meta_out.update({str(k): v for k, v in run_metadata.items()})
    meta_out["seed"] = int(seed)
    return {"configs": configs, "trials": trial_rows, "run_metadata": meta_out}


def assert_rule_isolation(
    messages: Iterable[Mapping[str, Any]],
    urgency_fn: UrgencyFn,
    cfg: ReplayConfig | None = None,
    gate: PrivacyPolicyGate | None = None,
) -> None:
    """Raise if routing changes when evaluation/rule/benchmark fields are poisoned.

    The full orchestrator runs twice: once on the clean routing view and once
    with wrong ground-truth labels, corruption flags, benchmark truth and Phase
    1 rule outputs attached. Delivery order, outcomes and priority scores must
    be identical.
    """
    cfg = cfg or ReplayConfig()
    gate = gate or PrivacyPolicyGate()
    views = [routing_view(m) for m in messages]

    clean_results, _ = ai_prioritized_replay(views, cfg, gate, urgency_fn=urgency_fn)

    poisoned: list[dict[str, Any]] = []
    for view in views:
        p = copy.deepcopy(view)
        p["ground_truth"] = {"urgency_label": "P2", "urgency_reason": "routine"}
        p["is_corrupted"] = True
        p["simulated_failure_class"] = "invalid_format"
        p["expected_failure_class"] = "privacy_violation"
        p["recommended_queue"] = "standard"
        p["priority_rank"] = 2
        p["corruption_type"] = "format_anomaly"
        poisoned.append(p)
    poisoned_results, _ = ai_prioritized_replay(poisoned, cfg, gate, urgency_fn=urgency_fn)

    def _sig(results: list[Any]) -> list[tuple[Any, ...]]:
        return [
            (
                r.message_id,
                r.outcome,
                bool(r.delivered),
                r.position,
                round(r.priority.score, 6) if r.priority is not None else None,
            )
            for r in results
        ]

    if _sig(clean_results) != _sig(poisoned_results):
        raise AssertionError("Rule leakage: routing output changed when evaluation fields were poisoned")
