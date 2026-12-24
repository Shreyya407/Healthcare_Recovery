"""Live AWS smoke test for the Lane A stack (8 core scenarios).

The script reads the stack outputs, uploads small synthetic batches to the
input/ prefix, starts one Step Functions execution per scenario, waits for the
execution to end, and checks S3 and DynamoDB.

All data is synthetic. No real patient data is used. The printed summary and
the JSON report contain no account IDs, ARNs or bucket names.

Usage (after sam deploy):
    python scripts/lane_a_smoke_aws.py --profile <aws-profile> --region <region> \
        --stack-name healthcare-recovery-lane-a-dev

The JSON report is saved under logs/ (ignored by Git).
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import secrets
import sys
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import boto3
from botocore.exceptions import ClientError
from boto3.dynamodb.types import TypeDeserializer

ROOT = Path(__file__).resolve().parents[1]
REPORT_PATH = ROOT / "logs" / "lane_a_smoke_report.json"

INVALID_KEYS = (
    "patient_id",
    "encounter_id",
    "FIRST",
    "LAST",
    "BIRTHDATE",
    "SSN",
    "GENDER",
)


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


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


def _emergency_rows() -> list[dict[str, str]]:
    return [
        {
            "encounter_id": "enc-1",
            "patient_id": "pat-1",
            "encounter_start_utc": "2026-01-02T10:30:00Z",
            "encounter_class_observed": "emergency",
            "heart_rate": "140",
            "spo2": "88",
            "FIRST": "Jane",
            "LAST": "Doe",
        },
        {
            "encounter_id": "enc-2",
            "patient_id": "pat-2",
            "encounter_start_utc": "2026-01-02T11:00:00Z",
            "encounter_class_observed": "emergency",
            "heart_rate": "88",
            "spo2": "98",
            "FIRST": "John",
            "LAST": "Smith",
        },
    ]


def _routine_rows() -> list[dict[str, str]]:
    return [
        {
            "encounter_id": "enc-r1",
            "patient_id": "pat-r1",
            "encounter_start_utc": "2026-01-04T08:00:00Z",
            "encounter_class_observed": "outpatient",
            "heart_rate": "72",
            "spo2": "98",
        },
        {
            "encounter_id": "enc-r2",
            "patient_id": "pat-r2",
            "encounter_start_utc": "2026-01-04T09:00:00Z",
            "encounter_class_observed": "wellness",
            "heart_rate": "68",
            "spo2": "99",
        },
    ]


def _research_rows() -> list[dict[str, str]]:
    return [
        {
            "encounter_id": "enc-res1",
            "patient_id": "pat-res1",
            "encounter_start_utc": "2026-01-03T09:15:00Z",
            "encounter_class_observed": "ambulatory",
            "heart_rate": "70",
            "spo2": "98",
            "FIRST": "Alice",
            "LAST": "Brown",
            "BIRTHDATE": "1980-05-10",
            "GENDER": "F",
            "SSN": "123-45-6789",
        },
        {
            "encounter_id": "enc-res2",
            "patient_id": "pat-res2",
            "encounter_start_utc": "2026-01-03T10:45:00Z",
            "encounter_class_observed": "outpatient",
            "heart_rate": "76",
            "spo2": "99",
            "FIRST": "Bob",
            "LAST": "Green",
            "BIRTHDATE": "1992-02-20",
            "GENDER": "M",
        },
    ]


def _scenarios() -> list[dict[str, Any]]:
    return [
        {
            "name": "1-valid-emergency",
            "pipeline_type": "emergency",
            "key": "input/smoke-emergency.csv",
            "body": _csv_body(_emergency_rows()),
        },
        {
            "name": "2-valid-routine",
            "pipeline_type": "routine",
            "key": "input/smoke-routine.json",
            "body": json.dumps(_routine_rows()).encode("utf-8"),
        },
        {
            "name": "3-valid-research",
            "pipeline_type": "research",
            "key": "input/smoke-research.csv",
            "body": _csv_body(_research_rows()),
        },
        {
            "name": "4-missing-patient-id",
            "pipeline_type": "emergency",
            "key": "input/smoke-missing-patient.csv",
            "body": _csv_body(
                [
                    {
                        "encounter_id": "enc-1",
                        "patient_id": "",
                        "encounter_start_utc": "2026-01-02T10:30:00Z",
                        "encounter_class_observed": "emergency",
                    }
                ]
            ),
        },
        {
            "name": "5-unknown-pipeline-type",
            "pipeline_type": "experimental",
            "key": "input/smoke-unknown-type.csv",
            "body": _csv_body(_routine_rows()),
        },
        {
            "name": "6-bad-date-format",
            "pipeline_type": "emergency",
            "key": "input/smoke-bad-date.csv",
            "body": _csv_body(
                [
                    {
                        "encounter_id": "enc-1",
                        "patient_id": "pat-1",
                        "encounter_start_utc": "15/01/2026",
                        "encounter_class_observed": "emergency",
                    }
                ]
            ),
        },
        {
            "name": "7-duplicate-record",
            "pipeline_type": "emergency",
            "key": "input/smoke-duplicate.csv",
            "body": _csv_body(
                [
                    {
                        "encounter_id": "enc-dup",
                        "patient_id": "pat-dup",
                        "encounter_start_utc": "2026-01-05T10:00:00Z",
                        "encounter_class_observed": "emergency",
                    },
                    {
                        "encounter_id": "enc-dup",
                        "patient_id": "pat-dup",
                        "encounter_start_utc": "2026-01-05T10:00:00Z",
                        "encounter_class_observed": "emergency",
                    },
                ]
            ),
        },
        {
            "name": "8-empty-file",
            "pipeline_type": "emergency",
            "key": "input/smoke-empty.csv",
            "body": b"",
        },
    ]


def _to_plain(item: dict[str, Any]) -> dict[str, Any]:
    deser = TypeDeserializer()
    plain: dict[str, Any] = {}
    for key, value in item.items():
        val = deser.deserialize(value)
        if isinstance(val, Decimal):
            val = int(val) if val == val.to_integral_value() else float(val)
        plain[key] = val
    return plain


def _wait_execution(sfn: Any, arn: str, timeout: int) -> dict[str, Any]:
    deadline = time.time() + timeout
    while True:
        desc = sfn.describe_execution(executionArn=arn)
        if desc["status"] != "RUNNING":
            return desc
        if time.time() > deadline:
            return desc
        time.sleep(3)


def _list_keys(s3: Any, bucket: str, prefix: str) -> list[str]:
    resp = s3.list_objects_v2(Bucket=bucket, Prefix=prefix)
    return sorted(obj["Key"] for obj in resp.get("Contents", []))


def _check(checks: list[dict[str, Any]], name: str, ok: bool, detail: str = "") -> None:
    checks.append({"check": name, "ok": bool(ok), "detail": detail})


def run_scenario(
    scenario: dict[str, Any],
    *,
    s3: Any,
    sfn: Any,
    dynamodb: Any,
    bucket: str,
    state_machine_arn: str,
    table_name: str,
    run_stamp: str,
    timeout: int,
) -> dict[str, Any]:
    name = scenario["name"]
    tag = name.split("-")[0]
    execution_id = f"exec-smoke-{run_stamp}-{tag}-{secrets.token_hex(2)}"
    batch_id = f"batch-smoke-{run_stamp}-{tag}-{secrets.token_hex(2)}"
    input_key = scenario["key"]
    pipeline_type = scenario["pipeline_type"]

    s3.put_object(Bucket=bucket, Key=input_key, Body=scenario["body"])

    event = {
        "execution_id": execution_id,
        "batch_id": batch_id,
        "pipeline_type": pipeline_type,
        "input_bucket": bucket,
        "input_key": input_key,
    }
    started = sfn.start_execution(
        stateMachineArn=state_machine_arn,
        name=execution_id,
        input=json.dumps(event),
    )
    desc = _wait_execution(sfn, started["executionArn"], timeout)
    workflow_status = desc["status"]

    item = dynamodb.get_item(
        TableName=table_name,
        Key={"execution_id": {"S": execution_id}},
        ConsistentRead=True,
    ).get("Item")
    state = _to_plain(item) if item else {}

    processed_prefix = f"processed/{pipeline_type}/"
    processed_keys = [k for k in _list_keys(s3, bucket, processed_prefix) if batch_id in k]
    backup_keys = _list_keys(s3, bucket, f"backup/{execution_id}/")
    invalid_keys = _list_keys(s3, bucket, f"invalid/{batch_id}/")
    staging_keys = _list_keys(s3, bucket, f"processed/_staging/{execution_id}/")

    checks: list[dict[str, Any]] = []
    _check(checks, "dynamodb_item_exists", bool(state))
    _check(checks, "staging_cleaned_up", staging_keys == [], f"staging={staging_keys}")

    if tag in ("1", "2", "3"):
        _check(checks, "workflow_succeeded", workflow_status == "SUCCEEDED", workflow_status)
        _check(checks, "status_completed", state.get("status") == "COMPLETED", str(state.get("status")))
        _check(checks, "stage_store", state.get("stage") == "store", str(state.get("stage")))
        _check(checks, "record_count", state.get("record_count") == 2, str(state.get("record_count")))
        _check(checks, "valid_count", state.get("valid_count") == 2, str(state.get("valid_count")))
        _check(checks, "invalid_count", state.get("invalid_count") == 0, str(state.get("invalid_count")))
        _check(checks, "no_failure_category", state.get("failure_category") == "", str(state.get("failure_category")))
        _check(checks, "checksum_present", len(str(state.get("checksum", ""))) == 64)
        _check(
            checks,
            "processed_key_written",
            processed_keys == [f"processed/{pipeline_type}/{batch_id}.json"],
            str(processed_keys),
        )
        _check(checks, "backup_key_written", len(backup_keys) == 1, str(backup_keys))
        if processed_keys and backup_keys:
            processed_body = s3.get_object(Bucket=bucket, Key=processed_keys[0])["Body"].read()
            backup_body = s3.get_object(Bucket=bucket, Key=backup_keys[0])["Body"].read()
            _check(checks, "backup_matches_processed", processed_body == backup_body)
            artifact = json.loads(processed_body.decode("utf-8"))
            _check(
                checks,
                "artifact_record_count",
                artifact.get("record_count") == 2,
                str(artifact.get("record_count")),
            )
            records = artifact.get("records", [])
            if tag == "1":
                _check(
                    checks,
                    "emergency_urgency_and_phi_tags",
                    all(r.get("urgency_label") == "P0" and r.get("sensitivity_label") == "PHI" for r in records),
                )
            elif tag == "2":
                _check(
                    checks,
                    "routine_tags",
                    all(r.get("urgency_label") == "P2" and r.get("sensitivity_label") == "De-identified" for r in records),
                )
            else:
                leaked = [sorted(set(r.keys()) & set(INVALID_KEYS)) for r in records]
                _check(
                    checks,
                    "research_no_direct_identifiers",
                    all(not keys for keys in leaked),
                    str(leaked),
                )
                _check(
                    checks,
                    "research_hashed_keys",
                    all(
                        len(str(r.get("patient_key", ""))) == 16
                        and len(str(r.get("encounter_key", ""))) == 16
                        and r.get("sensitivity_label") == "De-identified"
                        and r.get("phi_field_count") == 0
                        and bool(r.get("age_band"))
                        for r in records
                    ),
                )
    elif tag in ("4", "5", "6", "7"):
        expected_category = {
            "4": "MISSING_PATIENT_ID",
            "5": "UNKNOWN_PIPELINE_TYPE",
            "6": "INVALID_DATE_FORMAT",
            "7": "DUPLICATE_RECORD",
        }[tag]
        _check(checks, "workflow_failed", workflow_status == "FAILED", workflow_status)
        _check(checks, "status_invalid", state.get("status") == "INVALID", str(state.get("status")))
        _check(
            checks,
            "failure_category",
            state.get("failure_category") == expected_category,
            str(state.get("failure_category")),
        )
        _check(checks, "no_processed_output", processed_keys == [], str(processed_keys))
        _check(checks, "no_backup_output", backup_keys == [], str(backup_keys))
        _check(
            checks,
            "invalid_quarantine_written",
            any(k.endswith("manifest.json") for k in invalid_keys)
            and any(not k.endswith("manifest.json") for k in invalid_keys),
            str(invalid_keys),
        )
        if tag == "7":
            _check(checks, "valid_count", state.get("valid_count") == 1, str(state.get("valid_count")))
            _check(checks, "invalid_count", state.get("invalid_count") == 1, str(state.get("invalid_count")))
        manifest_keys = [k for k in invalid_keys if k.endswith("manifest.json")]
        if manifest_keys:
            manifest = json.loads(s3.get_object(Bucket=bucket, Key=manifest_keys[0])["Body"].read())
            _check(
                checks,
                "manifest_failure_category",
                manifest.get("failure_category") == expected_category,
                str(manifest.get("failure_category")),
            )
    else:
        _check(checks, "workflow_failed", workflow_status == "FAILED", workflow_status)
        _check(checks, "status_failed", state.get("status") == "FAILED", str(state.get("status")))
        _check(
            checks,
            "empty_file_category",
            str(state.get("failure_category", "")) in ("EMPTY_FILE", "EmptyFileError"),
            str(state.get("failure_category")),
        )
        _check(checks, "no_processed_output", processed_keys == [], str(processed_keys))
        _check(checks, "no_backup_output", backup_keys == [], str(backup_keys))
        _check(checks, "no_invalid_output", invalid_keys == [], str(invalid_keys))

    return {
        "scenario": name,
        "execution_id": execution_id,
        "batch_id": batch_id,
        "pipeline_type": pipeline_type,
        "input_key": input_key,
        "workflow_status": workflow_status,
        "status": state.get("status", ""),
        "stage": state.get("stage", ""),
        "record_count": state.get("record_count", 0),
        "valid_count": state.get("valid_count", 0),
        "invalid_count": state.get("invalid_count", 0),
        "failure_category": state.get("failure_category", ""),
        "processed_keys": processed_keys,
        "backup_keys": backup_keys,
        "invalid_keys": invalid_keys,
        "ok": all(c["ok"] for c in checks),
        "checks": checks,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the Lane A AWS smoke test.")
    parser.add_argument("--profile", default=None)
    parser.add_argument("--region", default=None)
    parser.add_argument("--stack-name", default="healthcare-recovery-lane-a-dev")
    parser.add_argument("--timeout", type=int, default=240)
    args = parser.parse_args()

    session = boto3.Session(profile_name=args.profile, region_name=args.region)
    cfn = session.client("cloudformation")
    s3 = session.client("s3")
    sfn = session.client("stepfunctions")
    dynamodb = session.client("dynamodb")

    try:
        stacks = cfn.describe_stacks(StackName=args.stack_name)["Stacks"]
    except ClientError as exc:
        print(f"ERROR: cannot read stack {args.stack_name}: {exc.response['Error']['Code']}", file=sys.stderr)
        return 1
    outputs = {o["OutputKey"]: o["OutputValue"] for o in stacks[0].get("Outputs", [])}
    bucket = outputs["LaneABucketName"]
    table_name = outputs["LaneAExecutionsTableName"]
    state_machine_arn = outputs["LaneAStateMachineArn"]

    run_stamp = _stamp().replace("T", "").replace("Z", "").lower()
    results: list[dict[str, Any]] = []
    for scenario in _scenarios():
        print(f"Running {scenario['name']} ...")
        results.append(
            run_scenario(
                scenario,
                s3=s3,
                sfn=sfn,
                dynamodb=dynamodb,
                bucket=bucket,
                state_machine_arn=state_machine_arn,
                table_name=table_name,
                run_stamp=run_stamp,
                timeout=args.timeout,
            )
        )

    print("\nSummary (sanitized):")
    for r in results:
        print(
            f"- {r['scenario']}: workflow={r['workflow_status']} status={r['status']} "
            f"records={r['record_count']} valid={r['valid_count']} invalid={r['invalid_count']} "
            f"category={r['failure_category'] or '-'} ok={r['ok']}"
        )
        for c in r["checks"]:
            if not c["ok"]:
                print(f"    FAILED check: {c['check']} detail={c['detail']}")

    report = {
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "stack_name": args.stack_name,
        "region": session.region_name,
        "scenario_count": len(results),
        "passed": sum(1 for r in results if r["ok"]),
        "failed": sum(1 for r in results if not r["ok"]),
        "results": results,
    }
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    print(f"\nSanitized report saved to {REPORT_PATH.relative_to(ROOT)}")
    print(f"Passed {report['passed']}/{report['scenario_count']} scenarios.")
    return 0 if report["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
