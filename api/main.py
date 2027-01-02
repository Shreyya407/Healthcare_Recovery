"""Lane B Operator API.

Thin FastAPI wrapper around the existing Phase 1/Phase 2 modules. It does not
copy business logic:

* detection -> ``detection.detectors.detect_failure``
* priority  -> ``priority.scoring.score_priority``
* privacy   -> ``privacy.policy.PrivacyPolicyGate`` (hard gate, no override)
* recovery  -> ``recovery.plans.plan_recovery``
* verify    -> ``verification.checks.verify_record``
* Lane A    -> ``aws.lane_a.runner.run_pipeline`` (in-memory adapters)
* audit     -> ``pipeline.audit.read_records``

All data is synthetic. Scope: TRL 2 -> TRL 4 (RRL 3-4), lab validation only.
"""

from __future__ import annotations

import csv
import json
import os
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from api.auth import require_auth
from api.scenarios import scenario_definitions
from aws.lane_a.memory_adapters import InMemoryDynamoDB, InMemoryS3
from aws.lane_a.runner import run_pipeline
from detection.catalog import FAILURE_CLASSES
from detection.detectors import detect_failure
from pipeline.audit import read_records, utc_now
from priority.scoring import PriorityInput, score_priority
from privacy.policy import (
    POLICY_VERSION,
    DataRequest,
    PrivacyPolicyGate,
)
from recovery.plans import plan_recovery
from verification.checks import verify_record

ROOT = Path(__file__).resolve().parents[1]
MAIN_BASELINE = "e3b6777"
SCOPE_NOTE = "Synthetic data only; TRL 2 -> TRL 4 (RRL 3-4); lab validation only."

MANIFEST_PATH = ROOT / "output" / "processed" / "dataset_manifest.json"
EXPERIMENT_JSON = ROOT / "artifacts" / "metrics" / "experiment_results_phase2.json"
EXPERIMENT_CSV = ROOT / "docs" / "EXPERIMENT_RESULTS_PHASE2.csv"
SUMMARY_MD = ROOT / "docs" / "EXPERIMENT_SUMMARY.md"
QUEUE_BACKLOG = ROOT / "output" / "processed" / "queue_backlog.jsonl"

# Clean local fallback values from the locked main baseline (docs/).
FALLBACK_METRICS: dict[str, Any] = {
    "patients": 1133,
    "encounters": 68840,
    "corrupted_rows": 1417,
    "dataset_checks_passed": 24,
    "dataset_checks_total": 24,
    "pytest_baseline": 94,
    "stale_rows_detected": 18,
    "stale_rows_total": 18,
    "privacy_violations": 0,
    "privacy_blocked": 35,
    "detection_detected": 132,
    "detection_total": 132,
    "detection_classes": 7,
}

REPLAY_DISPLAY: dict[str, str] = {
    "fifo_baseline": "FIFO",
    "generic_self_healing": "Generic Self-Healing",
    "clinical_priority_only": "Clinical-Priority-Only",
    "proposed_framework": "Proposed Framework",
}

FALLBACK_REPLAY: list[dict[str, Any]] = [
    {
        "configuration": "fifo_baseline",
        "display_name": "FIFO",
        "p0_mean_position": 1415.923,
        "p0_in_first_100": 19,
        "p0_deadline_success_rate": 0.446,
        "p0_mttr_minutes": None,
        "privacy_violations": 35,
        "privacy_blocked": 0,
    },
    {
        "configuration": "generic_self_healing",
        "display_name": "Generic Self-Healing",
        "p0_mean_position": 1404.771,
        "p0_in_first_100": 19,
        "p0_deadline_success_rate": 0.4467,
        "p0_mttr_minutes": 105.641,
        "privacy_violations": 15,
        "privacy_blocked": 0,
    },
    {
        "configuration": "clinical_priority_only",
        "display_name": "Clinical-Priority-Only",
        "p0_mean_position": 335.758,
        "p0_in_first_100": 98,
        "p0_deadline_success_rate": 0.97,
        "p0_mttr_minutes": None,
        "privacy_violations": 15,
        "privacy_blocked": 0,
    },
    {
        "configuration": "proposed_framework",
        "display_name": "Proposed Framework",
        "p0_mean_position": 334.696,
        "p0_in_first_100": 98,
        "p0_deadline_success_rate": 0.9667,
        "p0_mttr_minutes": 14.813,
        "privacy_violations": 0,
        "privacy_blocked": 35,
    },
]

