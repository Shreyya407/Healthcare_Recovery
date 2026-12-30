"""Queue replay: FIFO baseline, self-healing, clinical priority and full orchestrator.

All replays read the same SQS-style backlog (queue_backlog.jsonl) and use the
same hard privacy gate. Configurations:

  * ``fifo_replay``: consume in fifo_sequence order, no failure recovery.
  * ``generic_self_healing_replay``: FIFO order, failure detection + recovery
    plans, no clinical priority.
  * ``clinical_priority_only_replay``: clinical priority ranking, no recovery.
  * ``ai_prioritized_replay``: privacy gate -> failure detection -> recovery
    plan -> model-based clinical priority ranking -> delivery.

Routing reads only operational fields. Use :func:`routing_view` to remove
evaluation-only fields (``ground_truth``, ``is_corrupted``,
``simulated_failure_class``, ``recommended_queue``, ``priority_rank``) before a
replay. Ground truth is read only for metrics after delivery.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

import pandas as pd

from detection.detectors import detect_failure
from pipelines.features import ENCOUNTER_CLASS_FEATURE
from priority.scoring import PriorityInput, PriorityResult, rank_messages, score_priority
from privacy.policy import DataRequest, PolicyDecision, PrivacyPolicyGate
from recovery.plans import plan_recovery

UrgencyFn = Callable[[Mapping[str, Any]], str]

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MODEL_PATH = ROOT / "artifacts" / "models" / "urgency_model.pkl"

# Fields that must never reach routing logic.
EVALUATION_ONLY_FIELDS: frozenset[str] = frozenset(
    {
        "ground_truth",
        "is_corrupted",
        "simulated_failure_class",
        "recommended_queue",
        "priority_rank",
        "corruption_type",
        "urgency_label",
        "urgency_id",
        "urgency_reason",
        "expected_failure_class",
        "split",
        "payload",
        "payload_text",
        "payload_sha256",
    }
)

# Top-level operational fields kept by routing_view().
ROUTING_TOP_LEVEL_FIELDS: tuple[str, ...] = (
    "message_id",
    "fifo_sequence",
    "sensitivity_label",
    "contains_direct_identifiers",
    "privacy_breach",
    "delivery_error",
    "dependency_error",
    "ingestion_lag_hours",
    "dependency_count",
    "deadline_utc",
    # Per-message delivery policy attributes (used by injected policy tests).
    "destination",
    "iam_role",
    "encryption",
    "kms_key_id",
)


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
    policy_blocked: bool = False
    needs_review: bool = False
    review_reason: str | None = None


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
    privacy_violations: int = 0
    quarantined: int = 0
    needs_review_total: int = 0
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
            "privacy_violations": self.privacy_violations,
            "quarantined": self.quarantined,
            "needs_review_total": self.needs_review_total,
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


def routing_view(msg: Mapping[str, Any]) -> dict[str, Any]:
    """Return only the operational fields that routing may read.

    Removes ground truth, labels, corruption flags and Phase 1 rule outputs.
    """
    view: dict[str, Any] = {k: msg[k] for k in ROUTING_TOP_LEVEL_FIELDS if k in msg}
    feats = dict(msg.get("features") or {})
    for key in EVALUATION_ONLY_FIELDS:
        feats.pop(key, None)
    view["features"] = feats
    view.setdefault("message_id", "")
    view.setdefault("fifo_sequence", 0)
    return view


def heuristic_urgency(features: Mapping[str, Any]) -> str:
    """Fallback tier from observed features (no model). Used without a model."""
    enc_class = str(features.get(ENCOUNTER_CLASS_FEATURE, "")).strip().lower()
    try:
        vas = float(features.get("vital_abnormality_score", 0.0) or 0.0)
    except (TypeError, ValueError):
        vas = 0.0
    if enc_class in {"emergency", "inpatient"} or vas >= 0.999:
        return "P0"
    if enc_class in {"urgentcare", "snf", "hospice"} or vas > 0.0:
        return "P1"
    return "P2"


def model_urgency_fn(model: Any, *, escalate: bool = False) -> UrgencyFn:
    """Wrap a trained model as a feature-mapping -> tier function.

    With ``escalate=True`` the function returns :class:`TierDecision` objects:
    ``needs_review`` rows use the conservative backoff tier (borderline or
    masked P1 -> P0, masked P2 -> P1). Schema, detection and privacy gates run
    before this function and are never changed by escalation.
    """

    cache: dict[Any, Any] = {}

    def _cache_key(features: Mapping[str, Any]) -> tuple[Any, ...]:
        key = []
        for feat in model.feature_names:
            value = features.get(feat)
            try:
                hash(value)
            except TypeError:
                value = repr(value)
            key.append((feat, value))
        return tuple(key)

    def _predict(features: Mapping[str, Any]):
        key = _cache_key(features)
        if key in cache:
            return cache[key]
        row = model.row_from_features(dict(features))
        try:
            df = pd.DataFrame([row])
            if escalate:
                decision = model.predict_uncertainty(df)[0]
                tier = decision.conservative_tier or decision.tier
                if hasattr(model, "predict_uncertainty"):
                    from pipelines.inference import TierDecision

                    out: Any = TierDecision(
                        tier=tier,
                        needs_review=decision.needs_review,
                        reason=decision.reason,
                        conservative_tier=tier,
                    )
                    cache[key] = out
                    return out
                cache[key] = tier
                return tier
            tier = model.predict_tier(df)[0]
        except Exception:
            # Invalid or incomplete observed features fall back to P1 rather
            # than a private rule or ground truth.
            if escalate:
                from pipelines.inference import TierDecision

                out = TierDecision(tier="P1", needs_review=True, reason="prediction_error", conservative_tier="P1")
                cache[key] = out
                return out
            cache[key] = "P1"
            return "P1"
        cache[key] = tier
        return tier

    return _predict


def load_model_urgency_fn(model_path: str | Path | None = None, *, escalate: bool = False) -> UrgencyFn:
    """Load the trained urgency model and return its tier prediction function."""
    from pipelines.inference import UrgencyModel

    path = Path(model_path) if model_path is not None else DEFAULT_MODEL_PATH
    if not path.exists():
        raise FileNotFoundError(f"Urgency model not found: {path}")
    return model_urgency_fn(UrgencyModel.load(path), escalate=escalate)


def _message_features(msg: Mapping[str, Any]) -> dict[str, Any]:
    feats = dict(msg.get("features") or {})
    for key in ("schema_valid", "completeness_ratio", "ingestion_lag_hours"):
        if key not in feats and key in msg:
            feats[key] = msg[key]
    return feats


def _policy_request(msg: Mapping[str, Any], cfg: ReplayConfig) -> DataRequest:
    """Build the policy request. Per-message delivery attributes override cfg."""
    return DataRequest(
        message_id=str(msg.get("message_id", "")),
        sensitivity_label=str(msg.get("sensitivity_label", "")),
        destination=str(msg.get("destination", cfg.destination)),
        iam_role=str(msg.get("iam_role", cfg.iam_role)),
        encryption=str(msg.get("encryption", cfg.encryption)),
        kms_key_id=msg.get("kms_key_id", cfg.kms_key_id),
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
        if r.outcome == "quarantined":
            m.quarantined += 1
        if r.delivered and r.policy_blocked:
            m.privacy_violations += 1

    m.needs_review_total = sum(1 for r in results if r.needs_review)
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


def summarise_results(
    strategy: str,
    messages: Iterable[Mapping[str, Any]],
    results: list[DeliveryResult],
) -> ReplayMetrics:
    """Public wrapper to score delivered results against original messages."""
    return _summarise(strategy, [dict(m) for m in messages], results)


def fifo_replay(
    messages: Iterable[Mapping[str, Any]],
    cfg: ReplayConfig | None = None,
    gate: PrivacyPolicyGate | None = None,
    enforce_privacy: bool = True,
) -> tuple[list[DeliveryResult], ReplayMetrics]:
    """Baseline: consume in fifo_sequence order, no failure recovery."""
    cfg = cfg or ReplayConfig()
    gate = gate or PrivacyPolicyGate()
    msgs = sorted((dict(m) for m in messages), key=lambda m: int(m.get("fifo_sequence", 0)))

    results: list[DeliveryResult] = []
    delivered_position = 0
    for msg in msgs:
        if enforce_privacy:
            policy = gate.evaluate(_policy_request(msg, cfg))
            if policy.blocked:
                results.append(
                    DeliveryResult(
                        message_id=str(msg.get("message_id", "")),
                        fifo_sequence=int(msg.get("fifo_sequence", 0)),
                        outcome="blocked_privacy",
                        delivered=False,
                        policy_reasons=policy.reasons,
                        policy_blocked=True,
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


def _priority_recovery_replay(
    messages: Iterable[Mapping[str, Any]],
    cfg: ReplayConfig,
    gate: PrivacyPolicyGate,
    urgency_fn: UrgencyFn | None,
    *,
    strategy: str,
    priority: bool,
    recover: bool,
    enforce_privacy: bool = True,
) -> tuple[list[DeliveryResult], ReplayMetrics]:
    """Shared engine for the three non-FIFO configurations.

    ``priority`` ranks candidates with the deterministic priority score.
    ``recover`` executes the recovery plan for detected failures.
    """
    fn = urgency_fn or heuristic_urgency
    msgs = sorted((dict(m) for m in messages), key=lambda m: int(m.get("fifo_sequence", 0)))
    meta = {str(m.get("message_id", "")): m for m in msgs}

    immediate: dict[str, DeliveryResult] = {}
    candidates: list[tuple[str, PriorityInput]] = []
    review_flags: dict[str, tuple[bool, str | None]] = {}

    for msg in msgs:
        mid = str(msg.get("message_id", ""))
        seq = int(msg.get("fifo_sequence", 0))

        policy = gate.evaluate(_policy_request(msg, cfg)) if enforce_privacy else None
        if policy is not None and policy.blocked:
            immediate[mid] = DeliveryResult(
                message_id=mid,
                fifo_sequence=seq,
                outcome="blocked_privacy",
                delivered=False,
                failure_class="privacy_violation",
                recovery_action="block_and_escalate",
                policy_reasons=policy.reasons,
                policy_blocked=True,
            )
            continue

        feats = _message_features(msg)
        detection = detect_failure(feats)
        plan = plan_recovery(detection, policy)
        if not plan.auto_recover:
            immediate[mid] = DeliveryResult(
                message_id=mid,
                fifo_sequence=seq,
                outcome="quarantined" if recover else "failed_invalid_payload",
                delivered=False,
                failure_class=detection.failure_class,
                recovery_action=plan.action if recover else None,
            )
            continue

        tier = "P2"
        needs_review = False
        review_reason: str | None = None
        if priority:
            raw = fn(feats)
            if isinstance(raw, tuple):
                tier = str(raw[0])
                needs_review = bool(raw[1]) if len(raw) > 1 else False
                review_reason = raw[2] if len(raw) > 2 else None
            elif hasattr(raw, "tier") and not isinstance(raw, str):
                tier = str(getattr(raw, "tier"))
                needs_review = bool(getattr(raw, "needs_review", False))
                review_reason = getattr(raw, "reason", None)
            else:
                tier = str(raw)
        review_flags[mid] = (needs_review, review_reason)
        p_input = PriorityInput(
            urgency=tier,
            severity=detection.severity,
            deadline_utc=msg.get("deadline_utc"),
            wait_time_hours=0.0,
            dependency_count=int(msg.get("dependency_count", 0) or 0),
        )
        candidates.append((mid, p_input))

    if priority:
        ranked = rank_messages(candidates, cfg.now_utc)
    else:
        candidates.sort(key=lambda t: int(meta.get(t[0], {}).get("fifo_sequence", 0)))
        ranked = [(mid, score_priority(p_in, cfg.now_utc)) for mid, p_in in candidates]

    results: list[DeliveryResult] = []
    position = 0
    for mid, p_res in ranked:
        msg = meta.get(mid, {})
        feats = _message_features(msg)
        detection = detect_failure(feats)
        action: str | None = None
        outcome = "delivered"
        if detection.detected and recover:
            action = plan_recovery(detection).action
            outcome = "recovered_" + action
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
                recovery_action=action,
                needs_review=review_flags.get(mid, (False, None))[0],
                review_reason=review_flags.get(mid, (False, None))[1],
            )
        )
    results.extend(immediate.values())
    results.sort(key=lambda r: (r.position is None, r.position or 0, r.fifo_sequence))
    return results, _summarise(strategy, msgs, results)


def generic_self_healing_replay(
    messages: Iterable[Mapping[str, Any]],
    cfg: ReplayConfig | None = None,
    gate: PrivacyPolicyGate | None = None,
    enforce_privacy: bool = True,
) -> tuple[list[DeliveryResult], ReplayMetrics]:
    """FIFO order with failure detection and automatic recovery; no priority."""
    cfg = cfg or ReplayConfig()
    gate = gate or PrivacyPolicyGate()
    return _priority_recovery_replay(
        messages,
        cfg,
        gate,
        None,
        strategy="generic_self_healing",
        priority=False,
        recover=True,
        enforce_privacy=enforce_privacy,
    )


def clinical_priority_only_replay(
    messages: Iterable[Mapping[str, Any]],
    cfg: ReplayConfig | None = None,
    gate: PrivacyPolicyGate | None = None,
    urgency_fn: UrgencyFn | None = None,
    enforce_privacy: bool = True,
) -> tuple[list[DeliveryResult], ReplayMetrics]:
    """Clinical priority ranking without failure recovery."""
    cfg = cfg or ReplayConfig()
    gate = gate or PrivacyPolicyGate()
    return _priority_recovery_replay(
        messages,
        cfg,
        gate,
        urgency_fn,
        strategy="clinical_priority_only",
        priority=True,
        recover=False,
        enforce_privacy=enforce_privacy,
    )


def ai_prioritized_replay(
    messages: Iterable[Mapping[str, Any]],
    cfg: ReplayConfig | None = None,
    gate: PrivacyPolicyGate | None = None,
    urgency_fn: UrgencyFn | None = None,
    enforce_privacy: bool = True,
) -> tuple[list[DeliveryResult], ReplayMetrics]:
    """Full path: hard privacy gate, detection, recovery, priority ranking."""
    cfg = cfg or ReplayConfig()
    gate = gate or PrivacyPolicyGate()
    return _priority_recovery_replay(
        messages,
        cfg,
        gate,
        urgency_fn,
        strategy="ai_prioritized",
        priority=True,
        recover=True,
        enforce_privacy=enforce_privacy,
    )


def replay_backlog(
    path: str | Path,
    cfg: ReplayConfig | None = None,
    urgency_fn: UrgencyFn | None = None,
    model_path: str | Path | None = None,
) -> dict[str, Any]:
    """Run FIFO and full AI replays on a backlog file.

    Uses the trained model when available; falls back to the observed-feature
    heuristic only when no model artifact exists.
    """
    msgs = load_messages(path)
    if urgency_fn is None:
        try:
            urgency_fn = load_model_urgency_fn(model_path)
        except FileNotFoundError:
            urgency_fn = heuristic_urgency
    _, fifo_m = fifo_replay(msgs, cfg)
    _, ai_m = ai_prioritized_replay(msgs, cfg, urgency_fn=urgency_fn)
    return {"fifo": fifo_m.as_dict(), "ai_prioritized": ai_m.as_dict()}
