"""Lane A tests: 8 core scenarios on in-memory S3 and DynamoDB adapters.

No live AWS credentials or boto3 calls are needed. Every scenario runs the
same handlers as the AWS Lambdas through aws.lane_a.runner.run_pipeline.
"""

import csv
import io
import json
from pathlib import Path

from aws.lane_a.common import (
    PREFIX_BACKUP,
    PREFIX_INVALID,
    PREFIX_PROCESSED,
)
from aws.lane_a.memory_adapters import InMemoryDynamoDB, InMemoryS3
from aws.lane_a.runner import run_pipeline

ROOT = Path(__file__).resolve().parents[1]
BUCKET = "lane-a-test-bucket"


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _csv_body(rows, columns=None):
    fieldnames = list(columns or [])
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


def _event(key="input/batch.csv", pipeline_type="emergency", execution_id="exec-001", batch_id="batch-001"):
    return {
        "execution_id": execution_id,
        "batch_id": batch_id,
        "pipeline_type": pipeline_type,
        "input_bucket": BUCKET,
        "input_key": key,
    }


def _run(body, key="input/batch.csv", pipeline_type="emergency", execution_id="exec-001", batch_id="batch-001"):
    storage = InMemoryS3()
    state = InMemoryDynamoDB()
    if body is not None:
        storage.put_object(BUCKET, key, body)
    event = _event(key=key, pipeline_type=pipeline_type, execution_id=execution_id, batch_id=batch_id)
    result = run_pipeline(event, storage=storage, state=state)
    return result, storage, state, state.get_state(execution_id)


def _emergency_rows():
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


def _routine_rows():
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


def _research_rows():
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


def _read_rejected_csv(storage, key):
    body = storage.get_object(BUCKET, key).decode("utf-8")
    return list(csv.DictReader(io.StringIO(body)))


# --------------------------------------------------------------------------- #
# Scenario 1: valid emergency batch
# --------------------------------------------------------------------------- #
def test_valid_emergency_batch_reaches_processed_and_backup_and_completed():
    result, storage, _, item = _run(_csv_body(_emergency_rows()))
    assert result["final_status"] == "COMPLETED"
    assert item["status"] == "COMPLETED"
    assert item["stage"] == "store"
    assert item["record_count"] == 2
    assert item["valid_count"] == 2
    assert item["invalid_count"] == 0
    assert item["failure_category"] == ""
    assert len(item["checksum"]) == 64

    processed_keys = storage.list_objects(BUCKET, PREFIX_PROCESSED)
    backup_keys = storage.list_objects(BUCKET, PREFIX_BACKUP)
    assert processed_keys == ["processed/emergency/batch-001.json"]
    assert len(backup_keys) == 1
    assert backup_keys[0].startswith("backup/exec-001/")

    processed_bytes = storage.get_object(BUCKET, processed_keys[0])
    assert storage.get_object(BUCKET, backup_keys[0]) == processed_bytes

    artifact = json.loads(processed_bytes)
    assert artifact["record_count"] == 2
    for rec in artifact["records"]:
        assert rec["urgency_label"] == "P0"
        assert rec["sensitivity_label"] == "PHI"
        assert rec["phi_field_count"] > 0
        assert rec["batch_id"] == "batch-001"
        assert rec["pipeline_type"] == "emergency"
    assert artifact["records"][0]["vital_abnormality_score"] == 1.0


