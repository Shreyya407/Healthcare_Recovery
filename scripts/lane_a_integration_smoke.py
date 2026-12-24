"""Live integration smoke test: Phase 2 bridge -> Lane A AWS pipeline.

Injects a small controlled set of synthetic failures into the live Lane A
stack, runs the Phase 2 integration bridge against the ``lane-a-executions``
table and ``lane-a-pipeline`` state machine, checks the results, and removes
all temporary synthetic objects and state items. The stack itself stays up.

Scenarios (all synthetic, no real patient data):
  1. emergency INVALID duplicate record (high urgency, blocked rewrite)
  2. routine INVALID missing patient_id (blocked rewrite)
  3. research INVALID bad date format (blocked rewrite, research destination)
  4. routine FAILED INPUT_NOT_FOUND (recoverable, low urgency, injected first)
  5. emergency FAILED EMPTY_FILE (non-recoverable)
  6. emergency FAILED INPUT_NOT_FOUND (recoverable, high urgency, injected last)

The routine late batch is injected before the emergency late batch. The bridge
must rank the emergency batch first and trigger both metadata-only replays.

Usage:
    python scripts/lane_a_integration_smoke.py --profile default \\
        --region ap-south-1 --stack-name healthcare-recovery-lane-a-dev

The sanitized report is saved to logs/lane_a_integration_report.json
(ignored by Git). The script exits 0 only when every check passes.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import boto3

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from integration.lane_a_aws import DEFAULT_STACK_NAME, AwsLaneAAdapter  # noqa: E402
from integration.lane_a_bridge import (  # noqa: E402
    PREFIX_RECOVERY_PLANS,
    TRACKING_KEY_PREFIX,
    run_recovery,
)

REPORT_PATH = ROOT / "logs" / "lane_a_integration_report.json"

SYNTHETIC_MARKERS = ("pat-int-", "enc-int-", "Synthetic", "Person")


def _csv_body(rows: list[dict[str, str]]) -> bytes:
    fieldnames: list[str] = []
    for row in rows:
        for key in row:
            if key not in fieldnames:
                fieldnames.append(key)
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fieldnames, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({key: row.get(key, "") for key in fieldnames})
    return buf.getvalue().encode("utf-8")


def _scenarios(stamp: str) -> list[dict[str, Any]]:
    def key(name: str) -> str:
        return f"input/integration/{stamp}/{name}.csv"

    def batch(tag: str) -> str:
        return f"batch-int-{stamp}-{tag}"

    def exec_id(seq: str, tag: str) -> str:
        return f"exec-int-{stamp}-{seq}-{tag}"

    emergency_row = {
        "encounter_id": "enc-int-elate",
        "patient_id": "pat-int-elate",
        "encounter_start_utc": "2026-01-06T10:00:00Z",
        "encounter_class_observed": "emergency",
        "heart_rate": "150",
        "spo2": "86",
        "FIRST": "Synthetic",
        "LAST": "Person",
    }
    routine_row = {
        "encounter_id": "enc-int-rlate",
        "patient_id": "pat-int-rlate",
        "encounter_start_utc": "2026-01-04T09:00:00Z",
        "encounter_class_observed": "outpatient",
        "heart_rate": "72",
        "spo2": "98",
        "FIRST": "Synthetic",
        "LAST": "Person",
    }
    duplicate_row = {
        "encounter_id": "enc-int-dup",
        "patient_id": "pat-int-dup",
        "encounter_start_utc": "2026-01-05T10:00:00Z",
        "encounter_class_observed": "emergency",
        "heart_rate": "140",
        "spo2": "88",
        "FIRST": "Synthetic",
        "LAST": "Person",
    }
    return [
        {
            "name": "duplicate",
            "seq": "1",
            "tag": "duplicate",
            "execution_id": exec_id("1", "duplicate"),
            "batch_id": batch("duplicate"),
            "pipeline_type": "emergency",
            "input_key": key("emergency-duplicate"),
            "body": _csv_body([duplicate_row, duplicate_row]),
            "late": False,
            "inject_status": "INVALID",
            "inject_category": "DUPLICATE_RECORD",
            "failure_class": "invalid_format",
            "privacy": "blocked",
            "recovery_status": "blocked",
            "recovery_action": "block_and_escalate",
        },
        {
            "name": "missing_patient",
            "seq": "2",
            "tag": "missing-patient",
            "execution_id": exec_id("2", "missing-patient"),
            "batch_id": batch("missing-patient"),
            "pipeline_type": "routine",
            "input_key": key("routine-missing-patient"),
            "body": _csv_body(
                [
                    {
                        "encounter_id": "enc-int-r1",
                        "patient_id": "",
                        "encounter_start_utc": "2026-01-04T08:00:00Z",
                        "encounter_class_observed": "outpatient",
                        "heart_rate": "72",
                        "spo2": "98",
                    }
                ]
            ),
            "late": False,
            "inject_status": "INVALID",
            "inject_category": "MISSING_PATIENT_ID",
            "failure_class": "invalid_format",
            "privacy": "blocked",
            "recovery_status": "blocked",
            "recovery_action": "block_and_escalate",
        },
        {
            "name": "research_bad_date",
            "seq": "3",
            "tag": "research-bad-date",
            "execution_id": exec_id("3", "research-bad-date"),
            "batch_id": batch("research-bad-date"),
            "pipeline_type": "research",
            "input_key": key("research-bad-date"),
            "body": _csv_body(
                [
                    {
                        "encounter_id": "enc-int-res1",
                        "patient_id": "pat-int-res1",
                        "encounter_start_utc": "15/01/2026",
                        "encounter_class_observed": "ambulatory",
                        "heart_rate": "70",
                        "spo2": "98",
                    }
                ]
            ),
            "late": False,
            "inject_status": "INVALID",
            "inject_category": "INVALID_DATE_FORMAT",
            "failure_class": "invalid_format",
            "privacy": "blocked",
            "recovery_status": "blocked",
            "recovery_action": "block_and_escalate",
            "extra_reason": "destination_not_allowed_for_sensitivity",
        },
        {
            "name": "late_routine",
            "seq": "4",
            "tag": "late-routine",
            "execution_id": exec_id("4", "late-routine"),
            "batch_id": batch("late-routine"),
            "pipeline_type": "routine",
            "input_key": key("routine-late"),
            "body": _csv_body([routine_row]),
            "late": True,
            "inject_status": "FAILED",
            "inject_category": "INPUT_NOT_FOUND",
            "failure_class": "dependency_failure",
            "privacy": "allowed",
            "recovery_status": "triggered",
            "recovery_action": "retry_dependency",
        },
        {
            "name": "empty",
            "seq": "5",
            "tag": "empty",
            "execution_id": exec_id("5", "empty"),
            "batch_id": batch("empty"),
            "pipeline_type": "emergency",
            "input_key": key("emergency-empty"),
            "body": b"",
            "late": False,
            "inject_status": "FAILED",
            "inject_category": "EMPTY_FILE",
            "failure_class": "invalid_format",
            "privacy": "blocked",
            "recovery_status": "blocked",
            "recovery_action": "block_and_escalate",
        },
        {
            "name": "late_emergency",
            "seq": "6",
            "tag": "late-emergency",
            "execution_id": exec_id("6", "late-emergency"),
            "batch_id": batch("late-emergency"),
            "pipeline_type": "emergency",
            "input_key": key("emergency-late"),
            "body": _csv_body([emergency_row]),
            "late": True,
            "inject_status": "FAILED",
            "inject_category": "INPUT_NOT_FOUND",
            "failure_class": "dependency_failure",
            "privacy": "allowed",
            "recovery_status": "triggered",
            "recovery_action": "retry_dependency",
        },
    ]


def _wait_execution(sfn: Any, execution_arn: str, timeout: int) -> str:
    deadline = time.time() + timeout
    status = "RUNNING"
    while True:
        status = sfn.describe_execution(executionArn=execution_arn)["status"]
        if status != "RUNNING" or time.time() > deadline:
            return status
        time.sleep(3)


def _redact(text: str, adapter: AwsLaneAAdapter) -> str:
    out = text.replace(adapter.bucket, "<bucket>").replace(adapter.state_machine_arn, "<state-machine>")
    out = re.sub(r"\barn:[^\s\"']+", "<arn>", out)
    out = re.sub(r"\b\d{12}\b", "************", out)
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the Lane A integration smoke test.")
    parser.add_argument("--profile", default=None)
    parser.add_argument("--region", default=None)
    parser.add_argument("--stack-name", default=DEFAULT_STACK_NAME)
    parser.add_argument("--timeout", type=int, default=240)
    args = parser.parse_args()

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ").lower()
    prefix = f"exec-int-{stamp}"
    run_id = f"run-int-{stamp}"
    adapter = AwsLaneAAdapter(
        stack_name=args.stack_name, profile=args.profile, region=args.region
    )
    s3 = adapter.session.client("s3")
    sfn = adapter.session.client("stepfunctions")
    logs_client = adapter.session.client("logs")
    bucket = adapter.bucket

    scenarios = _scenarios(stamp)
    checks: list[dict[str, Any]] = []
    summary: dict[str, Any] = {}
    logs: list[dict[str, Any]] = []
    recovery_verification: list[dict[str, Any]] = []
    error: str | None = None
    cleanup_summary: dict[str, Any] = {}

    def check(name: str, ok: bool, detail: Any = "") -> None:
        checks.append({"check": name, "ok": bool(ok), "detail": str(detail)[:240]})

    def collect(level: str, event: str, **fields: Any) -> None:
        logs.append({"level": level, "event": event, **fields})

    def cleanup() -> dict[str, Any]:
        removed_keys = 0
        remaining_keys: list[str] = []
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket):
            for obj in page.get("Contents", []):
                key = obj["Key"]
                if stamp in key or run_id in key:
                    s3.delete_object(Bucket=bucket, Key=key)
                    removed_keys += 1
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket):
            for obj in page.get("Contents", []):
                if stamp in obj["Key"] or run_id in obj["Key"]:
                    remaining_keys.append(obj["Key"])
        state_ids = [s["execution_id"] for s in scenarios] + [
            TRACKING_KEY_PREFIX + s["execution_id"] for s in scenarios
        ]
        state_ids += [r["recovery_execution_id"] for r in recovery_verification if r.get("recovery_execution_id")]
        state_ids += [r["recovery_execution_id"] for r in summary.get("decisions", []) if r.get("recovery_execution_id")]
        for execution_id in sorted(set(state_ids)):
            adapter.delete_state(execution_id)
        remaining_state = [
            execution_id for execution_id in sorted(set(state_ids)) if adapter.get_state(execution_id)
        ]
        return {
            "removed_s3_objects": removed_keys,
            "remaining_s3_objects": len(remaining_keys),
            "removed_state_items_checked": len(set(state_ids)),
            "remaining_state_items": len(remaining_state),
            "stack_left_running": True,
        }

    try:
        # ------------------------------------------------------------ inject
        injected: dict[str, dict[str, Any]] = {}
        for scenario in scenarios:
            execution_id = scenario["execution_id"]
            if not scenario["late"]:
                s3.put_object(Bucket=bucket, Key=scenario["input_key"], Body=scenario["body"])
            started = sfn.start_execution(
                stateMachineArn=adapter.state_machine_arn,
                name=execution_id,
                input=json.dumps(
                    {
                        "execution_id": execution_id,
                        "batch_id": scenario["batch_id"],
                        "pipeline_type": scenario["pipeline_type"],
                        "input_bucket": bucket,
                        "input_key": scenario["input_key"],
                    },
                    sort_keys=True,
                ),
            )
            status = _wait_execution(sfn, started["executionArn"], args.timeout)
            state = adapter.get_state(execution_id) or {}
            injected[scenario["name"]] = {
                "execution_status": status,
                "status": state.get("status", ""),
                "failure_category": state.get("failure_category", ""),
            }
            check(
                f"inject_{scenario['name']}_lane_a_state",
                status == "FAILED"
                and state.get("status") == scenario["inject_status"]
                and state.get("failure_category") == scenario["inject_category"],
                f"{status}/{state.get('status')}/{state.get('failure_category')}",
            )

        # Late source arrival: upload the missing objects AFTER the failures.
        # Routine is uploaded first; emergency second. Arrival order must not
        # decide the recovery order.
        for scenario in scenarios:
            if scenario["late"]:
                s3.put_object(Bucket=bucket, Key=scenario["input_key"], Body=scenario["body"])

        source_ids = [s["execution_id"] for s in scenarios]
        before_items = {execution_id: adapter.get_state(execution_id) for execution_id in source_ids}

        # ------------------------------------------------------- orchestrate
        summary = run_recovery(
            adapter,
            execution_id_prefix=prefix,
            run_id=run_id,
            log=collect,
        )
        by_source = {d["source_execution_id"]: d for d in summary["decisions"]}
        check("scanned_all_injected_failures", summary["scanned_failed_executions"] == 6, summary["scanned_failed_executions"])

        # Wait for triggered recovery executions.
        for source_id in source_ids:
            record = adapter.get_state(TRACKING_KEY_PREFIX + source_id) or {}
            if record.get("recovery_status") != "triggered":
                continue
            arn = str(record.get("recovery_execution_arn") or "")
            rec_exec_id = str(record.get("recovery_execution_id") or "")
            recovery_status = _wait_execution(sfn, arn, args.timeout) if arn else "MISSING_ARN"
            rec_state = adapter.get_state(rec_exec_id) or {}
            recovery_verification.append(
                {
                    "source_execution_id": source_id,
                    "recovery_execution_id": rec_exec_id,
                    "execution_status": recovery_status,
                    "state_status": rec_state.get("status", ""),
                    "state_stage": rec_state.get("stage", ""),
                }
            )

        rec_by_source = {r["source_execution_id"]: r for r in recovery_verification}

        # ------------------------------------------------------- verification
        for scenario in scenarios:
            decision = by_source.get(scenario["execution_id"], {})
            name = scenario["name"]
            expected_tier = "P0" if scenario["pipeline_type"] == "emergency" else None
            if expected_tier:
                check(f"urgency_{name}_is_p0", decision.get("urgency_tier") == "P0", decision.get("urgency_tier"))
            check(
                f"detect_{name}_failure_class",
                decision.get("detected_failure_class") == scenario["failure_class"],
                decision.get("detected_failure_class"),
            )
            check(
                f"privacy_{name}_verdict",
                decision.get("privacy_verdict") == scenario["privacy"],
                decision.get("privacy_verdict"),
            )
            check(
                f"recovery_{name}_status",
                decision.get("recovery_status") == scenario["recovery_status"],
                decision.get("recovery_status"),
            )
            check(
                f"recovery_{name}_action",
                decision.get("recovery_action") == scenario["recovery_action"],
                decision.get("recovery_action"),
            )
            if scenario["privacy"] == "blocked":
                reasons = decision.get("privacy_reasons") or []
                check(f"privacy_{name}_reason_direct_identifiers", "direct_identifiers_present" in reasons, reasons)
                if scenario.get("extra_reason"):
                    check(f"privacy_{name}_reason_{scenario['extra_reason']}", scenario["extra_reason"] in reasons, reasons)
                plan_key = f"{PREFIX_RECOVERY_PLANS}{scenario['execution_id']}.json"
                check(f"plan_{name}_written", adapter.object_size(plan_key) is not None, plan_key)
                check(f"no_replay_{name}", not decision.get("recovery_execution_id"), decision.get("recovery_execution_id"))
            else:
                rec = rec_by_source.get(scenario["execution_id"], {})
                check(
                    f"recovery_{name}_execution_succeeded",
                    rec.get("execution_status") == "SUCCEEDED",
                    rec.get("execution_status"),
                )
                check(
                    f"recovery_{name}_state_completed",
                    rec.get("state_status") == "COMPLETED",
                    rec.get("state_status"),
                )
                processed_key = f"processed/{scenario['pipeline_type']}/{scenario['batch_id']}.json"
                check(
                    f"recovery_{name}_processed_written",
                    adapter.object_size(processed_key) is not None,
                    processed_key,
                )
                backup_keys = adapter.list_keys(
                    f"backup/{rec.get('recovery_execution_id', '')}/"
                )
                check(f"recovery_{name}_backup_written", len(backup_keys) == 1, len(backup_keys))

        # Urgency ordering: emergency late batch must rank before routine late
        # batch, although the routine failure was injected first.
        pos_routine = by_source.get(scenarios[3]["execution_id"], {}).get("ranked_position", 99)
        pos_emergency = by_source.get(scenarios[5]["execution_id"], {}).get("ranked_position", 99)
        pos_duplicate = by_source.get(scenarios[0]["execution_id"], {}).get("ranked_position", 99)
        check(
            "urgency_order_emergency_before_routine",
            pos_emergency < pos_routine,
            f"emergency={pos_emergency} routine={pos_routine}",
        )
        check(
            "urgency_order_emergency_duplicate_before_routine",
            pos_duplicate < pos_routine,
            f"duplicate={pos_duplicate} routine={pos_routine}",
        )
        positions = [d["ranked_position"] for d in summary["decisions"]]
        check("ranked_positions_sequential", positions == list(range(1, len(positions) + 1)), positions)

        # Original Lane A audit items must not change.
        after_items = {execution_id: adapter.get_state(execution_id) for execution_id in source_ids}
        check("original_lane_a_items_unchanged", before_items == after_items)

        # Tracking records exist for all failures and old items are intact.
        tracking_ok = True
        for source_id in source_ids:
            record = adapter.get_state(TRACKING_KEY_PREFIX + source_id) or {}
            if (
                record.get("record_type") != "lane_a_recovery_tracking"
                or not record.get("privacy_policy_version")
                or not record.get("recovery_action")
            ):
                tracking_ok = False
        check("tracking_records_written_separately", tracking_ok)

        # Log groups for the four Lambdas exist.
        log_groups = {
            g["logGroupName"]
            for g in logs_client.describe_log_groups(logGroupNamePrefix="/aws/lambda/lane-a")["logGroups"]
        }
        expected_groups = {
            "/aws/lambda/lane-a-ingest",
            "/aws/lambda/lane-a-validate",
            "/aws/lambda/lane-a-process",
            "/aws/lambda/lane-a-store",
        }
        check("cloudwatch_log_groups_present", expected_groups.issubset(log_groups), sorted(log_groups))

        # Privacy: no record payload or synthetic identifiers in logs, plans,
        # tracking records or replay events. Only metadata may be stored.
        tracking_blob = json.dumps(
            [adapter.get_state(TRACKING_KEY_PREFIX + s) or {} for s in source_ids]
            + logs
            + [d for d in summary.get("decisions", [])],
            default=str,
        )
        for marker in SYNTHETIC_MARKERS:
            check(f"no_payload_leak_{marker}", marker not in tracking_blob, marker)
        plan_keys = adapter.list_keys(PREFIX_RECOVERY_PLANS)
        plan_text = ""
        for plan_key in plan_keys:
            if stamp in plan_key:
                obj = s3.get_object(Bucket=bucket, Key=plan_key)["Body"].read().decode("utf-8")
                plan_text += obj
        for marker in SYNTHETIC_MARKERS:
            check(f"no_payload_leak_in_plans_{marker}", marker not in plan_text, marker)

    except Exception as exc:  # noqa: BLE001 - report the failure, then clean up
        error = _redact(f"{type(exc).__name__}: {exc}", adapter)
    finally:
        try:
            cleanup_summary = cleanup()
        except Exception as exc:  # noqa: BLE001
            cleanup_summary = {"cleanup_error": _redact(f"{type(exc).__name__}: {exc}", adapter)}
            error = error or cleanup_summary["cleanup_error"]

    check("no_unexpected_error", error is None, error or "")
    check("cleanup_s3_objects_removed", cleanup_summary.get("remaining_s3_objects") == 0, cleanup_summary)
    check("cleanup_state_items_removed", cleanup_summary.get("remaining_state_items") == 0, cleanup_summary)

    report = {
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "stack_name": args.stack_name,
        "region": adapter.region,
        "run_id": run_id,
        "execution_id_prefix": prefix,
        "urgency_source": summary.get("urgency_source", ""),
        "scanned_failed_executions": summary.get("scanned_failed_executions", 0),
        "status_counts": summary.get("status_counts", {}),
        "decisions": summary.get("decisions", []),
        "recovery_verification": recovery_verification,
        "injected": injected if "injected" in locals() else {},
        "cleanup": cleanup_summary,
        "checks": checks,
        "passed_checks": sum(1 for c in checks if c["ok"]),
        "failed_checks": sum(1 for c in checks if not c["ok"]),
    }
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, indent=2, sort_keys=True, default=str), encoding="utf-8")

    print("\nSummary (sanitized):")
    for decision in report["decisions"]:
        print(
            f"- #{decision['ranked_position']} {decision['pipeline_type']} {decision['source_execution_id']} "
            f"category={decision['lane_a_failure_category']} class={decision['detected_failure_class']} "
            f"tier={decision['urgency_tier']} score={decision['urgency_score']} "
            f"privacy={decision['privacy_verdict']} action={decision['recovery_action']} "
            f"status={decision['recovery_status']}"
        )
    for c in checks:
        if not c["ok"]:
            print(f"FAILED check: {c['check']} detail={c['detail']}")
    print(f"Cleanup: {json.dumps(cleanup_summary, sort_keys=True)}")
    print(f"Checks: {report['passed_checks']}/{len(checks)} passed.")
    print(f"Sanitized report saved to {REPORT_PATH.relative_to(ROOT)}")
    return 0 if report["failed_checks"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
