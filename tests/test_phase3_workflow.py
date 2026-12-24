"""End-to-end Phase 3 workflow tests covering all 7 failure classes + moto AWS."""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

from cloud_pipeline.adapters import (
    CloudResources,
    DynamoDBStateRepository,
    S3ObjectStore,
    SQSPriorityQueueClient,
)
from cloud_pipeline.config import CloudConfig
from cloud_pipeline.contracts import (
    STATUS_DELIVERED,
    STATUS_FAILED,
    STATUS_PRIVACY_BLOCKED,
    STATUS_QUARANTINED,
    STATUS_RECOVERED,
)
from cloud_pipeline.ingestion import stage_synthetic_record
from cloud_pipeline.local_runner import run_batch_workflow, run_record_workflow
from cloud_pipeline.telemetry import InMemoryMetricPublisher, StructuredLogger


def _clean(record_id: str, **overrides) -> dict:
    rec = {
        "record_id": record_id,
        "data_classification": "synthetic-synthea",
        "sensitivity_label": "PHI",
        "destination": "internal_clinical",
        "iam_role": "clinical-recovery-agent",
        "encryption": "AES-256-KMS",
        "kms_key_id": "alias/hc-recovery-test",
        "contains_direct_identifiers": False,
        "deadline_utc": "2026-01-01T12:00:00Z",
        "dependency_count": 2,
        "features": {
            "encounter_class_observed": "emergency",
            "vital_abnormality_score": 1.0,
            "record_age_hours": 10.0,
            "completeness_ratio": 1.0,
            "phi_field_count": 18,
            "payload_size_bytes": 720,
            "schema_valid": True,
            "ingestion_lag_hours": 2.0,
        },
    }
    rec.update(overrides)
    return rec


def test_workflow_handles_all_seven_failure_classes_plus_clean_and_policy_only():
    res = CloudResources.in_memory(CloudConfig(kms_key_id="alias/hc-recovery-test"))
    exec_id = "exec-e2e-all"
    events = []

    # Clean P0 record -> DELIVERED
    events.append(stage_synthetic_record(_clean("w-clean"), res, execution_id=exec_id))

    # 1. network_interruption -> RECOVERED from S3 original/
    net_in = _clean("w-net", delivery_error="timeout")
    events.append(stage_synthetic_record(_clean("w-net"), res, incoming_record=net_in, execution_id=exec_id))

    # 2. ingestion_failure -> RECOVERED from S3 original/
    ing_in = _clean("w-ing", ingestion_lag_hours=72.0)
    events.append(stage_synthetic_record(_clean("w-ing"), res, incoming_record=ing_in, execution_id=exec_id))

    # 3. processing_error -> RECOVERED from S3 original/
    proc_in = _clean("w-proc")
    proc_in["features"] = {**proc_in["features"], "encounter_class_observed": "unknown"}
    events.append(stage_synthetic_record(_clean("w-proc"), res, incoming_record=proc_in, execution_id=exec_id))

    # 4. storage_failure -> RECOVERED from S3 original/
    stor_in = _clean("w-stor")
    stor_in["features"] = {**stor_in["features"], "completeness_ratio": 0.6}
    events.append(stage_synthetic_record(_clean("w-stor"), res, incoming_record=stor_in, execution_id=exec_id))

    # 5. dependency_failure -> RECOVERED from S3 original/
    dep_in = _clean("w-dep", dependency_error="resource_unavailable")
    events.append(stage_synthetic_record(_clean("w-dep"), res, incoming_record=dep_in, execution_id=exec_id))

    # 6. invalid_format -> QUARANTINED + DLQ (never auto-recovered)
    inv_in = _clean("w-inv")
    inv_in["features"] = {**inv_in["features"], "schema_valid": False}
    events.append(
        stage_synthetic_record(
            _clean("w-inv"),
            res,
            incoming_record=inv_in,
            incoming_raw_bytes=b'{"broken":',
            execution_id=exec_id,
        )
    )

    # 7. privacy_violation (direct identifiers) -> PRIVACY_BLOCKED + QUARANTINED + DLQ
    priv_in = _clean("w-priv", contains_direct_identifiers=True)
    events.append(stage_synthetic_record(_clean("w-priv"), res, incoming_record=priv_in, execution_id=exec_id))

    # Policy-only violation (PHI to research destination, unencrypted) -> PRIVACY_BLOCKED + DLQ
    pol_in = _clean("w-pol", destination="research", encryption="none", kms_key_id=None)
    events.append(stage_synthetic_record(_clean("w-pol"), res, incoming_record=pol_in, execution_id=exec_id))

    batch = run_batch_workflow(events, res, now_utc="2026-01-02T00:00:00Z")
    assert batch["processed"] == 9
    by_id = {r["record_id"]: r for r in batch["results"]}

    assert by_id["w-clean"]["status"] == STATUS_DELIVERED
    for rid in ("w-net", "w-ing", "w-proc", "w-stor", "w-dep"):
        assert by_id[rid]["status"] == STATUS_RECOVERED
        assert by_id[rid]["checksum_matched"] is True
        assert res.object_store.exists(res.config.bucket_for("recovered"), res.config.key_for("recovered", rid))

    assert by_id["w-inv"]["status"] == STATUS_QUARANTINED
    assert res.object_store.exists(res.config.bucket_for("quarantined"), res.config.key_for("quarantined", "w-inv"))
    assert not res.object_store.exists(res.config.bucket_for("recovered"), res.config.key_for("recovered", "w-inv"))

    for rid in ("w-priv", "w-pol"):
        assert by_id[rid]["status"] == STATUS_PRIVACY_BLOCKED
        assert res.object_store.exists(res.config.bucket_for("quarantined"), res.config.key_for("quarantined", rid))
        assert not res.object_store.exists(res.config.bucket_for("recovered"), res.config.key_for("recovered", rid))

    assert batch["queue_depths"]["dlq"] == 3  # w-inv, w-priv, w-pol
    # Verify aggregated DynamoDB metrics
    summary = res.state_repo.get_metrics(f"execution:{exec_id}", "summary")
    assert summary["total_records"] == 9
    assert summary["delivered_count"] == 1
    assert summary["recovered_count"] == 5
    assert summary["quarantined_count"] == 1
    assert summary["privacy_blocked_count"] == 2
    assert summary["checksum_matched"] == 5
    assert summary["checksum_checked"] == 5


