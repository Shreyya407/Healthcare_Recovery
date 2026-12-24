"""AWS & In-Memory adapters for S3, SQS, DynamoDB and KMS-enforced operations.

``boto3`` is imported lazily inside the AWS adapter classes only, so local unit
tests and CI run without AWS credentials or network access. Every S3 write
enforces KMS encryption (``aws:kms``) with an explicit key id when configured.
"""

from __future__ import annotations

import copy
import json
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Mapping, Protocol

from cloud_pipeline.config import CloudConfig
from cloud_pipeline.contracts import canonical_json, sha256_bytes, utc_now_iso
from cloud_pipeline.telemetry import (
    CloudWatchMetricPublisher,
    InMemoryMetricPublisher,
    MetricPublisher,
    StructuredLogger,
)


def _to_ddb_value(value: Any) -> Any:
    """Recursively convert floats to Decimal for boto3 DynamoDB compatibility."""
    if isinstance(value, bool):
        return value
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, Mapping):
        return {str(k): _to_ddb_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_to_ddb_value(v) for v in value]
    if isinstance(value, tuple):
        return [_to_ddb_value(v) for v in value]
    return value


def _from_ddb_value(value: Any) -> Any:
    """Recursively convert Decimal back to int/float for Python callers."""
    if isinstance(value, Decimal):
        return int(value) if value % 1 == 0 else float(value)
    if isinstance(value, Mapping):
        return {str(k): _from_ddb_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_from_ddb_value(v) for v in value]
    return value


class ObjectNotFoundError(FileNotFoundError):
    """Raised when an object key does not exist in S3 / ObjectStore."""


# --------------------------------------------------------------------------- #
# Protocols
# --------------------------------------------------------------------------- #
class ObjectStore(Protocol):
    def put_bytes(
        self,
        bucket: str,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/json",
        metadata: Mapping[str, str] | None = None,
        kms_key_id: str | None = None,
    ) -> dict[str, Any]: ...

    def get_bytes(self, bucket: str, key: str) -> bytes: ...

    def put_json(
        self,
        bucket: str,
        key: str,
        payload: Mapping[str, Any],
        *,
        metadata: Mapping[str, str] | None = None,
        kms_key_id: str | None = None,
    ) -> dict[str, Any]: ...

    def get_json(self, bucket: str, key: str) -> dict[str, Any]: ...

    def exists(self, bucket: str, key: str) -> bool: ...

    def list_keys(self, bucket: str, prefix: str = "") -> list[str]: ...


class QueueClient(Protocol):
    def send_message(
        self,
        queue_url: str,
        body: Mapping[str, Any],
        *,
        attributes: Mapping[str, str] | None = None,
    ) -> dict[str, Any]: ...

    def receive_messages(
        self,
        queue_url: str,
        *,
        max_messages: int = 10,
    ) -> list[dict[str, Any]]: ...

    def delete_message(self, queue_url: str, receipt_handle: str) -> None: ...

    def get_queue_depth(self, queue_url: str) -> int: ...


class StateRepository(Protocol):
    def put_status(self, item: Mapping[str, Any]) -> None: ...

    def update_status(self, record_id: str, updates: Mapping[str, Any]) -> dict[str, Any]: ...

    def get_status(self, record_id: str) -> dict[str, Any] | None: ...

    def put_attempt(self, item: Mapping[str, Any]) -> None: ...

    def list_attempts(self, record_id: str) -> list[dict[str, Any]]: ...

    def put_metrics(self, metric_scope: str, metric_key: str, payload: Mapping[str, Any]) -> None: ...

    def get_metrics(self, metric_scope: str, metric_key: str) -> dict[str, Any] | None: ...

    def record_outcome_metric(
        self,
        execution_id: str,
        *,
        outcome: str,
        failure_class: str | None = None,
        priority_band: str | None = None,
        latency_ms: float | None = None,
        checksum_matched: bool | None = None,
    ) -> dict[str, Any]: ...


# --------------------------------------------------------------------------- #
# In-memory adapters (unit tests & local end-to-end orchestration)
# --------------------------------------------------------------------------- #
@dataclass
class _StoredObject:
    data: bytes
    content_type: str
    metadata: dict[str, str]
    sse: str
    kms_key_id: str
    sha256: str
    version_id: str