# --------------------------------------------------------------------------- #
# Scenario 2: valid routine batch (JSON input)
# --------------------------------------------------------------------------- #
def test_valid_routine_batch_json_reaches_processed_and_backup_and_completed():
    body = json.dumps(_routine_rows()).encode("utf-8")
    result, storage, _, item = _run(body, key="input/routine_batch.json", pipeline_type="routine")
    assert result["final_status"] == "COMPLETED"
    assert item["status"] == "COMPLETED"
    assert item["stage"] == "store"
    assert item["record_count"] == 2
    assert item["valid_count"] == 2
    assert item["invalid_count"] == 0

    processed_keys = storage.list_objects(BUCKET, PREFIX_PROCESSED)
    backup_keys = storage.list_objects(BUCKET, PREFIX_BACKUP)
    assert processed_keys == ["processed/routine/batch-001.json"]
    assert len(backup_keys) == 1

    processed_bytes = storage.get_object(BUCKET, processed_keys[0])
    assert storage.get_object(BUCKET, backup_keys[0]) == processed_bytes
    artifact = json.loads(processed_bytes)
    for rec in artifact["records"]:
        assert rec["urgency_label"] == "P2"
        assert rec["sensitivity_label"] == "De-identified"
        assert rec["phi_field_count"] == 0


# --------------------------------------------------------------------------- #
# Scenario 3: valid research batch is de-identified
# --------------------------------------------------------------------------- #
def test_valid_research_batch_is_deidentified_and_completed():
    result, storage, _, item = _run(
        _csv_body(_research_rows()), key="input/research_batch.csv", pipeline_type="research"
    )
    assert result["final_status"] == "COMPLETED"
    assert item["status"] == "COMPLETED"
    assert item["stage"] == "store"
    assert item["record_count"] == 2

    processed_keys = storage.list_objects(BUCKET, PREFIX_PROCESSED)
    backup_keys = storage.list_objects(BUCKET, PREFIX_BACKUP)
    assert processed_keys == ["processed/research/batch-001.json"]
    assert len(backup_keys) == 1
    processed_bytes = storage.get_object(BUCKET, processed_keys[0])
    assert storage.get_object(BUCKET, backup_keys[0]) == processed_bytes

    artifact = json.loads(processed_bytes)
    assert artifact["pipeline_type"] == "research"
    forbidden = {"patient_id", "encounter_id", "FIRST", "LAST", "BIRTHDATE", "SSN", "GENDER"}
    for rec in artifact["records"]:
        assert forbidden.isdisjoint(rec.keys())
        assert len(rec["patient_key"]) == 16
        assert len(rec["encounter_key"]) == 16
        assert rec["sensitivity_label"] == "De-identified"
        assert rec["phi_field_count"] == 0
    assert artifact["records"][0]["age_band"] == "35-49"
    assert artifact["records"][1]["age_band"] == "18-34"
    assert artifact["records"][0]["encounter_date"] == "2026-01-03"


# --------------------------------------------------------------------------- #
# Scenario 4: missing patient_id
# --------------------------------------------------------------------------- #
def test_missing_patient_id_is_quarantined_and_invalid():
    rows = [{"encounter_id": "enc-1", "patient_id": "", "encounter_start_utc": "2026-01-02T10:30:00Z", "encounter_class_observed": "emergency"}]
    result, storage, _, item = _run(_csv_body(rows))
    assert result["final_status"] == "INVALID"
    assert result["validation_status"] == "INVALID"
    assert item["status"] == "INVALID"
    assert item["failure_category"] == "MISSING_PATIENT_ID"
    assert item["invalid_count"] == 1
    assert item["valid_count"] == 0

    rejected_key = "invalid/batch-001/batch.csv"
    manifest_key = "invalid/batch-001/manifest.json"
    assert storage.exists(BUCKET, rejected_key)
    assert storage.exists(BUCKET, manifest_key)
    assert storage.metadata[(BUCKET, rejected_key)]["failure_category"] == "MISSING_PATIENT_ID"
    rejected = _read_rejected_csv(storage, rejected_key)
    assert len(rejected) == 1
    assert rejected[0]["failure_reason"] == "MISSING_PATIENT_ID"
    manifest = json.loads(storage.get_object(BUCKET, manifest_key))
    assert manifest["failure_reasons"] == {"MISSING_PATIENT_ID": 1}
    assert storage.list_objects(BUCKET, PREFIX_BACKUP) == []
    assert [k for k in storage.list_objects(BUCKET, PREFIX_PROCESSED)] == []