def test_workflow_catches_missing_original_and_routes_to_quarantine_and_dlq():
    res = CloudResources.in_memory(CloudConfig(kms_key_id="alias/hc-recovery-test"))
    proc_in = _clean("w-miss")
    proc_in["features"] = {**proc_in["features"], "encounter_class_observed": "unknown"}
    ev = stage_synthetic_record(_clean("w-miss"), res, incoming_record=proc_in, execution_id="exec-miss")
    # Point original_uri to a nonexistent key to trigger RecoveryError -> Catch -> Quarantine + DLQ
    ev["original_uri"] = f"s3://{res.config.data_bucket}/original/does-not-exist.json"
    out = run_record_workflow(ev, res, now_utc="2026-01-02T00:00:00Z")
    assert out["status"] == STATUS_FAILED
    assert res.queue_client.get_queue_depth(res.config.dlq_url) == 1
    assert res.object_store.exists(res.config.bucket_for("quarantined"), res.config.key_for("quarantined", "w-miss"))


@mock_aws
def test_end_to_end_workflow_on_mocked_aws_stack():
    region = "ap-south-1"
    kms = boto3.client("kms", region_name=region)
    key_id = kms.create_key(Description="hc-recovery-e2e")["KeyMetadata"]["KeyId"]

    s3 = boto3.client("s3", region_name=region)
    bucket = "hc-recovery-e2e-bucket"
    s3.create_bucket(Bucket=bucket, CreateBucketConfiguration={"LocationConstraint": region})
    s3.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})

    sqs = boto3.client("sqs", region_name=region)
    q_crit = sqs.create_queue(QueueName="hc-recovery-critical")["QueueUrl"]
    q_urg = sqs.create_queue(QueueName="hc-recovery-urgent")["QueueUrl"]
    q_std = sqs.create_queue(QueueName="hc-recovery-standard")["QueueUrl"]
    q_dlq = sqs.create_queue(QueueName="hc-recovery-dlq")["QueueUrl"]

    ddb = boto3.resource("dynamodb", region_name=region)
    ddb.create_table(
        TableName="hc-status",
        KeySchema=[{"AttributeName": "record_id", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "record_id", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
    )
    ddb.create_table(
        TableName="hc-attempts",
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
        TableName="hc-metrics",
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

    cfg = CloudConfig(
        aws_region=region,
        environment="moto-test",
        data_bucket=bucket,
        critical_queue_url=q_crit,
        urgent_queue_url=q_urg,
        standard_queue_url=q_std,
        dlq_url=q_dlq,
        status_table="hc-status",
        attempts_table="hc-attempts",
        metrics_table="hc-metrics",
        kms_key_id=key_id,
    )
    res = CloudResources(
        config=cfg,
        object_store=S3ObjectStore(region_name=region, kms_key_id=key_id, client=s3),
        queue_client=SQSPriorityQueueClient(region_name=region, client=sqs),
        state_repo=DynamoDBStateRepository(
            status_table="hc-status",
            attempts_table="hc-attempts",
            metrics_table="hc-metrics",
            region_name=region,
            resource=ddb,
        ),
        metrics=InMemoryMetricPublisher(namespace=cfg.cw_namespace),
        logger=StructuredLogger("moto_e2e", capture=[]),
    )

    orig = _clean("aws-rec-1", kms_key_id=key_id)
    degraded = _clean("aws-rec-1", kms_key_id=key_id)
    degraded["features"] = {**degraded["features"], "encounter_class_observed": "unknown"}

    ev = stage_synthetic_record(orig, res, incoming_record=degraded, execution_id="exec-aws-1")
    out = run_record_workflow(ev, res, now_utc="2026-01-02T00:00:00Z")
    assert out["status"] == STATUS_RECOVERED
    assert out["checksum_matched"] is True

    # Verify S3 object actually written with aws:kms encryption!
    head = s3.head_object(Bucket=bucket, Key="recovered/aws-rec-1.json")
    assert head["ServerSideEncryption"] == "aws:kms"
    assert res.state_repo.get_status("aws-rec-1")["status"] == STATUS_RECOVERED
    assert len(res.state_repo.list_attempts("aws-rec-1")) == 1
    assert res.queue_client.get_queue_depth(q_crit) == 1