# Failure class -> observed detector signal. No ground truth is used.
FAILURE_SIGNALS: dict[str, dict[str, Any]] = {
    "network_interruption": {"delivery_error": "timeout"},
    "ingestion_failure": {"ingestion_lag_hours": 72.0},
    "processing_error": {"encounter_class_observed": "unknown"},
    "invalid_format": {"schema_valid": False},
    "storage_failure": {"completeness_ratio": 0.5},
    "dependency_failure": {"dependency_error": "resource_unavailable"},
    "privacy_violation": {"privacy_breach": True},
    "none": {},
    # Phase 1 aliases
    "processing": {"encounter_class_observed": "unknown"},
    "storage_dependency": {"completeness_ratio": 0.5},
    "ingestion": {"ingestion_lag_hours": 72.0},
}

# Existing engine action -> operator-facing recovery action.
ACTION_LABELS: dict[str, str] = {
    "retry_with_backoff": "retry",
    "retry_dependency": "retry",
    "replay_from_ingestion": "restart",
    "refetch_from_store": "approved_reroute",
    "replay_from_raw_source": "reprocess",
    "quarantine_and_dlq": "quarantine",
    "block_and_escalate": "quarantine",
    "none": "none",
}

AUTO_RECOVER_ACTIONS = {
    "retry_with_backoff",
    "retry_dependency",
    "replay_from_ingestion",
    "refetch_from_store",
    "replay_from_raw_source",
}


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _dataset_checks() -> tuple[int, int]:
    """Count PASS rows in docs/EXPERIMENT_SUMMARY.md, else the baseline."""
    try:
        text = SUMMARY_MD.read_text(encoding="utf-8")
        passed = sum(1 for line in text.splitlines() if line.strip().startswith("| PASS |"))
        if passed:
            return passed, passed
    except Exception:
        pass
    return FALLBACK_METRICS["dataset_checks_passed"], FALLBACK_METRICS["dataset_checks_total"]


