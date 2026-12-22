"""Queue replay: FIFO baseline vs AI-prioritized recovery.

Both replays read the same SQS-style backlog (queue_backlog.jsonl) and use the
same hard privacy gate. The FIFO baseline delivers in fifo_sequence order and
has no failure recovery. The AI path runs, in this fixed order:

  1. privacy gate (hard, never bypassed),
  2. failure detection + recovery plan,
  3. clinical priority score on the observed features,
  4. delivery in priority order.

Ground-truth fields (``ground_truth``) are read only for metrics after
delivery. Routing never reads them.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from detection.detectors import detect_failure
from pipelines.features import REQUIRED_FEATURES
from priority.scoring import PriorityInput, PriorityResult, rank_messages
from privacy.policy import DataRequest, PolicyDecision, PrivacyPolicyGate
from recovery.plans import plan_recovery

UrgencyFn = Callable[[Mapping[str, Any]], str]


@dataclass(frozen=True)
class ReplayConfig:
    destination: str = "internal_clinical"
    iam_role: str = "clinical-recovery-agent"
    encryption: str = "AES-256-KMS"
    kms_key_id: str = "alias/hc-recovery-local"
    now_utc: str = "2026-01-02T00:00:00Z"


@dataclass
class DeliveryResult:
    message_id: str
    fifo_sequence: int
    outcome: str
    delivered: bool
    position: int | None = None
    priority: PriorityResult | None = None
    failure_class: str | None = None
    recovery_action: str | None = None
    policy_reasons: tuple[str, ...] = ()


@dataclass
class ReplayMetrics:
    strategy: str
    total: int = 0
    delivered: int = 0
    p0_total: int = 0
    p0_delivered: int = 0
    p0_mean_position: float | None = None
    p0_max_position: int | None = None
    p0_in_first_100: int = 0
    corrupted_total: int = 0
    corrupted_recovered: int = 0
    corrupted_failed: int = 0
    privacy_blocked: int = 0
    outcomes: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "strategy": self.strategy,
            "total": self.total,
            "delivered": self.delivered,
            "p0_total": self.p0_total,
            "p0_delivered": self.p0_delivered,
            "p0_mean_position": self.p0_mean_position,
            "p0_max_position": self.p0_max_position,
            "p0_in_first_100": self.p0_in_first_100,
            "corrupted_total": self.corrupted_total,
            "corrupted_recovered": self.corrupted_recovered,
            "corrupted_failed": self.corrupted_failed,
            "privacy_blocked": self.privacy_blocked,
            "outcomes": dict(sorted(self.outcomes.items())),
        }


def load_messages(path: str | Path) -> list[dict[str, Any]]:
    """Read a queue_backlog.jsonl file."""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Queue backlog not found: {p}")
    out: list[dict[str, Any]] = []
    with p.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def heuristic_urgency(features: Mapping[str, Any]) -> str:
    """Fallback tier from observed features (no model). Used without a model."""
    enc_class = str(features.get("encounter_class_observed", "")).strip().lower()
    try:
        vas = float(features.get("vital_abnormality_score", 0.0) or 0.0)
    except (TypeError, ValueError):
        vas = 0.0
    if enc_class in {"emergency", "inpatient"} or vas >= 0.999:
        return "P0"
    if enc_class in {"urgentcare", "snf", "hospice"} or vas > 0.0:
        return "P1"
    return "P2"


def _message_features(msg: Mapping[str, Any]) -> dict[str, Any]:
    feats = dict(msg.get("features") or {})
    for key in ("schema_valid", "completeness_ratio"):
        if key not in feats and key in msg:
            feats[key] = msg[key]
    return feats


def _policy_request(msg: Mapping[str, Any], cfg: ReplayConfig) -> DataRequest:
    feats = _message_features(msg)
    return DataRequest(
        message_id=str(msg.get("message_id", "")),
        sensitivity_label=str(msg.get("sensitivity_label", "")),
        destination=cfg.destination,
        iam_role=cfg.iam_role,
        encryption=cfg.encryption,
        kms_key_id=cfg.kms_key_id,
        contains_direct_identifiers=bool(msg.get("contains_direct_identifiers", False)),
    )


def _ground_truth_tier(msg: Mapping[str, Any]) -> str:
    gt = msg.get("ground_truth") or {}
    return str(gt.get("urgency_label", ""))


def _summarise(
    strategy: str,
    messages: list[dict[str, Any]],
    results: list[DeliveryResult],
) -> ReplayMetrics:
    m = ReplayMetrics(strategy=strategy, total=len(messages))
    gt_by_id = {str(msg.get("message_id")): msg for msg in messages}
    for r in results:
        m.outcomes[r.outcome] = m.outcomes.get(r.outcome, 0) + 1
        if r.delivered:
            m.delivered += 1
        if r.outcome == "blocked_privacy":
            m.privacy_blocked += 1

    p0_positions: list[int] = []
    for r in results:
        msg = gt_by_id.get(r.message_id, {})
        tier = _ground_truth_tier(msg)
        if tier == "P0":
            m.p0_total += 1
            if r.delivered:
                m.p0_delivered += 1
                if r.position is not None:
                    p0_positions.append(r.position)
                    if r.position <= 100:
                        m.p0_in_first_100 += 1
        if msg.get("is_corrupted"):
            m.corrupted_total += 1
            if r.delivered and r.outcome.startswith("recovered"):
                m.corrupted_recovered += 1
            elif not r.delivered:
                m.corrupted_failed += 1

    if p0_positions:
        m.p0_mean_position = round(sum(p0_positions) / len(p0_positions), 3)
        m.p0_max_position = max(p0_positions)
    return m


def fifo_replay(
    messages: Iterable[Mapping[str, Any]],
    cfg: ReplayConfig | None = None,
    gate: PrivacyPolicyGate | None = None,
) -> tuple[list[DeliveryResult], ReplayMetrics]:
    """Baseline: consume in fifo_sequence order, no failure recovery."""
    cfg = cfg or ReplayConfig()
    gate = gate or PrivacyPolicyGate()
    msgs = sorted((dict(m) for m in messages), key=lambda m: int(m.get("fifo_sequence", 0)))

    results: list[DeliveryResult] = []
    delivered_position = 0
    for msg in msgs:
        policy = gate.evaluate(_policy_request(msg, cfg))
        if policy.blocked:
            results.append(
                DeliveryResult(
                    message_id=str(msg.get("message_id", "")),
                    fifo_sequence=int(msg.get("fifo_sequence", 0)),
                    outcome="blocked_privacy",
                    delivered=False,
                    policy_reasons=policy.reasons,
                )
            )
            continue
        feats = _message_features(msg)
        schema_ok = str(feats.get("schema_valid", True)).strip().lower() not in {"false", "0", "no"}
        delivered_position += 1
        results.append(
            DeliveryResult(
                message_id=str(msg.get("message_id", "")),
                fifo_sequence=int(msg.get("fifo_sequence", 0)),
                outcome="delivered" if schema_ok else "failed_invalid_payload",
                delivered=schema_ok,
                position=delivered_position,
            )
        )
    return results, _summarise("fifo", msgs, results)


def ai_prioritized_replay(
    messages: Iterable[Mapping[str, Any]],
    cfg: ReplayConfig | None = None,
    gate: PrivacyPolicyGate | None = None,
    urgency_fn: UrgencyFn | None = None,
) -> tuple[list[DeliveryResult], ReplayMetrics]:
    """AI path: hard privacy gate, detection, recovery, priority ranking."""
    cfg = cfg or ReplayConfig()
    gate = gate or PrivacyPolicyGate()
    urgency_fn = urgency_fn or heuristic_urgency
    msgs = sorted((dict(m) for m in messages), key=lambda m: int(m.get("fifo_sequence", 0)))

    immediate: dict[str, DeliveryResult] = {}
    candidates: list[tuple[str, PriorityInput]] = []
    input_by_id: dict[str, PriorityInput] = {}

    for msg in msgs:
        mid = str(msg.get("message_id", ""))
        seq = int(msg.get("fifo_sequence", 0))

        policy = gate.evaluate(_policy_request(msg, cfg))
        if policy.blocked:
            immediate[mid] = DeliveryResult(
                message_id=mid,
                fifo_sequence=seq,
                outcome="blocked_privacy",
                delivered=False,
                failure_class="privacy_violation",
                recovery_action="block_and_escalate",
                policy_reasons=policy.reasons,
            )
            continue

        feats = _message_features(msg)
        detection = detect_failure(feats)
        plan = plan_recovery(detection, policy)
        if not plan.auto_recover:
            immediate[mid] = DeliveryResult(
                message_id=mid,
                fifo_sequence=seq,
                outcome="quarantined",
                delivered=False,
                failure_class=detection.failure_class,
                recovery_action=plan.action,
            )
            continue

        tier = urgency_fn(feats)
        p_input = PriorityInput(
            urgency=tier,
            severity=detection.severity,
            deadline_utc=msg.get("deadline_utc"),
            wait_time_hours=0.0,
            dependency_count=int(msg.get("dependency_count", 0) or 0),
        )
        input_by_id[mid] = p_input
        candidates.append((mid, p_input))

    ranked = rank_messages(candidates, cfg.now_utc)
    meta = {str(m.get("message_id")): m for m in msgs}

    results: list[DeliveryResult] = []
    position = 0
    for mid, p_res in ranked:
        msg = meta.get(mid, {})
        feats = _message_features(msg)
        detection = detect_failure(feats)
        outcome = "delivered"
        if detection.detected:
            outcome = "recovered_" + str(plan_recovery(detection).action)
        position += 1
        results.append(
            DeliveryResult(
                message_id=mid,
                fifo_sequence=int(msg.get("fifo_sequence", 0)),
                outcome=outcome,
                delivered=True,
                position=position,
                priority=p_res,
                failure_class=detection.failure_class,
                recovery_action=plan_recovery(detection).action if detection.detected else None,
            )
        )
    results.extend(immediate.values())
    results.sort(key=lambda r: (r.position is None, r.position or 0, r.fifo_sequence))
    return results, _summarise("ai_prioritized", msgs, results)


def replay_backlog(
    path: str | Path,
    cfg: ReplayConfig | None = None,
    urgency_fn: UrgencyFn | None = None,
) -> dict[str, Any]:
    """Run both replays on a backlog file and return the metrics side by side."""
    msgs = load_messages(path)
    _, fifo_m = fifo_replay(msgs, cfg)
    _, ai_m = ai_prioritized_replay(msgs, cfg, urgency_fn=urgency_fn)
    return {"fifo": fifo_m.as_dict(), "ai_prioritized": ai_m.as_dict()}