# --------------------------------------------------------------------------- #
# Scenario 5: unknown pipeline_type
# --------------------------------------------------------------------------- #
def test_unknown_pipeline_type_is_quarantined_and_invalid():
    result, storage, _, item = _run(_csv_body(_routine_rows()), pipeline_type="experimental")
    assert result["final_status"] == "INVALID"
    assert result["validation_status"] == "INVALID"
    assert item["status"] == "INVALID"
    assert item["failure_category"] == "UNKNOWN_PIPELINE_TYPE"
    assert item["invalid_count"] == 2
    assert item["valid_count"] == 0

    rejected_key = "invalid/batch-001/batch.csv"
    manifest_key = "invalid/batch-001/manifest.json"
    assert storage.exists(BUCKET, rejected_key)
    assert storage.metadata[(BUCKET, rejected_key)]["failure_category"] == "UNKNOWN_PIPELINE_TYPE"
    manifest = json.loads(storage.get_object(BUCKET, manifest_key))
    assert manifest["failure_category"] == "UNKNOWN_PIPELINE_TYPE"
    assert manifest["failure_reasons"] == {"UNKNOWN_PIPELINE_TYPE": 2}
    assert storage.list_objects(BUCKET, PREFIX_BACKUP) == []
    assert storage.list_objects(BUCKET, PREFIX_PROCESSED) == []


# --------------------------------------------------------------------------- #
# Scenario 6: bad date format
# --------------------------------------------------------------------------- #
def test_bad_date_format_is_quarantined_and_invalid():
    rows = [{"encounter_id": "enc-1", "patient_id": "pat-1", "encounter_start_utc": "15/01/2026", "encounter_class_observed": "emergency"}]
    result, storage, _, item = _run(_csv_body(rows))
    assert result["final_status"] == "INVALID"
    assert result["validation_status"] == "INVALID"
    assert item["status"] == "INVALID"
    assert item["failure_category"] == "INVALID_DATE_FORMAT"
    assert item["invalid_count"] == 1

    rejected_key = "invalid/batch-001/batch.csv"
    rejected = _read_rejected_csv(storage, rejected_key)
    assert rejected[0]["failure_reason"] == "INVALID_DATE_FORMAT"
    manifest = json.loads(storage.get_object(BUCKET, "invalid/batch-001/manifest.json"))
    assert manifest["failure_reasons"] == {"INVALID_DATE_FORMAT": 1}
    assert storage.list_objects(BUCKET, PREFIX_BACKUP) == []
    assert storage.list_objects(BUCKET, PREFIX_PROCESSED) == []


# --------------------------------------------------------------------------- #
# Scenario 7: duplicate record
# --------------------------------------------------------------------------- #
def test_duplicate_record_is_detected_and_quarantined_deterministically():
    rows = [
        {"encounter_id": "enc-dup", "patient_id": "pat-dup", "encounter_start_utc": "2026-01-05T10:00:00Z", "encounter_class_observed": "emergency"},
        {"encounter_id": "enc-dup", "patient_id": "pat-dup", "encounter_start_utc": "2026-01-05T10:00:00Z", "encounter_class_observed": "emergency"},
    ]
    body = _csv_body(rows)

    result1, storage1, _, item1 = _run(body)
    assert result1["final_status"] == "INVALID"
    assert item1["status"] == "INVALID"
    assert item1["failure_category"] == "DUPLICATE_RECORD"
    assert item1["record_count"] == 2
    assert item1["valid_count"] == 1
    assert item1["invalid_count"] == 1

    rejected_key = "invalid/batch-001/batch.csv"
    rejected1 = _read_rejected_csv(storage1, rejected_key)
    assert len(rejected1) == 1
    assert rejected1[0]["failure_reason"] == "DUPLICATE_RECORD"
    assert rejected1[0]["row_number"] == "2"
    manifest1 = json.loads(storage1.get_object(BUCKET, "invalid/batch-001/manifest.json"))
    assert manifest1["failure_reasons"] == {"DUPLICATE_RECORD": 1}

    # A second identical run gives the same status, counts and quarantine bytes.
    result2, storage2, _, item2 = _run(body)
    assert result2["failure_category"] == result1["failure_category"]
    assert item2["status"] == item1["status"]
    assert item2["record_count"] == item1["record_count"]
    assert item2["valid_count"] == item1["valid_count"]
    assert item2["invalid_count"] == item1["invalid_count"]
    assert storage2.get_object(BUCKET, rejected_key) == storage1.get_object(BUCKET, rejected_key)
    assert storage2.get_object(BUCKET, "invalid/batch-001/manifest.json") == storage1.get_object(
        BUCKET, "invalid/batch-001/manifest.json"
    )