def _experiment_configs() -> dict[str, dict[str, Any]] | None:
    data = _read_json(EXPERIMENT_JSON)
    if data and isinstance(data.get("configs"), dict):
        return data["configs"]
    try:
        with EXPERIMENT_CSV.open("r", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        if rows:
            out: dict[str, dict[str, Any]] = {}
            for row in rows:
                name = row.get("configuration", "")
                if name:
                    out[name] = {
                        k: (float(v) if v not in ("", None) else None)
                        for k, v in row.items()
                        if k != "configuration"
                    }
            return out
    except Exception:
        pass
    return None


def _as_float(value: Any) -> float | None:
    try:
        if value in (None, "", "n/a"):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


# --------------------------------------------------------------------------- #
# Feature functions (also used by the Streamlit fallback)
# --------------------------------------------------------------------------- #
def get_health() -> dict[str, Any]:
    return {
        "status": "ok",
        "data_mode": os.environ.get("LANE_B_DATA_MODE", "local_mock"),
        "main_baseline": MAIN_BASELINE,
        "scope": SCOPE_NOTE,
        "policy_version": POLICY_VERSION,
    }


def get_metrics_summary() -> dict[str, Any]:
    out = dict(FALLBACK_METRICS)
    source = "local_fallback"

    manifest = _read_json(MANIFEST_PATH)
    if manifest and isinstance(manifest.get("row_counts"), dict):
        rc = manifest["row_counts"]
        out["patients"] = _as_int(rc.get("patients_clean"), out["patients"])
        out["encounters"] = _as_int(rc.get("encounters_final"), out["encounters"])
        out["corrupted_rows"] = _as_int(rc.get("corrupted_test_records"), out["corrupted_rows"])
        source = "dataset_manifest"

    passed, total = _dataset_checks()
    out["dataset_checks_passed"] = passed
    out["dataset_checks_total"] = total

    configs = _experiment_configs()
    if configs:
        proposed = configs.get("proposed_framework") or {}
        out["privacy_violations"] = _as_int(
            proposed.get("privacy_violations"), out["privacy_violations"]
        )
        out["privacy_blocked"] = _as_int(
            proposed.get("privacy_blocked"), out["privacy_blocked"]
        )
        out["detection_detected"] = _as_int(
            proposed.get("detection_overall_detected"), out["detection_detected"]
        )
        out["detection_total"] = _as_int(
            proposed.get("detection_overall_total"), out["detection_total"]
        )
        out["stale_rows_total"] = _as_int(
            proposed.get("stale_corrupted_total"), out["stale_rows_total"]
        )
        out["stale_rows_detected"] = _as_int(
            proposed.get("stale_detected_total"), out["stale_rows_detected"]
        )
        source = "experiment_results" if source == "local_fallback" else source + "+experiment_results"

    out["detection_classes"] = len(FAILURE_CLASSES)
    out["scope"] = SCOPE_NOTE
    out["source"] = source
    return out


def _run_local_scenario(scenario: dict[str, Any]) -> dict[str, Any]:
    bucket = "lane-a-demo-bucket"
    storage = InMemoryS3()
    state = InMemoryDynamoDB()
    key = scenario["key"]
    storage.put_object(bucket, key, scenario["body"])
    event = {
        "execution_id": f"exec-{scenario['name']}",
        "batch_id": f"batch-{scenario['name']}",
        "pipeline_type": scenario["pipeline_type"],
        "input_bucket": bucket,
        "input_key": key,
    }
    result = run_pipeline(event, storage=storage, state=state)
    item = state.get_state(event["execution_id"]) or {}
    prefixes = {
        prefix: len(storage.list_objects(bucket, prefix))
        for prefix in ("input/", "processed/", "invalid/", "backup/", "processed/_staging/")
    }
    status = result.get("final_status", "")
    if status == "COMPLETED":
        outcome = "delivered_to_processed"
        quarantine = False
    elif status == "INVALID":
        outcome = "quarantined_to_invalid"
        quarantine = True
    else:
        outcome = "failed_and_stopped"
        quarantine = False
    return {
        "name": scenario["name"],
        "description": scenario["description"],
        "pipeline_type": scenario["pipeline_type"],
        "status": status,
        "stage": item.get("stage", ""),
        "failure_category": item.get("failure_category", "") or result.get("failure_category", ""),
        "record_count": _as_int(item.get("record_count")),
        "valid_count": _as_int(item.get("valid_count")),
        "invalid_count": _as_int(item.get("invalid_count")),
        "outcome": outcome,
        "quarantined": quarantine,
        "s3_prefix_counts": prefixes,
    }


def _replay_queue_sample(limit: int = 5) -> list[dict[str, Any]]:
    try:
        rows: list[dict[str, Any]] = []
        with QUEUE_BACKLOG.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                msg = json.loads(line)
                feats = msg.get("features") or {}
                rows.append(
                    {
                        "message_id": str(msg.get("message_id", "")),
                        "fifo_sequence": _as_int(msg.get("fifo_sequence")),
                        "sensitivity_label": str(msg.get("sensitivity_label", "")),
                        "encounter_class_observed": str(
                            feats.get("encounter_class_observed", "")
                        ),
                        "ingestion_lag_hours": _as_float(
                            feats.get("ingestion_lag_hours", msg.get("ingestion_lag_hours"))
                        ),
                    }
                )
                if len(rows) >= limit:
                    break
        if rows:
            return rows
    except Exception:
        pass
    return [
        {
            "message_id": "msg-sample-1",
            "fifo_sequence": 1,
            "sensitivity_label": "PHI",
            "encounter_class_observed": "emergency",
            "ingestion_lag_hours": 2.5,
        }
    ]


def _local_pipelines(aws_reason: str = "") -> dict[str, Any]:
    scenarios = [_run_local_scenario(s) for s in scenario_definitions()]
    return {
        "mode": "local_mock",
        "requested_mode": "aws" if aws_reason else "local",
        "fallback": bool(aws_reason),
        "banner": (
            f"Live AWS mode unavailable ({aws_reason}). Showing local in-memory demo data."
            if aws_reason
            else "Local in-memory demo data. No AWS calls."
        ),
        "scenarios": scenarios,
        "replay_queue_sample": _replay_queue_sample(),
        "read_only": True,
        "scope": SCOPE_NOTE,
    }


def _aws_pipelines() -> tuple[dict[str, Any] | None, str]:
    """Read-only AWS status. Returns (data, reason) where reason is set on fallback."""
    table_name = os.environ.get("LANE_A_TABLE", "").strip()
    bucket = os.environ.get("LANE_A_BUCKET", "").strip()
    region = os.environ.get("AWS_REGION", "ap-south-1").strip() or "ap-south-1"
    if not table_name or not bucket:
        return None, "LANE_A_TABLE or LANE_A_BUCKET is not set"
    try:
        import boto3  # imported only for live AWS mode
    except Exception:
        return None, "boto3 is not installed"
    try:
        dynamodb = boto3.resource("dynamodb", region_name=region)
        table = dynamodb.Table(table_name)
        response = table.scan(Limit=25)
        items = list(response.get("Items") or [])
        items.sort(key=lambda i: str(i.get("updated_at", "")), reverse=True)
        executions = [
            {
                "execution_id": str(i.get("execution_id", "")),
                "stage": str(i.get("stage", "")),
                "status": str(i.get("status", "")),
                "record_count": _as_int(i.get("record_count")),
                "valid_count": _as_int(i.get("valid_count")),
                "invalid_count": _as_int(i.get("invalid_count")),
                "failure_category": str(i.get("failure_category", "")),
                "updated_at": str(i.get("updated_at", "")),
            }
            for i in items
            if not str(i.get("execution_id", "")).startswith("recovery#")
        ]
        s3 = boto3.client("s3", region_name=region)
        prefixes: dict[str, int] = {}
        for prefix in ("input/", "processed/", "invalid/", "backup/"):
            resp = s3.list_objects_v2(Bucket=bucket, Prefix=prefix, MaxKeys=1000)
            prefixes[prefix] = _as_int(resp.get("KeyCount"))
        return (
            {
                "mode": "live_aws",
                "requested_mode": "aws",
                "fallback": False,
                "banner": f"Live AWS read-only view ({region}).",
                "region": region,
                "s3_prefix_counts": prefixes,
                "recent_executions": executions,
                "scenarios": [],
                "replay_queue_sample": _replay_queue_sample(),
                "read_only": True,
                "scope": SCOPE_NOTE,
            },
            "",
        )
    except Exception as exc:
        return None, f"AWS read failed: {type(exc).__name__}"


def get_pipelines_status(mode: str = "local") -> dict[str, Any]:
    if str(mode).strip().lower() == "aws":
        data, reason = _aws_pipelines()
        if data is not None:
            return data
        return _local_pipelines(aws_reason=reason or "AWS mode unavailable")
    return _local_pipelines()


class SimulateRequest(BaseModel):
    failure_type: str = Field(default="network_interruption")
    urgency: Literal["P0", "P1", "P2"] = "P1"
    has_phi: bool = True
    destination_approved: bool = True
    wait_time_hours: float = Field(default=1.0, ge=0.0)
    dependency_count: int = Field(default=0, ge=0, le=10)
    message_id: str = Field(default="sim-msg-001", max_length=80)


def simulate_recovery(payload: SimulateRequest) -> dict[str, Any]:
    failure_type = str(payload.failure_type or "").strip().lower()
    if failure_type not in FAILURE_SIGNALS:
        raise ValueError(
            "Unknown failure_type. Use one of: " + ", ".join(sorted(FAILURE_SIGNALS))
        )

    signal = FAILURE_SIGNALS[failure_type]
    sensitivity = "PHI" if payload.has_phi else "De-identified"
    phi_count = 25 if payload.has_phi else 0
    if payload.destination_approved:
        destination = "internal_clinical"
    else:
        destination = "research" if payload.has_phi else "external_vendor"
    direct_ids = failure_type == "privacy_violation"
    message: dict[str, Any] = {
        "message_id": payload.message_id,
        "sensitivity_label": sensitivity,
        "contains_direct_identifiers": direct_ids,
        "destination": destination,
        "iam_role": "clinical-recovery-agent",
        "encryption": "AES-256-KMS",
        "kms_key_id": "alias/hc-recovery-local",
        **signal,
    }

    # 1. Detect
    detection = detect_failure(message)
    detected_class = detection.failure_class if detection.detected else "none"
    detect_step = "failure detected" if detection.detected else "no failure detected"

    # 2. Diagnose
    diagnosis = {
        "failure_class": detection.failure_class,
        "evidence": detection.evidence,
        "severity": detection.severity,
        "auto_recoverable": detection.auto_recover,
    }

    # 3. Priority score
    now = utc_now()
    priority = score_priority(
        PriorityInput(
            urgency=payload.urgency,
            severity=detection.severity,
            deadline_utc=None,
            wait_time_hours=payload.wait_time_hours,
            dependency_count=payload.dependency_count,
        ),
        now,
    )

    # 4. Privacy gate (hard, no override)
    gate = PrivacyPolicyGate()
    request = DataRequest(
        message_id=payload.message_id,
        sensitivity_label=sensitivity,
        destination=destination,
        iam_role="clinical-recovery-agent",
        encryption="AES-256-KMS",
        kms_key_id="alias/hc-recovery-local",
        contains_direct_identifiers=direct_ids,
    )
    decision = gate.evaluate(request)
    privacy_decision = "ALLOWED" if decision.allowed else "BLOCKED"

    # 5. Recovery action
    plan = plan_recovery(detection, decision)
    engine_action = plan.action
    auto_recover = engine_action in AUTO_RECOVER_ACTIONS
    operator_action = ACTION_LABELS.get(engine_action, engine_action)
    delivered = (not decision.blocked) and auto_recover

    # 6. Verify
    verified_record: dict[str, Any] = {
        "schema_valid": bool(signal.get("schema_valid", True)),
        "completeness_ratio": float(signal.get("completeness_ratio", 1.0)),
        "sensitivity_label": sensitivity,
        "phi_field_count": phi_count,
    }
    if auto_recover:
        verified_record["schema_valid"] = True
        verified_record["completeness_ratio"] = 1.0
    verification = verify_record(verified_record, policy=decision, delivered=delivered)
    if decision.blocked:
        verify_status = "blocked_not_delivered"
    elif auto_recover:
        verify_status = "passed_after_recovery" if verification.passed else "failed"
    elif engine_action == "quarantine_and_dlq":
        verify_status = "quarantined_for_review"
    elif engine_action == "none":
        verify_status = "passed_no_failure"
    else:
        verify_status = "passed" if verification.passed else "failed"

    audit_entry = {
        "timestamp_utc": now,
        "run_id": "simulate-dry-run",
        "actor": "clinical-recovery-agent",
        "action_type": "recovery_simulate",
        "command_or_function": "POST /api/recovery/simulate",
        "status": "blocked" if decision.blocked else "success",
        "notes": (
            f"failure={detected_class}; urgency={payload.urgency}; phi={payload.has_phi}; "
            f"destination={destination}; privacy={privacy_decision}; "
            f"action={operator_action}; verify={verify_status}"
        ),
    }

    return {
        "input": {
            "message_id": payload.message_id,
            "failure_type": failure_type,
            "urgency": payload.urgency,
            "has_phi": payload.has_phi,
            "destination_approved": payload.destination_approved,
            "sensitivity_label": sensitivity,
            "destination": destination,
        },
        "steps": [
            {"step": "Detect", "result": detect_step},
            {
                "step": "Diagnose",
                "result": (
                    f"{diagnosis['failure_class']} (severity={diagnosis['severity']}, "
                    f"auto_recoverable={diagnosis['auto_recoverable']})"
                    if diagnosis["failure_class"]
                    else "no failure class"
                ),
            },
            {
                "step": "Priority Score",
                "result": f"score={priority.score:.3f}, band={priority.band}, rank=1",
            },
            {
                "step": "Privacy Gate",
                "result": (
                    privacy_decision
                    if decision.allowed
                    else f"{privacy_decision}: " + ", ".join(decision.reasons)
                ),
            },
            {
                "step": "Recovery Action",
                "result": f"{operator_action} (engine action: {engine_action})",
            },
            {"step": "Verify", "result": verify_status},
        ],
        "detected_failure_class": detected_class,
        "failure_classes": list(FAILURE_CLASSES),
        "diagnosis": diagnosis,
        "priority": {
            "score": priority.score,
            "band": priority.band,
            "rank": 1,
            "components": priority.components,
        },
        "privacy": {
            "decision": privacy_decision,
            "allowed": decision.allowed,
            "blocked": decision.blocked,
            "reasons": list(decision.reasons),
            "policy_version": decision.policy_version,
        },
        "recovery": {
            "action": operator_action,
            "engine_action": engine_action,
            "auto_recover": plan.auto_recover,
            "max_attempts": plan.max_attempts,
            "reason": plan.reason,
            "delivered": delivered,
        },
        "verification": {
            "status": verify_status,
            "passed": verification.passed,
            "checks": verification.checks,
            "failed": list(verification.failed),
        },
        "audit_entry": audit_entry,
        "scope": SCOPE_NOTE,
    }


def get_replay_comparison() -> dict[str, Any]:
    configs = _experiment_configs()
    rows: list[dict[str, Any]] = []
    source = "local_fallback"
    if configs:
        for key in ("fifo_baseline", "generic_self_healing", "clinical_priority_only", "proposed_framework"):
            cfg = configs.get(key)
            if not cfg:
                continue
            rows.append(
                {
                    "configuration": key,
                    "display_name": REPLAY_DISPLAY[key],
                    "p0_mean_position": _as_float(cfg.get("p0_mean_position")),
                    "p0_in_first_100": _as_int(cfg.get("p0_in_first_100")),
                    "p0_deadline_success_rate": _as_float(cfg.get("p0_deadline_success_rate")),
                    "p0_mttr_minutes": _as_float(cfg.get("mttr_minutes_mean_p0")),
                    "privacy_violations": _as_int(cfg.get("privacy_violations")),
                    "privacy_blocked": _as_int(cfg.get("privacy_blocked")),
                }
            )
        if len(rows) == 4:
            source = "experiment_results"
    if len(rows) != 4:
        rows = [dict(r) for r in FALLBACK_REPLAY]
        source = "local_fallback"

    by_name = {r["configuration"]: r for r in rows}
    fifo = by_name["fifo_baseline"]
    proposed = by_name["proposed_framework"]
    return {
        "source": source,
        "configs": rows,
        "headline": {
            "p0_deadline_success_fifo": fifo["p0_deadline_success_rate"],
            "p0_deadline_success_proposed": proposed["p0_deadline_success_rate"],
            "p0_mttr_minutes_generic": by_name["generic_self_healing"]["p0_mttr_minutes"],
            "p0_mttr_minutes_proposed": proposed["p0_mttr_minutes"],
            "privacy_violations_fifo": fifo["privacy_violations"],
            "privacy_violations_proposed": proposed["privacy_violations"],
        },
        "scope": SCOPE_NOTE,
    }


ACTION_LOG_MD = ROOT / "ACTION_LOG.md"


def _read_action_log_markdown() -> list[dict[str, Any]]:
    """Parse real, sanitized records from tracked ACTION_LOG.md when JSONL is absent."""
    if not ACTION_LOG_MD.exists():
        return []
    records: list[dict[str, Any]] = []
    in_table = False
    for raw_line in ACTION_LOG_MD.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw_line.strip()
        if line.startswith("| # | timestamp_utc |"):
            in_table = True
            continue
        if not in_table:
            continue
        if line.startswith("|---"):
            continue
        if not line.startswith("|"):
            break
        parts = [cell.strip() for cell in line.strip("|").split("|")]
        if len(parts) < 9:
            continue
        records.append(
            {
                "timestamp_utc": parts[1],
                "run_id": parts[2],
                "actor": parts[3],
                "action_type": parts[4],
                "command_or_function": parts[5],
                "row_counts_before_after": parts[6],
                "status": parts[7],
                "notes": parts[8],
            }
        )
    return records


def get_audit_entries(actor: str | None = None, limit: int = 100) -> dict[str, Any]:
    records = read_records()
    source = "logs/action_audit_log.jsonl"
    if not records:
        records = _read_action_log_markdown()
        source = "ACTION_LOG.md"
    if actor:
        records = [r for r in records if str(r.get("actor", "")).lower() == actor.strip().lower()]
    sanitized = [
        {
            "timestamp_utc": r.get("timestamp_utc", ""),
            "run_id": r.get("run_id", ""),
            "actor": r.get("actor", ""),
            "action_type": r.get("action_type", ""),
            "command_or_function": r.get("command_or_function", ""),
            "row_counts_before_after": r.get("row_counts_before_after", ""),
            "status": r.get("status", ""),
            "notes": r.get("notes", ""),
        }
        for r in records[-limit:][::-1]
    ]
    return {
        "total": len(records),
        "actors": sorted({str(r.get("actor", "")) for r in records if r.get("actor")}),
        "entries": sanitized,
        "source": source,
    }


# --------------------------------------------------------------------------- #
# FastAPI app
# --------------------------------------------------------------------------- #
app = FastAPI(
    title="Lane B Operator API",
    version="1.0.0",
    description="Synthetic-data recovery simulator and evaluation API. " + SCOPE_NOTE,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
def health() -> dict[str, Any]:
    return get_health()


@app.get("/api/metrics/summary", dependencies=[Depends(require_auth)])
def metrics_summary() -> dict[str, Any]:
    return get_metrics_summary()


@app.get("/api/pipelines/status", dependencies=[Depends(require_auth)])
def pipelines_status(mode: str = Query(default="local")) -> dict[str, Any]:
    if mode not in {"local", "aws"}:
        raise HTTPException(status_code=400, detail="mode must be 'local' or 'aws'")
    return get_pipelines_status(mode)


@app.post("/api/recovery/simulate", dependencies=[Depends(require_auth)])
def recovery_simulate(payload: SimulateRequest) -> dict[str, Any]:
    try:
        return simulate_recovery(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@app.get("/api/evaluation/replay", dependencies=[Depends(require_auth)])
def evaluation_replay() -> dict[str, Any]:
    return get_replay_comparison()


@app.get("/api/audit", dependencies=[Depends(require_auth)])
def audit(actor: str | None = Query(default=None), limit: int = Query(default=100, ge=1, le=500)) -> dict[str, Any]:
    return get_audit_entries(actor, limit)