class InMemoryObjectStore:
    """Versioned, KMS-enforcing in-memory S3 double."""

    def __init__(self, *, require_kms: bool = True, default_kms_key_id: str = "alias/hc-recovery-kms"):
        self.require_kms = require_kms
        self.default_kms_key_id = default_kms_key_id
        self._objects: dict[tuple[str, str], list[_StoredObject]] = {}

    def put_bytes(
        self,
        bucket: str,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/json",
        metadata: Mapping[str, str] | None = None,
        kms_key_id: str | None = None,
    ) -> dict[str, Any]:
        effective_key = str(kms_key_id if kms_key_id is not None else self.default_kms_key_id).strip()
        if self.require_kms and not effective_key:
            raise ValueError("KMS key id is required for encrypted object storage")
        digest = sha256_bytes(data)
        history = self._objects.setdefault((bucket, key), [])
        version_id = f"v{len(history) + 1}"
        obj = _StoredObject(
            data=bytes(data),
            content_type=content_type,
            metadata={str(k): str(v) for k, v in (metadata or {}).items()},
            sse="aws:kms" if effective_key else "none",
            kms_key_id=effective_key,
            sha256=digest,
            version_id=version_id,
        )
        history.append(obj)
        return {
            "bucket": bucket,
            "key": key,
            "sha256": digest,
            "version_id": version_id,
            "sse": obj.sse,
            "kms_key_id": effective_key,
        }

    def get_bytes(self, bucket: str, key: str) -> bytes:
        history = self._objects.get((bucket, key))
        if not history:
            raise ObjectNotFoundError(f"s3://{bucket}/{key} not found")
        return history[-1].data

    def get_object_info(self, bucket: str, key: str) -> dict[str, Any]:
        history = self._objects.get((bucket, key))
        if not history:
            raise ObjectNotFoundError(f"s3://{bucket}/{key} not found")
        obj = history[-1]
        return {
            "bucket": bucket,
            "key": key,
            "size_bytes": len(obj.data),
            "content_type": obj.content_type,
            "metadata": dict(obj.metadata),
            "sse": obj.sse,
            "kms_key_id": obj.kms_key_id,
            "sha256": obj.sha256,
            "version_id": obj.version_id,
            "version_count": len(history),
        }

    def put_json(
        self,
        bucket: str,
        key: str,
        payload: Mapping[str, Any],
        *,
        metadata: Mapping[str, str] | None = None,
        kms_key_id: str | None = None,
    ) -> dict[str, Any]:
        raw = canonical_json(payload).encode("utf-8")
        return self.put_bytes(
            bucket,
            key,
            raw,
            content_type="application/json",
            metadata=metadata,
            kms_key_id=kms_key_id,
        )

    def get_json(self, bucket: str, key: str) -> dict[str, Any]:
        raw = self.get_bytes(bucket, key)
        parsed = json.loads(raw.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError(f"Expected JSON object at s3://{bucket}/{key}")
        return parsed

    def exists(self, bucket: str, key: str) -> bool:
        return bool(self._objects.get((bucket, key)))

    def list_keys(self, bucket: str, prefix: str = "") -> list[str]:
        return sorted(k for (b, k) in self._objects if b == bucket and k.startswith(prefix))


class InMemoryQueueClient:
    """SQS queue double supporting priority queues and DLQ inspection."""

    def __init__(self) -> None:
        self._queues: dict[str, list[dict[str, Any]]] = {}

    def send_message(
        self,
        queue_url: str,
        body: Mapping[str, Any],
        *,
        attributes: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        msg_id = str(uuid.uuid4())
        entry = {
            "MessageId": msg_id,
            "ReceiptHandle": f"rh-{msg_id}",
            "Body": canonical_json(body),
            "BodyJson": copy.deepcopy(dict(body)),
            "MessageAttributes": {
                str(k): {"DataType": "String", "StringValue": str(v)}
                for k, v in (attributes or {}).items()
            },
        }
        self._queues.setdefault(queue_url, []).append(entry)
        return {"MessageId": msg_id, "QueueUrl": queue_url}

    def receive_messages(self, queue_url: str, *, max_messages: int = 10) -> list[dict[str, Any]]:
        q = self._queues.get(queue_url, [])
        return copy.deepcopy(q[:max_messages])

    def delete_message(self, queue_url: str, receipt_handle: str) -> None:
        q = self._queues.get(queue_url, [])
        self._queues[queue_url] = [m for m in q if m["ReceiptHandle"] != receipt_handle]

    def get_queue_depth(self, queue_url: str) -> int:
        return len(self._queues.get(queue_url, []))

    def dump_queue(self, queue_url: str) -> list[dict[str, Any]]:
        return copy.deepcopy(self._queues.get(queue_url, []))


class InMemoryStateRepository:
    """DynamoDB double for record status, recovery attempts, and metrics."""

    def __init__(self) -> None:
        self.statuses: dict[str, dict[str, Any]] = {}
        self.attempts: dict[str, list[dict[str, Any]]] = {}
        self.metrics: dict[tuple[str, str], dict[str, Any]] = {}

    def put_status(self, item: Mapping[str, Any]) -> None:
        record_id = str(item["record_id"])
        self.statuses[record_id] = copy.deepcopy(dict(item))

    def update_status(self, record_id: str, updates: Mapping[str, Any]) -> dict[str, Any]:
        current = self.statuses.setdefault(str(record_id), {"record_id": str(record_id)})
        current.update(copy.deepcopy(dict(updates)))
        current["updated_at_utc"] = utc_now_iso()
        return copy.deepcopy(current)

    def get_status(self, record_id: str) -> dict[str, Any] | None:
        item = self.statuses.get(str(record_id))
        return copy.deepcopy(item) if item is not None else None

    def put_attempt(self, item: Mapping[str, Any]) -> None:
        record_id = str(item["record_id"])
        bucket = self.attempts.setdefault(record_id, [])
        entry = copy.deepcopy(dict(item))
        entry.setdefault("attempt_number", len(bucket) + 1)
        bucket.append(entry)

    def list_attempts(self, record_id: str) -> list[dict[str, Any]]:
        return copy.deepcopy(sorted(self.attempts.get(str(record_id), []), key=lambda x: int(x.get("attempt_number", 0))))

    def put_metrics(self, metric_scope: str, metric_key: str, payload: Mapping[str, Any]) -> None:
        self.metrics[(metric_scope, metric_key)] = copy.deepcopy(dict(payload))

    def get_metrics(self, metric_scope: str, metric_key: str) -> dict[str, Any] | None:
        item = self.metrics.get((metric_scope, metric_key))
        return copy.deepcopy(item) if item is not None else None

    def record_outcome_metric(
        self,
        execution_id: str,
        *,
        outcome: str,
        failure_class: str | None = None,
        priority_band: str | None = None,
        latency_ms: float | None = None,
        checksum_matched: bool | None = None,
    ) -> dict[str, Any]:
        key = (f"execution:{execution_id}", "summary")
        summary = self.metrics.setdefault(
            key,
            {
                "metric_scope": key[0],
                "metric_key": key[1],
                "total_records": 0,
                "recovered_count": 0,
                "delivered_count": 0,
                "quarantined_count": 0,
                "privacy_blocked_count": 0,
                "failed_count": 0,
                "checksum_checked": 0,
                "checksum_matched": 0,
                "recovery_latencies_ms": [],
                "by_failure_class": {},
                "by_priority_band": {},
            },
        )
        summary["total_records"] += 1
        outcome_l = outcome.lower()
        if outcome_l == "recovered":
            summary["recovered_count"] += 1
        elif outcome_l == "delivered":
            summary["delivered_count"] += 1
        elif outcome_l == "privacy_blocked":
            summary["privacy_blocked_count"] += 1
        elif outcome_l == "quarantined":
            summary["quarantined_count"] += 1
        elif outcome_l == "failed":
            summary["failed_count"] += 1

        if failure_class:
            fc = summary["by_failure_class"]
            fc[failure_class] = fc.get(failure_class, 0) + 1
        if priority_band:
            pb = summary["by_priority_band"]
            pb[priority_band] = pb.get(priority_band, 0) + 1
        if latency_ms is not None:
            summary["recovery_latencies_ms"].append(round(float(latency_ms), 3))
        if checksum_matched is not None:
            summary["checksum_checked"] += 1
            if checksum_matched:
                summary["checksum_matched"] += 1
        summary["updated_at_utc"] = utc_now_iso()
        return copy.deepcopy(summary)


# --------------------------------------------------------------------------- #
# AWS boto3 adapters (lazy imports; zero hardcoded credentials)
# --------------------------------------------------------------------------- #
class S3ObjectStore:
    """Amazon S3 adapter enforcing SSE-KMS on every write."""

    def __init__(
        self,
        *,
        region_name: str | None = None,
        kms_key_id: str | None = None,
        client: Any | None = None,
    ):
        self._region_name = region_name
        self._default_kms_key_id = kms_key_id or ""
        self._client = client

    @property
    def client(self) -> Any:
        if self._client is None:
            import boto3  # type: ignore[import-untyped]

            self._client = boto3.client("s3", region_name=self._region_name)
        return self._client

    def put_bytes(
        self,
        bucket: str,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/json",
        metadata: Mapping[str, str] | None = None,
        kms_key_id: str | None = None,
    ) -> dict[str, Any]:
        effective_key = str(kms_key_id if kms_key_id is not None else self._default_kms_key_id).strip()
        if not effective_key:
            raise ValueError("KMS key id is required for SSE-KMS S3 writes")
        kwargs: dict[str, Any] = {
            "Bucket": bucket,
            "Key": key,
            "Body": data,
            "ContentType": content_type,
            "ServerSideEncryption": "aws:kms",
            "SSEKMSKeyId": effective_key,
            "Metadata": {str(k): str(v) for k, v in (metadata or {}).items()},
        }
        resp = self.client.put_object(**kwargs)
        return {
            "bucket": bucket,
            "key": key,
            "sha256": sha256_bytes(data),
            "version_id": resp.get("VersionId", ""),
            "sse": "aws:kms",
            "kms_key_id": effective_key,
        }

    def get_bytes(self, bucket: str, key: str) -> bytes:
        try:
            resp = self.client.get_object(Bucket=bucket, Key=key)
        except Exception as exc:
            code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
            if code in {"NoSuchKey", "404", "NotFound"}:
                raise ObjectNotFoundError(f"s3://{bucket}/{key} not found") from exc
            raise
        return resp["Body"].read()

    def put_json(
        self,
        bucket: str,
        key: str,
        payload: Mapping[str, Any],
        *,
        metadata: Mapping[str, str] | None = None,
        kms_key_id: str | None = None,
    ) -> dict[str, Any]:
        raw = canonical_json(payload).encode("utf-8")
        return self.put_bytes(
            bucket,
            key,
            raw,
            content_type="application/json",
            metadata=metadata,
            kms_key_id=kms_key_id,
        )

    def get_json(self, bucket: str, key: str) -> dict[str, Any]:
        raw = self.get_bytes(bucket, key)
        parsed = json.loads(raw.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError(f"Expected JSON object at s3://{bucket}/{key}")
        return parsed

    def exists(self, bucket: str, key: str) -> bool:
        try:
            self.client.head_object(Bucket=bucket, Key=key)
            return True
        except Exception:
            return False

    def list_keys(self, bucket: str, prefix: str = "") -> list[str]:
        keys: list[str] = []
        paginator = self.client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            for obj in page.get("Contents", []):
                keys.append(str(obj["Key"]))
        return sorted(keys)


class SQSPriorityQueueClient:
    """Amazon SQS adapter for priority queues and DLQ."""

    def __init__(self, *, region_name: str | None = None, client: Any | None = None):
        self._region_name = region_name
        self._client = client

    @property
    def client(self) -> Any:
        if self._client is None:
            import boto3  # type: ignore[import-untyped]

            self._client = boto3.client("sqs", region_name=self._region_name)
        return self._client

    def send_message(
        self,
        queue_url: str,
        body: Mapping[str, Any],
        *,
        attributes: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        msg_attrs = {
            str(k): {"DataType": "String", "StringValue": str(v)}
            for k, v in (attributes or {}).items()
            if v is not None and str(v) != ""
        }
        resp = self.client.send_message(
            QueueUrl=queue_url,
            MessageBody=canonical_json(body),
            MessageAttributes=msg_attrs,
        )
        return {"MessageId": resp["MessageId"], "QueueUrl": queue_url}

    def receive_messages(self, queue_url: str, *, max_messages: int = 10) -> list[dict[str, Any]]:
        resp = self.client.receive_message(
            QueueUrl=queue_url,
            MaxNumberOfMessages=min(max(1, max_messages), 10),
            MessageAttributeNames=["All"],
        )
        return list(resp.get("Messages", []))

    def delete_message(self, queue_url: str, receipt_handle: str) -> None:
        self.client.delete_message(QueueUrl=queue_url, ReceiptHandle=receipt_handle)

    def get_queue_depth(self, queue_url: str) -> int:
        resp = self.client.get_queue_attributes(
            QueueUrl=queue_url,
            AttributeNames=["ApproximateNumberOfMessages"],
        )
        return int(resp.get("Attributes", {}).get("ApproximateNumberOfMessages", 0))


class DynamoDBStateRepository:
    """Amazon DynamoDB adapter for record status, attempts and metrics."""

    def __init__(
        self,
        *,
        status_table: str,
        attempts_table: str,
        metrics_table: str,
        region_name: str | None = None,
        resource: Any | None = None,
    ):
        self.status_table_name = status_table
        self.attempts_table_name = attempts_table
        self.metrics_table_name = metrics_table
        self._region_name = region_name
        self._resource = resource

    @property
    def resource(self) -> Any:
        if self._resource is None:
            import boto3  # type: ignore[import-untyped]

            self._resource = boto3.resource("dynamodb", region_name=self._region_name)
        return self._resource

    def _table(self, name: str) -> Any:
        return self.resource.Table(name)

    def put_status(self, item: Mapping[str, Any]) -> None:
        self._table(self.status_table_name).put_item(Item=_to_ddb_value(dict(item)))

    def update_status(self, record_id: str, updates: Mapping[str, Any]) -> dict[str, Any]:
        clean = dict(updates)
        clean["updated_at_utc"] = utc_now_iso()
        expr_names: dict[str, str] = {}
        expr_vals: dict[str, Any] = {}
        parts: list[str] = []
        for idx, (k, v) in enumerate(clean.items()):
            nk = f"#f{idx}"
            vk = f":v{idx}"
            expr_names[nk] = str(k)
            expr_vals[vk] = _to_ddb_value(v)
            parts.append(f"{nk} = {vk}")
        resp = self._table(self.status_table_name).update_item(
            Key={"record_id": str(record_id)},
            UpdateExpression="SET " + ", ".join(parts),
            ExpressionAttributeNames=expr_names,
            ExpressionAttributeValues=expr_vals,
            ReturnValues="ALL_NEW",
        )
        return _from_ddb_value(resp.get("Attributes", {}))

    def get_status(self, record_id: str) -> dict[str, Any] | None:
        resp = self._table(self.status_table_name).get_item(Key={"record_id": str(record_id)})
        item = resp.get("Item")
        return _from_ddb_value(item) if item is not None else None

    def put_attempt(self, item: Mapping[str, Any]) -> None:
        self._table(self.attempts_table_name).put_item(Item=_to_ddb_value(dict(item)))

    def list_attempts(self, record_id: str) -> list[dict[str, Any]]:
        from boto3.dynamodb.conditions import Key  # type: ignore[import-untyped]

        resp = self._table(self.attempts_table_name).query(
            KeyConditionExpression=Key("record_id").eq(str(record_id))
        )
        return [_from_ddb_value(it) for it in resp.get("Items", [])]

    def put_metrics(self, metric_scope: str, metric_key: str, payload: Mapping[str, Any]) -> None:
        item = dict(payload)
        item["metric_scope"] = metric_scope
        item["metric_key"] = metric_key
        self._table(self.metrics_table_name).put_item(Item=_to_ddb_value(item))

    def get_metrics(self, metric_scope: str, metric_key: str) -> dict[str, Any] | None:
        resp = self._table(self.metrics_table_name).get_item(
            Key={"metric_scope": metric_scope, "metric_key": metric_key}
        )
        item = resp.get("Item")
        return _from_ddb_value(item) if item is not None else None

    def record_outcome_metric(
        self,
        execution_id: str,
        *,
        outcome: str,
        failure_class: str | None = None,
        priority_band: str | None = None,
        latency_ms: float | None = None,
        checksum_matched: bool | None = None,
    ) -> dict[str, Any]:
        scope = f"execution:{execution_id}"
        key = "summary"
        current = self.get_metrics(scope, key) or {
            "metric_scope": scope,
            "metric_key": key,
            "total_records": 0,
            "recovered_count": 0,
            "delivered_count": 0,
            "quarantined_count": 0,
            "privacy_blocked_count": 0,
            "failed_count": 0,
            "checksum_checked": 0,
            "checksum_matched": 0,
            "recovery_latencies_ms": [],
            "by_failure_class": {},
            "by_priority_band": {},
        }
        current["total_records"] = int(current["total_records"]) + 1
        outcome_l = outcome.lower()
        counter_field = {
            "recovered": "recovered_count",
            "delivered": "delivered_count",
            "privacy_blocked": "privacy_blocked_count",
            "quarantined": "quarantined_count",
            "failed": "failed_count",
        }.get(outcome_l)
        if counter_field:
            current[counter_field] = int(current[counter_field]) + 1
        if failure_class:
            fc = dict(current.get("by_failure_class") or {})
            fc[failure_class] = int(fc.get(failure_class, 0)) + 1
            current["by_failure_class"] = fc
        if priority_band:
            pb = dict(current.get("by_priority_band") or {})
            pb[priority_band] = int(pb.get(priority_band, 0)) + 1
            current["by_priority_band"] = pb
        if latency_ms is not None:
            lat = list(current.get("recovery_latencies_ms") or [])
            lat.append(round(float(latency_ms), 3))
            current["recovery_latencies_ms"] = lat
        if checksum_matched is not None:
            current["checksum_checked"] = int(current["checksum_checked"]) + 1
            if checksum_matched:
                current["checksum_matched"] = int(current["checksum_matched"]) + 1
        current["updated_at_utc"] = utc_now_iso()
        self.put_metrics(scope, key, current)
        return current


# --------------------------------------------------------------------------- #
# Bundle for dependency injection into Lambda handlers
# --------------------------------------------------------------------------- #
@dataclass
class CloudResources:
    config: CloudConfig
    object_store: ObjectStore
    queue_client: QueueClient
    state_repo: StateRepository
    metrics: MetricPublisher
    logger: StructuredLogger = field(default_factory=lambda: StructuredLogger("cloud_pipeline"))

    @classmethod
    def in_memory(
        cls,
        config: CloudConfig | None = None,
        *,
        component: str = "cloud_pipeline",
        capture_logs: list[dict[str, Any]] | None = None,
    ) -> "CloudResources":
        cfg = config or CloudConfig()
        return cls(
            config=cfg,
            object_store=InMemoryObjectStore(
                require_kms=bool(cfg.kms_key_id),
                default_kms_key_id=cfg.kms_key_id,
            ),
            queue_client=InMemoryQueueClient(),
            state_repo=InMemoryStateRepository(),
            metrics=InMemoryMetricPublisher(namespace=cfg.cw_namespace),
            logger=StructuredLogger(component, capture=capture_logs if capture_logs is not None else []),
        )

    @classmethod
    def from_aws_env(cls, *, component: str = "cloud_pipeline") -> "CloudResources":
        cfg = CloudConfig.from_env()
        return cls(
            config=cfg,
            object_store=S3ObjectStore(
                region_name=cfg.aws_region,
                kms_key_id=cfg.kms_key_id,
            ),
            queue_client=SQSPriorityQueueClient(region_name=cfg.aws_region),
            state_repo=DynamoDBStateRepository(
                status_table=cfg.status_table,
                attempts_table=cfg.attempts_table,
                metrics_table=cfg.metrics_table,
                region_name=cfg.aws_region,
            ),
            metrics=CloudWatchMetricPublisher(
                namespace=cfg.cw_namespace,
                region_name=cfg.aws_region,
            ),
            logger=StructuredLogger(component),
        )
