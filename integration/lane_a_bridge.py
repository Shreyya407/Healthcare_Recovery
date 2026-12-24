"""Bridge between the Phase 2 recovery orchestrator and the Lane A pipeline.

The bridge is a local runner, not a Lambda. It does five things:

1. Reads failed executions (``FAILED`` or ``INVALID``) from the Lane A
   execution table and fills missing input metadata from the Step Functions
   execution input.
2. Classifies each failure with the Phase 2 7-class detector. Lane A failure
   categories map to observed detector signals (see ``CATEGORY_SIGNAL``).
3. Scores urgency with the Phase 2 model (heuristic fallback when no model
   artifact exists) and ranks all failed batches by the clinical priority
   score, not by arrival order.
4. Builds a recovery proposal and runs the hard Phase 2 privacy gate BEFORE
   any recovery action. Only a metadata-only replay event can pass the gate.
   A proposal that would rewrite a quarantined batch with direct identifiers
   is blocked and becomes a dry-run plan.
5. For allowed batches, starts one recovery execution on the Lane A state
   machine with a metadata-only event (no record payload). Other batches get
   a dry-run plan in S3. Every outcome is written to a separate
   ``recovery#<execution_id>`` item, so the original Lane A audit item is
   never changed.

No record payload is read from S3. Only object sizes (HeadObject) are read.
"""

from __future__ import annotations

import json
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Protocol

from detection.detectors import Detection, detect_failure
from orchestrator.router import heuristic_urgency, load_model_urgency_fn
from priority.scoring import PriorityInput, rank_messages
from privacy.policy import DataRequest, POLICY_VERSION, PrivacyPolicyGate
from recovery.plans import RecoveryPlan, plan_recovery

# --------------------------------------------------------------------------- #
# 1. Constants and mapping tables
# --------------------------------------------------------------------------- #
TRACKING_KEY_PREFIX = "recovery#"
PREFIX_RECOVERY_PLANS = "recovery-plans/"
PREFIX_RECOVERY_RUNS = "recovery-runs/"

RECOVERY_IAM_ROLE = "clinical-recovery-agent"
RECOVERY_ENCRYPTION = "AES-256-KMS"
RECOVERY_KMS_KEY_ID = "alias/hc-recovery-local"

# Step Functions MarkFailed passes the Lambda error class name as the category
# when no category was stored earlier. Map those names to Lane A categories.
CATEGORY_ALIASES: dict[str, str] = {
    "EmptyFileError": "EMPTY_FILE",
    "InvalidHeaderError": "INVALID_HEADER",
    "InvalidPayloadError": "INVALID_SCHEMA",
    "UnsupportedFormatError": "UNSUPPORTED_FORMAT",
    "InputObjectNotFoundError": "INPUT_NOT_FOUND",
    "InvalidInputKeyError": "INVALID_INPUT_KEY",
    "MissingStagingObjectError": "STAGING_NOT_FOUND",
}

STORAGE_CATEGORIES: frozenset[str] = frozenset(
    {
        "STAGING_NOT_FOUND",
        "CHECKSUM_MISMATCH",
        "BACKUP_CONFLICT",
        "RECORD_COUNT_MISMATCH",
        "INVALID_TRANSFORMED_ARTIFACT",
    }
)
DEPENDENCY_CATEGORIES: frozenset[str] = frozenset({"INPUT_NOT_FOUND"})

# Deterministic mapping from pipeline type to the observed encounter class
# feature. It does not read record contents.
ENCOUNTER_CLASS_BY_PIPELINE_TYPE: dict[str, str] = {
    "emergency": "emergency",
    "routine": "outpatient",
    "research": "ambulatory",
}

# Fields allowed in a recovery replay event. Metadata only, no record payload.
REPLAY_EVENT_FIELDS: tuple[str, ...] = (
    "execution_id",
    "batch_id",
    "pipeline_type",
    "input_bucket",
    "input_key",
    "recovery_of",
    "recovery_run_id",
)