# --------------------------------------------------------------------------- #
# Scenario 8: empty file
# --------------------------------------------------------------------------- #
def test_empty_file_fails_at_ingest_with_failed_status():
    result, storage, _, item = _run(b"", key="input/empty.csv")
    assert result["final_status"] == "FAILED"
    assert result["failure_category"] == "EMPTY_FILE"
    assert item["status"] == "FAILED"
    assert item["stage"] == "ingest"
    assert item["failure_category"] == "EMPTY_FILE"
    assert item["record_count"] == 0
    assert storage.list_objects(BUCKET, PREFIX_PROCESSED) == []
    assert storage.list_objects(BUCKET, PREFIX_BACKUP) == []
    assert storage.list_objects(BUCKET, PREFIX_INVALID) == []


# --------------------------------------------------------------------------- #
# State machine definition and template checks
# --------------------------------------------------------------------------- #
def test_state_machine_asl_is_valid_json_with_required_states_and_transitions():
    path = ROOT / "infrastructure" / "lane_a" / "state_machine.asl.json"
    asl = json.loads(path.read_text(encoding="utf-8"))
    assert asl["StartAt"] == "Ingest"

    states = asl["States"]
    required = {
        "Ingest",
        "Validate",
        "IsValid",
        "Process",
        "Store",
        "Success",
        "QuarantineRecord",
        "MarkFailed",
        "Fail",
    }
    assert required <= set(states)

    assert states["Ingest"]["Next"] == "Validate"
    assert states["Validate"]["Next"] == "IsValid"

    choice = states["IsValid"]
    assert choice["Type"] == "Choice"
    assert choice["Choices"][0]["Variable"] == "$.validation_status"
    assert choice["Choices"][0]["StringEquals"] == "VALID"
    assert choice["Choices"][0]["Next"] == "Process"
    assert choice["Default"] == "QuarantineRecord"

    assert states["Process"]["Next"] == "Store"
    assert states["Store"]["Next"] == "Success"
    assert states["Success"]["Type"] == "Succeed"
    assert states["QuarantineRecord"]["Next"] == "Fail"
    assert states["MarkFailed"]["Next"] == "Fail"
    assert states["Fail"]["Type"] == "Fail"

    for name in ("Ingest", "Validate", "Process", "Store"):
        state = states[name]
        assert state["Type"] == "Task"
        assert state["Retry"], f"{name} must have a Retry policy"
        assert state["Catch"], f"{name} must have a Catch block"
        assert all(catch["Next"] == "MarkFailed" for catch in state["Catch"])
        assert state["Resource"].startswith("${")

    # Failure states record status in DynamoDB through the table substitution.
    for name in ("QuarantineRecord", "MarkFailed"):
        assert "updateItem" in states[name]["Resource"]
        assert "${ExecutionsTableName}" in json.dumps(states[name])


def test_template_defines_bucket_table_four_lambdas_and_state_machine():
    path = ROOT / "infrastructure" / "lane_a" / "template.yaml"
    text = path.read_text(encoding="utf-8")
    for token in (
        "LaneABucket",
        "LaneAExecutionsTable",
        "IngestFunction",
        "ValidateFunction",
        "ProcessFunction",
        "StoreFunction",
        "LaneAStateMachine",
        "PAY_PER_REQUEST",
        "SSEAlgorithm: AES256",
        "input/",
        "processed/",
        "invalid/",
        "backup/",
    ):
        assert token in text
