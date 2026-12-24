"""Unit tests for Phase 3 config, contracts, telemetry, and AWS/in-memory adapters."""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

from cloud_pipeline.adapters import (
    DynamoDBStateRepository,
    InMemoryObjectStore,
    InMemoryQueueClient,
    InMemoryStateRepository,
    ObjectNotFoundError,
    S3ObjectStore,
    SQSPriorityQueueClient,
)
from cloud_pipeline.config import CloudConfig
from cloud_pipeline.contracts import (
    assert_synthetic_record,
    format_s3_uri,
    parse_s3_uri,
    sanitized_dlq_payload,
    sha256_bytes,
    strip_evaluation_fields,
    validate_record_envelope,
)
from cloud_pipeline.telemetry import CloudWatchMetricPublisher, sanitize_for_log


def test_config_from_env_has_no_hardcoded_credentials():
    cfg = CloudConfig.from_env(
        {
            "AWS_REGION": "us-east-1",
            "HC_DATA_BUCKET": "my-synth-bucket",
            "HC_KMS_KEY_ID": "alias/my-key",
            "HC_REQUIRE_SYNTHETIC_TAG": "true",
        }
    )
    assert cfg.aws_region == "us-east-1"
    assert cfg.bucket_for("original") == "my-synth-bucket"
    assert cfg.key_for("original", "rec-001") == "original/rec-001.json"
    assert cfg.key_for("recovered", "rec-001.json") == "recovered/rec-001.json"
    assert cfg.queue_url_for("P0") == cfg.critical_queue_url
    assert cfg.queue_url_for("urgent") == cfg.urgent_queue_url
    assert cfg.queue_url_for("P2") == cfg.standard_queue_url
    assert cfg.queue_url_for("dlq") == cfg.dlq_url
    with pytest.raises(ValueError):
        cfg.queue_url_for("invalid_band")


def test_synthetic_guard_blocks_non_synthetic_data():
    assert_synthetic_record({"data_classification": "synthetic-synthea"})
    assert_synthetic_record({"metadata": {"data_classification": "synthetic"}})
    with pytest.raises(ValueError, match="Missing required data_classification"):
        assert_synthetic_record({"record_id": "r1"})
    with pytest.raises(ValueError, match="Refusing non-synthetic"):
        assert_synthetic_record({"data_classification": "real-phi"})


def test_s3_uri_and_envelope_helpers():
    uri = format_s3_uri("bucket-a", "/original/rec-1.json")
    assert uri == "s3://bucket-a/original/rec-1.json"
    assert parse_s3_uri(uri) == ("bucket-a", "original/rec-1.json")
    with pytest.raises(ValueError):
        parse_s3_uri("https://example.com/file")

    env = validate_record_envelope({"message_id": "m-42"})
    assert env["record_id"] == "m-42"
    assert env["execution_id"] == "exec-m-42"
    with pytest.raises(ValueError):
        validate_record_envelope({})


def test_strip_evaluation_fields_and_sanitize_logs():
    msg = {
        "message_id": "m1",
        "fifo_sequence": 1,
        "ground_truth": {"urgency_label": "P0"},
        "is_corrupted": True,
        "simulated_failure_class": "processing",
        "recommended_queue": "critical",
        "priority_rank": 0,
        "features": {"encounter_class_observed": "unknown", "urgency_label": "P0"},
    }
    clean = strip_evaluation_fields(msg)
    for bad in ("ground_truth", "is_corrupted", "simulated_failure_class", "recommended_queue", "priority_rank"):
        assert bad not in clean
    assert "urgency_label" not in clean["features"]

    redacted = sanitize_for_log(
        {"record_id": "r1", "ssn": "000-00-0000", "nested": {"aws_secret_access_key": "xyz", "ok": 1}}
    )
    assert redacted["ssn"] == "[REDACTED]"
    assert redacted["nested"]["aws_secret_access_key"] == "[REDACTED]"
    assert redacted["nested"]["ok"] == 1

    dlq = sanitized_dlq_payload(
        {"record_id": "r1", "execution_id": "e1", "payload": "SENSITIVE"},
        reason="invalid_format",
        failure_class="invalid_format",
    )
    assert "payload" not in dlq
    assert dlq["record_id"] == "r1"


def test_in_memory_object_store_enforces_kms_and_versioning():
    store = InMemoryObjectStore(require_kms=True, default_kms_key_id="alias/hc-recovery-kms")
    res1 = store.put_json("b", "original/r1.json", {"id": "r1", "v": 1})
    res2 = store.put_json("b", "original/r1.json", {"id": "r1", "v": 2})
    assert res1["sse"] == "aws:kms"
    assert res1["version_id"] == "v1"
    assert res2["version_id"] == "v2"
    assert store.get_json("b", "original/r1.json")["v"] == 2
    assert store.exists("b", "original/r1.json")
    assert store.list_keys("b", "original/") == ["original/r1.json"]

    with pytest.raises(ValueError, match="KMS key id is required"):
        store.put_json("b", "original/r2.json", {"id": "r2"}, kms_key_id="")
    with pytest.raises(ObjectNotFoundError):
        store.get_bytes("b", "missing.json")


