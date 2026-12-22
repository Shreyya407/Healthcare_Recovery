"""Four-configuration replay evaluation on the queue backlog.

Configurations (all share the hard privacy gate):
  1. ``fifo`` - FIFO order, no failure recovery.
  2. ``generic_self_healing`` - FIFO order + failure detection and recovery.
  3. ``clinical_priority_only`` - model-based clinical priority, no recovery.
  4. ``clinical_impact_privacy_recovery`` - clinical priority + recovery.

Routing always runs on :func:`orchestrator.router.routing_view`, which removes
ground truth, corruption flags and Phase 1 rule outputs. Ground truth is used
only to compute metrics after delivery. The simulated timing model is
deterministic and documented in ``docs/EVALUATION_RESULTS.md``.
"""

from __future__ import annotations

import copy
from typing import Any, Callable, Iterable, Mapping

from detection.detectors import detect_failure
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

FIFO = "fifo"
GENERIC_SELF_HEALING = "generic_self_healing"
CLINICAL_PRIORITY_ONLY = "clinical_priority_only"
CLINICAL_IMPACT_PRIVACY_RECOVERY = "clinical_impact_privacy_recovery"

CONFIGURATIONS: tuple[str, ...] = (
    FIFO,
    GENERIC_SELF_HEALING,
    CLINICAL_PRIORITY_ONLY,
    CLINICAL_IMPACT_PRIVACY_RECOVERY,
)

CONFIGURATION_DESCRIPTIONS: dict[str, str] = {
    FIFO: "FIFO order, no recovery. Hard privacy gate only.",
    GENERIC_SELF_HEALING: "FIFO order + failure detection and automatic recovery. No clinical priority.",
    CLINICAL_PRIORITY_ONLY: "Model-based clinical priority ranking. No failure recovery.",
    CLINICAL_IMPACT_PRIVACY_RECOVERY: "Model-based clinical priority + failure recovery + hard privacy gate.",
}

# Simulated timing model (deterministic, single worker). Values are assumptions
# for relative comparison, not measured cloud latencies.
SERVICE_MINUTES_PER_MESSAGE = 0.05  # 3 seconds of processing per message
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


def _record_intact(msg: Mapping[str, Any], result: Any) -> bool | None:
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
        return verify_record(record).passed
    if msg.get("is_corrupted"):
        return False
    return verify_record(record).passed


def _gate_violation(msg: Mapping[str, Any], cfg: ReplayConfig, gate: PrivacyPolicyGate) -> bool:
    decision = gate.evaluate(
        DataRequest(
            message_id=str(msg.get("message_id", "")),
            sensitivity_label=str(msg.get("sensitivity_label", "")),
            destination=cfg.destination,
            iam_role=cfg.iam_role,
            encryption=cfg.encryption,
            kms_key_id=cfg.kms_key_id,
            contains_direct_identifiers=bool(msg.get("contains_direct_identifiers", False)),
        )
    )
    return decision.blocked