def utc_now_iso() -> str:
    """Current UTC time with millisecond precision and Z suffix."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _parse_utc(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _as_int(value: Any) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def _normalize_pipeline_type(value: Any) -> str:
    return str(value or "").strip().lower()


# --------------------------------------------------------------------------- #
# 2. Lane A failure category -> Phase 2 detection
# --------------------------------------------------------------------------- #
def normalize_failure_category(value: Any) -> str:
    """Return the canonical Lane A failure category, or '' when absent."""
    text = str(value or "").strip()
    return CATEGORY_ALIASES.get(text, text.upper())


def detection_message_for_category(value: Any) -> dict[str, Any]:
    """Translate a Lane A failure category to observed Phase 2 signals.

    - Storage categories -> ``completeness_ratio`` below 1 (storage_failure).
    - Missing input -> ``dependency_error`` (dependency_failure).
    - Everything else, including empty or unknown categories, fails closed as
      ``schema_valid == False`` (invalid_format, not auto-recoverable).
    """
    category = normalize_failure_category(value)
    if category in STORAGE_CATEGORIES:
        return {"completeness_ratio": 0.5}
    if category in DEPENDENCY_CATEGORIES:
        return {"dependency_error": category.lower()}
    return {"schema_valid": False}


def classify_lane_a_failure(value: Any) -> Detection:
    """Run the Phase 2 7-class detector on a Lane A failure category."""
    return detect_failure(detection_message_for_category(value))


# --------------------------------------------------------------------------- #
# 3. Urgency features from batch metadata (no payload reads)
# --------------------------------------------------------------------------- #
def batch_features(
    meta: Mapping[str, Any],
    now_utc: str | datetime,
    payload_size_bytes: int | None = None,
) -> dict[str, Any]:
    """Build Phase 2 model features from execution metadata only."""
    now = _parse_utc(now_utc) or datetime.now(timezone.utc)
    updated = _parse_utc(meta.get("updated_at"))
    age_hours = 0.0
    if updated is not None:
        age_hours = max(0.0, (now - updated).total_seconds() / 3600.0)

    record_count = _as_int(meta.get("record_count"))
    valid_count = _as_int(meta.get("valid_count"))
    completeness = min(1.0, valid_count / record_count) if record_count > 0 else 0.0
    pipeline_type = _normalize_pipeline_type(meta.get("pipeline_type"))

    return {
        "vital_abnormality_score": 0.0,
        "record_age_hours": round(age_hours, 3),
        "completeness_ratio": round(completeness, 6),
        "phi_field_count": 0,
        "payload_size_bytes": _as_int(payload_size_bytes),
        "encounter_class_observed": ENCOUNTER_CLASS_BY_PIPELINE_TYPE.get(
            pipeline_type, "unknown"
        ),
    }


def resolve_urgency_fn(
    model_path: str | Any | None = None,
) -> tuple[Callable[[Mapping[str, Any]], str], str]:
    """Return ``(urgency_fn, source)``. Use the model when the artifact exists."""
    try:
        return load_model_urgency_fn(model_path), "model"
    except Exception:
        return heuristic_urgency, "heuristic"


# --------------------------------------------------------------------------- #
# 4. Privacy-gated recovery proposal
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class RecoveryProposal:
    payload_kind: str  # metadata_event | quarantined_batch_rewrite
    request: DataRequest


def build_recovery_proposal(
    meta: Mapping[str, Any], plan: RecoveryPlan
) -> RecoveryProposal:
    """Build the payload proposal that the hard privacy gate must approve.

    A metadata-only replay event carries no record data, so it is classed as
    De-identified and has no direct identifiers. Any rewrite of a quarantined
    batch needs the original identifiers and is classed as PHI with direct
    identifiers present, which the gate always blocks.
    """
    execution_id = str(meta.get("execution_id") or "")
    pipeline_type = _normalize_pipeline_type(meta.get("pipeline_type"))
    input_key = str(meta.get("input_key") or "").strip()

    if plan.auto_recover and input_key.startswith("input/"):
        return RecoveryProposal(
            payload_kind="metadata_event",
            request=DataRequest(
                message_id=execution_id,
                sensitivity_label="De-identified",
                destination="internal_clinical",
                iam_role=RECOVERY_IAM_ROLE,
                encryption=RECOVERY_ENCRYPTION,
                kms_key_id=RECOVERY_KMS_KEY_ID,
                contains_direct_identifiers=False,
            ),
        )

    destination = "research" if pipeline_type == "research" else "internal_clinical"
    return RecoveryProposal(
        payload_kind="quarantined_batch_rewrite",
        request=DataRequest(
            message_id=execution_id,
            sensitivity_label="PHI",
            destination=destination,
            iam_role=RECOVERY_IAM_ROLE,
            encryption=RECOVERY_ENCRYPTION,
            kms_key_id=RECOVERY_KMS_KEY_ID,
            contains_direct_identifiers=True,
        ),
    )


# --------------------------------------------------------------------------- #
# 5. Decisions and adapter contract
# --------------------------------------------------------------------------- #
@dataclass
class RecoveryDecision:
    source_execution_id: str
    batch_id: str
    pipeline_type: str
    input_bucket: str
    input_key: str
    lane_a_status: str
    lane_a_failure_category: str
    detection: Detection
    urgency_tier: str
    urgency_score: float
    priority_band: str
    priority_components: dict[str, float]
    ranked_position: int
    payload_kind: str
    privacy_allowed: bool
    privacy_reasons: tuple[str, ...]
    lane_a_recommended_action: str
    recovery_action: str
    auto_recover: bool
    recovery_status: str = ""
    recovery_execution_id: str = ""
    recovery_execution_arn: str = ""
    plan_key: str = ""
    run_id: str = ""

    def tracking_record(self, now_utc: str) -> dict[str, Any]:
        return {
            "execution_id": TRACKING_KEY_PREFIX + self.source_execution_id,
            "record_type": "lane_a_recovery_tracking",
            "run_id": self.run_id,
            "source_execution_id": self.source_execution_id,
            "batch_id": self.batch_id,
            "pipeline_type": self.pipeline_type,
            "input_bucket": self.input_bucket,
            "input_key": self.input_key,
            "lane_a_status": self.lane_a_status,
            "lane_a_failure_category": self.lane_a_failure_category,
            "detected_failure_class": self.detection.failure_class or "",
            "failure_severity": self.detection.severity,
            "lane_a_recommended_action": self.lane_a_recommended_action,
            "recovery_action": self.recovery_action,
            "auto_recover": bool(self.auto_recover),
            "urgency_tier": self.urgency_tier,
            "urgency_score": self.urgency_score,
            "priority_band": self.priority_band,
            "priority_components": json.dumps(self.priority_components, sort_keys=True),
            "ranked_position": self.ranked_position,
            "proposal_kind": self.payload_kind,
            "privacy_verdict": "allowed" if self.privacy_allowed else "blocked",
            "privacy_reasons": ",".join(self.privacy_reasons),
            "privacy_policy_version": POLICY_VERSION,
            "recovery_status": self.recovery_status,
            "recovery_execution_id": self.recovery_execution_id,
            "recovery_execution_arn": self.recovery_execution_arn,
            "plan_key": self.plan_key,
            "updated_at": now_utc,
        }

    def summary(self) -> dict[str, Any]:
        """Sanitized view: no account ID, bucket, ARN or payload."""
        return {
            "ranked_position": self.ranked_position,
            "source_execution_id": self.source_execution_id,
            "batch_id": self.batch_id,
            "pipeline_type": self.pipeline_type,
            "lane_a_status": self.lane_a_status,
            "lane_a_failure_category": self.lane_a_failure_category,
            "detected_failure_class": self.detection.failure_class or "",
            "failure_severity": self.detection.severity,
            "urgency_tier": self.urgency_tier,
            "urgency_score": self.urgency_score,
            "priority_band": self.priority_band,
            "proposal_kind": self.payload_kind,
            "privacy_verdict": "allowed" if self.privacy_allowed else "blocked",
            "privacy_reasons": list(self.privacy_reasons),
            "recovery_action": self.recovery_action,
            "recovery_status": self.recovery_status,
            "recovery_execution_id": self.recovery_execution_id,
        }


class LaneAAdapter(Protocol):
    """Storage and execution port. AWS and in-memory adapters implement it."""

    default_bucket: str

    def list_failed_executions(
        self, execution_id_prefix: str | None = None
    ) -> list[dict[str, Any]]: ...

    def get_execution_input(self, execution_id: str) -> dict[str, Any]: ...

    def object_size(self, key: str) -> int | None: ...

    def start_recovery_execution(self, event: Mapping[str, Any]) -> dict[str, Any]: ...

    def put_plan(self, key: str, payload: Mapping[str, Any]) -> None: ...

    def put_tracking_record(self, record: Mapping[str, Any]) -> None: ...


# --------------------------------------------------------------------------- #
# 6. Helpers
# --------------------------------------------------------------------------- #
def make_recovery_execution_id(source_execution_id: str, token: str) -> str:
    """Short Step Functions execution name for a recovery replay."""
    base = "".join(ch for ch in f"rec-{source_execution_id}" if ch.isalnum() or ch in "-_")
    return f"{base[:68]}-{token}"[:80]


def _default_log(level: str, event: str, **fields: Any) -> None:
    record = {"timestamp_utc": utc_now_iso(), "level": level.upper(), "event": event}
    record.update({k: v for k, v in fields.items() if v is not None})
    print(json.dumps(record, sort_keys=True, default=str))


def _enrich_metadata(
    meta: Mapping[str, Any], adapter: LaneAAdapter
) -> dict[str, Any]:
    """Fill missing input metadata from the Step Functions execution input."""
    effective = dict(meta)
    needed = ("batch_id", "pipeline_type", "input_bucket", "input_key")
    if any(not effective.get(key) for key in needed):
        try:
            event = adapter.get_execution_input(str(effective.get("execution_id") or ""))
        except Exception:
            event = {}
        if isinstance(event, Mapping):
            for key in needed:
                if not effective.get(key) and event.get(key):
                    effective[key] = event[key]
    effective["pipeline_type"] = _normalize_pipeline_type(effective.get("pipeline_type"))
    effective["failure_category"] = normalize_failure_category(effective.get("failure_category"))
    return effective


# --------------------------------------------------------------------------- #
# 7. Main entry point
# --------------------------------------------------------------------------- #
def run_recovery(
    adapter: LaneAAdapter,
    *,
    now_utc: str | None = None,
    execution_id_prefix: str | None = None,
    urgency_fn: Callable[[Mapping[str, Any]], str] | None = None,
    model_path: Any = None,
    run_id: str | None = None,
    token_factory: Callable[[], str] | None = None,
    gate: PrivacyPolicyGate | None = None,
    log: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Classify, gate, rank and recover failed Lane A executions."""
    now = now_utc or utc_now_iso()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_id = run_id or f"run-int-{stamp}-{secrets.token_hex(2)}"
    emitter = log or _default_log
    gate = gate or PrivacyPolicyGate()

    if urgency_fn is None:
        urgency_fn, urgency_source = resolve_urgency_fn(model_path)
    else:
        urgency_source = "injected"

    raw_metas = adapter.list_failed_executions(execution_id_prefix=execution_id_prefix)
    drafts: list[dict[str, Any]] = []
    for raw in raw_metas:
        meta = _enrich_metadata(raw, adapter)
        source_id = str(meta.get("execution_id") or "").strip()
        if not source_id:
            continue
        category = str(meta.get("failure_category") or "")
        detection = classify_lane_a_failure(category)
        base_plan = plan_recovery(detection)
        proposal = build_recovery_proposal(meta, base_plan)
        policy = gate.evaluate(proposal.request)
        final_plan = plan_recovery(detection, policy)
        input_key = str(meta.get("input_key") or "").strip()
        features = batch_features(
            meta, now, payload_size_bytes=adapter.object_size(input_key) if input_key else None
        )
        tier = str(urgency_fn(features) or "P2").upper()
        priority_input = PriorityInput(
            urgency=tier,
            severity=detection.severity,
            deadline_utc=None,
            wait_time_hours=float(features["record_age_hours"]),
            dependency_count=0,
        )
        drafts.append(
            {
                "meta": meta,
                "source_id": source_id,
                "category": category,
                "detection": detection,
                "base_plan": base_plan,
                "final_plan": final_plan,
                "proposal": proposal,
                "policy": policy,
                "tier": tier,
                "priority_input": priority_input,
            }
        )

    # Rank all failed batches by the clinical priority score. Never FIFO.
    ranked = rank_messages(
        [(d["source_id"], d["priority_input"]) for d in drafts], now
    )
    drafts_by_id = {d["source_id"]: d for d in drafts}
    decisions: list[RecoveryDecision] = []

    for position, (source_id, priority_result) in enumerate(ranked, 1):
        d = drafts_by_id[source_id]
        meta = d["meta"]
        detection: Detection = d["detection"]
        base_plan: RecoveryPlan = d["base_plan"]
        final_plan: RecoveryPlan = d["final_plan"]
        proposal: RecoveryProposal = d["proposal"]
        policy_verdict = d["policy"]
        input_key = str(meta.get("input_key") or "").strip()
        input_bucket = str(meta.get("input_bucket") or adapter.default_bucket)
        batch_id = str(meta.get("batch_id") or "").strip()
        pipeline_type = str(meta.get("pipeline_type") or "").strip()

        can_trigger = (
            not policy_verdict.blocked
            and final_plan.auto_recover
            and proposal.payload_kind == "metadata_event"
            and detection.detected
            and input_key.startswith("input/")
        )

        decision = RecoveryDecision(
            source_execution_id=source_id,
            batch_id=batch_id,
            pipeline_type=pipeline_type,
            input_bucket=input_bucket,
            input_key=input_key,
            lane_a_status=str(meta.get("status") or ""),
            lane_a_failure_category=str(meta.get("failure_category") or ""),
            detection=detection,
            urgency_tier=str(d["tier"]),
            urgency_score=priority_result.score,
            priority_band=priority_result.band,
            priority_components=dict(priority_result.components),
            ranked_position=position,
            payload_kind=proposal.payload_kind,
            privacy_allowed=not policy_verdict.blocked,
            privacy_reasons=policy_verdict.reasons,
            lane_a_recommended_action=base_plan.action,
            recovery_action=final_plan.action,
            auto_recover=bool(final_plan.auto_recover),
            run_id=run_id,
        )

        if can_trigger:
            token = (token_factory or (lambda: secrets.token_hex(2)))()
            recovery_exec_id = make_recovery_execution_id(source_id, token)
            event = {
                "execution_id": recovery_exec_id,
                "batch_id": batch_id,
                "pipeline_type": pipeline_type,
                "input_bucket": input_bucket,
                "input_key": input_key,
                "recovery_of": source_id,
                "recovery_run_id": run_id,
            }
            event = {k: event[k] for k in REPLAY_EVENT_FIELDS}
            try:
                started = adapter.start_recovery_execution(event)
                decision.recovery_status = "triggered"
                decision.recovery_execution_id = str(
                    started.get("execution_id") or recovery_exec_id
                )
                decision.recovery_execution_arn = str(started.get("execution_arn") or "")
            except Exception as exc:  # pragma: no cover - depends on AWS behaviour
                decision.recovery_status = "trigger_failed"
                emitter(
                    "ERROR",
                    "recovery_trigger_failed",
                    run_id=run_id,
                    source_execution_id=source_id,
                    failure_class=detection.failure_class,
                    error_type=type(exc).__name__,
                )
        else:
            decision.recovery_status = "blocked" if policy_verdict.blocked else "planned"
            plan_key = f"{PREFIX_RECOVERY_PLANS}{source_id}.json"
            plan_payload = {
                "run_id": run_id,
                "source_execution_id": source_id,
                "batch_id": batch_id,
                "pipeline_type": pipeline_type,
                "lane_a_failure_category": str(meta.get("failure_category") or ""),
                "detected_failure_class": detection.failure_class or "",
                "detection_evidence": detection.evidence,
                "lane_a_recommended_action": base_plan.action,
                "recovery_action": final_plan.action,
                "auto_recover": bool(final_plan.auto_recover),
                "proposal_kind": proposal.payload_kind,
                "privacy": {
                    "verdict": "allowed" if decision.privacy_allowed else "blocked",
                    "reasons": list(policy_verdict.reasons),
                    "policy_version": POLICY_VERSION,
                },
                "dry_run": True,
                "urgency_tier": decision.urgency_tier,
                "urgency_score": decision.urgency_score,
                "ranked_position": decision.ranked_position,
                "generated_at_utc": now,
            }
            adapter.put_plan(plan_key, plan_payload)
            decision.plan_key = plan_key

        adapter.put_tracking_record(decision.tracking_record(now))
        decisions.append(decision)
        emitter(
            "INFO",
            "recovery_decision",
            run_id=run_id,
            ranked_position=decision.ranked_position,
            source_execution_id=source_id,
            lane_a_failure_category=decision.lane_a_failure_category,
            detected_failure_class=decision.detection.failure_class,
            urgency_tier=decision.urgency_tier,
            urgency_score=decision.urgency_score,
            privacy_verdict="allowed" if decision.privacy_allowed else "blocked",
            privacy_reasons=",".join(decision.privacy_reasons) or None,
            recovery_action=decision.recovery_action,
            recovery_status=decision.recovery_status,
            recovery_execution_id=decision.recovery_execution_id or None,
        )

    counts: dict[str, int] = {}
    for decision in decisions:
        counts[decision.recovery_status] = counts.get(decision.recovery_status, 0) + 1

    summary = {
        "run_id": run_id,
        "generated_at_utc": now,
        "execution_id_prefix": execution_id_prefix or "",
        "urgency_source": urgency_source,
        "scanned_failed_executions": len(decisions),
        "status_counts": counts,
        "decisions": [dec.summary() for dec in decisions],
    }
    adapter.put_plan(f"{PREFIX_RECOVERY_RUNS}{run_id}.json", summary)
    emitter(
        "INFO",
        "recovery_run_completed",
        run_id=run_id,
        scanned=len(decisions),
        counts=json.dumps(counts, sort_keys=True),
    )
    return summary