def test_in_memory_queue_and_state_repo():
    q = InMemoryQueueClient()
    q.send_message("q-crit", {"record_id": "r1"}, attributes={"urgency_tier": "P0"})
    assert q.get_queue_depth("q-crit") == 1
    msgs = q.receive_messages("q-crit")
    assert msgs[0]["BodyJson"]["record_id"] == "r1"
    q.delete_message("q-crit", msgs[0]["ReceiptHandle"])
    assert q.get_queue_depth("q-crit") == 0

    repo = InMemoryStateRepository()
    repo.put_status({"record_id": "r1", "status": "RECEIVED"})
    repo.update_status("r1", {"status": "RECOVERED", "score": 0.9})
    assert repo.get_status("r1")["status"] == "RECOVERED"
    repo.put_attempt({"record_id": "r1", "action": "refetch_from_store", "status": "success"})
    assert len(repo.list_attempts("r1")) == 1
    summary = repo.record_outcome_metric(
        "exec-1", outcome="recovered", failure_class="storage_failure", priority_band="critical", latency_ms=12.5, checksum_matched=True
    )
    assert summary["recovered_count"] == 1
    assert summary["checksum_matched"] == 1


@mock_aws
def test_aws_adapters_against_moto_s3_sqs_ddb_cw():
    region = "ap-south-1"
    kms = boto3.client("kms", region_name=region)
    key_id = kms.create_key(Description="test key")["KeyMetadata"]["KeyId"]

    s3 = boto3.client("s3", region_name=region)
    bucket = "hc-recovery-test-bucket"
    s3.create_bucket(Bucket=bucket, CreateBucketConfiguration={"LocationConstraint": region})
    store = S3ObjectStore(region_name=region, kms_key_id=key_id, client=s3)

    payload = {"record_id": "r1", "data_classification": "synthetic-synthea"}
    meta = store.put_json(bucket, "original/r1.json", payload)
    assert meta["sse"] == "aws:kms"
    raw = store.get_bytes(bucket, "original/r1.json")
    assert sha256_bytes(raw) == meta["sha256"]
    assert store.get_json(bucket, "original/r1.json") == payload
    assert store.exists(bucket, "original/r1.json")
    assert store.list_keys(bucket, "original/") == ["original/r1.json"]
    with pytest.raises(ObjectNotFoundError):
        store.get_bytes(bucket, "original/nope.json")

    sqs = boto3.client("sqs", region_name=region)
    q_url = sqs.create_queue(QueueName="hc-recovery-critical")["QueueUrl"]
    q_client = SQSPriorityQueueClient(region_name=region, client=sqs)
    q_client.send_message(q_url, {"record_id": "r1"}, attributes={"urgency_tier": "P0"})
    assert q_client.get_queue_depth(q_url) == 1
    received = q_client.receive_messages(q_url)
    assert len(received) == 1
    q_client.delete_message(q_url, received[0]["ReceiptHandle"])

    ddb = boto3.resource("dynamodb", region_name=region)
    ddb.create_table(
        TableName="status-t",
        KeySchema=[{"AttributeName": "record_id", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "record_id", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
    )
    ddb.create_table(
        TableName="attempts-t",
        KeySchema=[
            {"AttributeName": "record_id", "KeyType": "HASH"},
            {"AttributeName": "attempt_number", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "record_id", "AttributeType": "S"},
            {"AttributeName": "attempt_number", "AttributeType": "N"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )
    ddb.create_table(
        TableName="metrics-t",
        KeySchema=[
            {"AttributeName": "metric_scope", "KeyType": "HASH"},
            {"AttributeName": "metric_key", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "metric_scope", "AttributeType": "S"},
            {"AttributeName": "metric_key", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )
    repo = DynamoDBStateRepository(
        status_table="status-t", attempts_table="attempts-t", metrics_table="metrics-t", region_name=region, resource=ddb
    )
    repo.put_status({"record_id": "r1", "status": "RECEIVED", "priority_score": 0.92})
    updated = repo.update_status("r1", {"status": "RECOVERED", "priority_score": 0.95})
    assert updated["status"] == "RECOVERED"
    assert repo.get_status("r1")["priority_score"] == 0.95
    repo.put_attempt({"record_id": "r1", "attempt_number": 1, "status": "success", "latency_ms": 4.2})
    assert repo.list_attempts("r1")[0]["latency_ms"] == 4.2
    summary = repo.record_outcome_metric(
        "exec-9", outcome="recovered", failure_class="processing_error", priority_band="critical", latency_ms=4.2, checksum_matched=True
    )
    assert summary["recovered_count"] == 1

    cw = boto3.client("cloudwatch", region_name=region)
    pub = CloudWatchMetricPublisher("HealthcareRecovery/Phase3", region_name=region, client=cw)
    pub.put_metric("RecordsRecovered", 1.0, dimensions={"FailureClass": "processing_error"})