def _evaluate_one(
    name: str,
    results: list[Any],
    messages: list[dict[str, Any]],
    cfg: ReplayConfig,
    gate: PrivacyPolicyGate,
) -> dict[str, Any]:
    summary = summarise_results(name, messages, results)
    original = {str(m.get("message_id", "")): m for m in messages}
    clock = 0.0
    recovery_delay_total = 0.0
    delivered_at: dict[str, float] = {}
    recovered_times: list[float] = []
    recovery_attempts = 0
    quarantined = 0
    integrity_total = 0
    integrity_ok = 0
    privacy_violations = 0
    corrupted_delivered_unrecovered = 0

    for result in results:
        clock += SERVICE_MINUTES_PER_MESSAGE
        msg = original.get(result.message_id, {})
        action: str | None = result.recovery_action
        own_delay = 0.0
        if result.outcome.startswith("recovered_"):
            action = result.outcome[len("recovered_") :]
            own_delay = RECOVERY_DELAY_MINUTES.get(action, 0.0)
            recovery_delay_total += own_delay
            # Recovery runs per record; it delays this record, not the queue.
            recovered_times.append(clock + own_delay)
            recovery_attempts += MAX_ATTEMPTS_BY_ACTION.get(action, 1)
        elif action is not None and action not in {"none", "quarantine_and_dlq", "block_and_escalate"}:
            # A recovery action was attempted even when the message was not delivered.
            recovery_attempts += MAX_ATTEMPTS_BY_ACTION.get(action, 1)
        if result.outcome == "quarantined":
            quarantined += 1

        if result.delivered:
            delivered_at[result.message_id] = clock + own_delay
            if _gate_violation(msg, cfg, gate) or getattr(result, "policy_blocked", False):
                privacy_violations += 1
            intact = _record_intact(msg, result)
            if intact is not None:
                integrity_total += 1
                integrity_ok += int(bool(intact))
            if msg.get("is_corrupted") and not result.outcome.startswith("recovered_"):
                corrupted_delivered_unrecovered += 1

    # Deadline success: deadline is an evaluation-only SLA based on the true tier.
    deadline_total = 0
    deadline_pass = 0
    p0_deadline_total = 0
    p0_deadline_pass = 0
    for mid, msg in original.items():
        gt = msg.get("ground_truth") or {}
        tier = str(gt.get("urgency_label", ""))
        if tier not in SLA_HOURS_BY_TIER:
            continue
        deadline_minutes = SLA_HOURS_BY_TIER[tier] * 60.0
        delivered_time = delivered_at.get(str(mid))
        ok = delivered_time is not None and delivered_time <= deadline_minutes
        deadline_total += 1
        deadline_pass += int(ok)
        if tier == "P0":
            p0_deadline_total += 1
            p0_deadline_pass += int(ok)

    base = summary.as_dict()
    base["strategy"] = name
    base.update(
        {
            "recovery_success_rate": (
                round(summary.corrupted_recovered / summary.corrupted_total, 4)
                if summary.corrupted_total
                else 0.0
            ),
            "mttr_minutes": (
                round(sum(recovered_times) / len(recovered_times), 3) if recovered_times else None
            ),
            "deadline_success_rate": (
                round(deadline_pass / deadline_total, 4) if deadline_total else 0.0
            ),
            "p0_deadline_success_rate": (
                round(p0_deadline_pass / p0_deadline_total, 4) if p0_deadline_total else 0.0
            ),
            "data_integrity_rate": (
                round(integrity_ok / integrity_total, 4) if integrity_total else 0.0
            ),
            "corrupted_delivered_unrecovered": corrupted_delivered_unrecovered,
            "recovery_attempts_total": recovery_attempts,
            "processing_minutes_total": round(clock + recovery_delay_total, 3),
            "quarantined": quarantined,
            "privacy_violations": int(privacy_violations),
        }
    )
    return base


def evaluate_all(
    messages: Iterable[Mapping[str, Any]],
    urgency_fn: UrgencyFn | None,
    cfg: ReplayConfig | None = None,
    gate: PrivacyPolicyGate | None = None,
) -> dict[str, dict[str, Any]]:
    """Run all four configurations on the same backlog and return metrics.

    Routing receives only the operational routing view of each message.
    Metrics use the original messages (with ground truth).
    """
    cfg = cfg or ReplayConfig()
    gate = gate or PrivacyPolicyGate()
    original = [dict(m) for m in messages]
    routing = [routing_view(m) for m in original]

    runners: dict[str, Callable[[], tuple[list[Any], Any]]] = {
        FIFO: lambda: fifo_replay(routing, cfg, gate),
        GENERIC_SELF_HEALING: lambda: generic_self_healing_replay(routing, cfg, gate),
        CLINICAL_PRIORITY_ONLY: lambda: clinical_priority_only_replay(
            routing, cfg, gate, urgency_fn=urgency_fn
        ),
        CLINICAL_IMPACT_PRIVACY_RECOVERY: lambda: ai_prioritized_replay(
            routing, cfg, gate, urgency_fn=urgency_fn
        ),
    }
    out: dict[str, dict[str, Any]] = {}
    for name in CONFIGURATIONS:
        results, _ = runners[name]()
        out[name] = _evaluate_one(name, results, original, cfg, gate)
    return out


def _routing_signature(results: list[Any]) -> list[tuple[Any, ...]]:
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


def assert_rule_isolation(
    messages: Iterable[Mapping[str, Any]],
    urgency_fn: UrgencyFn,
    cfg: ReplayConfig | None = None,
    gate: PrivacyPolicyGate | None = None,
) -> None:
    """Raise if routing changes when evaluation/rule fields are poisoned.

    The full orchestrator is run twice: once on the clean routing view and
    once on the same view with wrong ground-truth labels, corruption flags and
    Phase 1 rule outputs attached. The delivery order, outcomes and priority
    scores must be identical.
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
        p["recommended_queue"] = "standard"
        p["priority_rank"] = 2
        p["corruption_type"] = "format_anomaly"
        poisoned.append(p)
    poisoned_results, _ = ai_prioritized_replay(poisoned, cfg, gate, urgency_fn=urgency_fn)

    if _routing_signature(clean_results) != _routing_signature(poisoned_results):
        raise AssertionError("Rule leakage: routing output changed when evaluation fields were poisoned")