# --------------------------------------------------------------------------- #
# 8. In-memory adapter (tests only, no boto3)
# --------------------------------------------------------------------------- #
@dataclass
class InMemoryLaneAAdapter:
    """In-memory adapter for deterministic unit tests."""

    executions: list[dict[str, Any]] = field(default_factory=list)
    bucket: str = "lane-a-test-bucket"
    object_sizes: dict[str, int] = field(default_factory=dict)
    execution_inputs: dict[str, dict[str, Any]] = field(default_factory=dict)
    tracking_records: dict[str, dict[str, Any]] = field(default_factory=dict)
    plans: dict[str, dict[str, Any]] = field(default_factory=dict)
    started_executions: list[dict[str, Any]] = field(default_factory=list)

    @property
    def default_bucket(self) -> str:
        return self.bucket

    def list_failed_executions(
        self, execution_id_prefix: str | None = None
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for item in self.executions:
            execution_id = str(item.get("execution_id", ""))
            if execution_id.startswith(TRACKING_KEY_PREFIX):
                continue
            if str(item.get("status", "")).upper() not in {"FAILED", "INVALID"}:
                continue
            if execution_id_prefix and not execution_id.startswith(execution_id_prefix):
                continue
            out.append(dict(item))
        return sorted(out, key=lambda i: str(i.get("execution_id", "")))

    def get_execution_input(self, execution_id: str) -> dict[str, Any]:
        return dict(self.execution_inputs.get(execution_id, {}))

    def object_size(self, key: str) -> int | None:
        return self.object_sizes.get(key)

    def start_recovery_execution(self, event: Mapping[str, Any]) -> dict[str, Any]:
        stored = dict(event)
        self.started_executions.append(stored)
        return {
            "execution_id": str(stored.get("execution_id", "")),
            "execution_arn": "local-execution:" + str(stored.get("execution_id", "")),
        }

    def put_plan(self, key: str, payload: Mapping[str, Any]) -> None:
        self.plans[str(key)] = json.loads(json.dumps(payload, default=str))

    def put_tracking_record(self, record: Mapping[str, Any]) -> None:
        stored = json.loads(json.dumps(record, default=str))
        self.tracking_records[str(record["execution_id"])] = stored
