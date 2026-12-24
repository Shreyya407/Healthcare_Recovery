"""In-memory S3 and DynamoDB adapters for local Lane A tests.

These adapters are used only by ``aws/lane_a/runner.py`` and by pytest. The
deployed Lambda handlers import ``aws.lane_a.common`` only, and the build
staging step (``scripts/lane_a_build_stage.py``) does not copy this module
into the Lambda bundle.
"""

from __future__ import annotations

from typing import Any, Mapping

from aws.lane_a.common import utc_now_iso


class InMemoryS3:
    """In-memory S3 stand-in for local tests. No AWS credentials needed."""

    def __init__(self, objects: Mapping[tuple[str, str], bytes] | None = None):
        self.objects: dict[tuple[str, str], bytes] = dict(objects or {})
        self.metadata: dict[tuple[str, str], dict[str, str]] = {}

    def put_object(
        self, bucket: str, key: str, body: bytes | str, metadata: Mapping[str, Any] | None = None
    ) -> None:
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.objects[(bucket, key)] = bytes(body)
        self.metadata[(bucket, key)] = {str(k): str(v) for k, v in (metadata or {}).items()}

    def get_object(self, bucket: str, key: str) -> bytes:
        try:
            return self.objects[(bucket, key)]
        except KeyError:
            raise KeyError(f"s3://{bucket}/{key}") from None

    def exists(self, bucket: str, key: str) -> bool:
        return (bucket, key) in self.objects

    def delete_object(self, bucket: str, key: str) -> None:
        self.objects.pop((bucket, key), None)
        self.metadata.pop((bucket, key), None)

    def list_objects(self, bucket: str, prefix: str = "") -> list[str]:
        return sorted(k for (b, k) in self.objects if b == bucket and k.startswith(prefix))


class InMemoryDynamoDB:
    """In-memory DynamoDB execution-state table for local tests."""

    def __init__(self) -> None:
        self.items: dict[str, dict[str, Any]] = {}

    def _blank_item(self, execution_id: str) -> dict[str, Any]:
        return {
            "execution_id": execution_id,
            "stage": "",
            "status": "",
            "record_count": 0,
            "valid_count": 0,
            "invalid_count": 0,
            "failure_category": "",
            "checksum": "",
            "updated_at": "",
        }

    def put_state(self, execution_id: str, fields: Mapping[str, Any]) -> dict[str, Any]:
        item = self.items.get(execution_id, self._blank_item(execution_id))
        item = dict(item)
        item.update(fields)
        item["execution_id"] = execution_id
        if not item.get("updated_at"):
            item["updated_at"] = utc_now_iso()
        self.items[execution_id] = item
        return dict(item)

    def get_state(self, execution_id: str) -> dict[str, Any] | None:
        item = self.items.get(execution_id)
        return dict(item) if item is not None else None
