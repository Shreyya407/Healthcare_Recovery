"""AWS adapter for the Lane A integration bridge (local runner only).

Uses boto3 only when this adapter is built. No Lambda in the Lane A stack
imports this module, so the deployed handlers stay small and unchanged.

Least data: reads DynamoDB execution items, Step Functions execution input
(metadata only) and S3 object sizes (HeadObject). It never reads record
payloads. Writes go to separate ``recovery#`` tracking items and to the
``recovery-plans/`` and ``recovery-runs/`` S3 prefixes.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any, Mapping

from integration.lane_a_bridge import TRACKING_KEY_PREFIX

DEFAULT_STACK_NAME = "healthcare-recovery-lane-a-dev"


def _plain(value: Any) -> Any:
    """Convert DynamoDB Decimal values to plain Python numbers."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def _to_ddb(value: Any) -> Any:
    """Convert records to DynamoDB-safe values."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return value
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, dict):
        return {str(k): _to_ddb(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_ddb(v) for v in value]
    return value


class AwsLaneAAdapter:
    """Live adapter that reads and writes Lane A resources."""

    def __init__(
        self,
        *,
        stack_name: str = DEFAULT_STACK_NAME,
        profile: str | None = None,
        region: str | None = None,
        session: Any = None,
    ):
        import boto3  # imported only when the live adapter is used

        self.session = session or boto3.Session(profile_name=profile, region_name=region)
        cfn = self.session.client("cloudformation")
        stack = cfn.describe_stacks(StackName=stack_name)["Stacks"][0]
        outputs = {o["OutputKey"]: o["OutputValue"] for o in stack.get("Outputs", [])}
        self.bucket = outputs["LaneABucketName"]
        self.table_name = outputs["LaneAExecutionsTableName"]
        self.state_machine_arn = outputs["LaneAStateMachineArn"]
        self.region = self.session.region_name or ""
        self._s3 = self.session.client("s3")
        self._sfn = self.session.client("stepfunctions")
        self._table = self.session.resource("dynamodb").Table(self.table_name)
        self.default_bucket = self.bucket

    # ------------------------------------------------------------------ read
    def list_failed_executions(
        self, execution_id_prefix: str | None = None
    ) -> list[dict[str, Any]]:
        from boto3.dynamodb.conditions import Attr

        condition = Attr("status").is_in(["FAILED", "INVALID"]) & ~Attr(
            "execution_id"
        ).begins_with(TRACKING_KEY_PREFIX)
        if execution_id_prefix:
            condition = condition & Attr("execution_id").begins_with(execution_id_prefix)

        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {"FilterExpression": condition}
        while True:
            response = self._table.scan(**kwargs)
            items.extend(_plain(item) for item in response.get("Items", []))
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break
            kwargs["ExclusiveStartKey"] = last_key
        return sorted(items, key=lambda item: str(item.get("execution_id", "")))

    def _execution_arn(self, execution_id: str) -> str:
        return self.state_machine_arn.replace(":stateMachine:", ":execution:", 1) + ":" + execution_id

    def get_execution_input(self, execution_id: str) -> dict[str, Any]:
        try:
            desc = self._sfn.describe_execution(executionArn=self._execution_arn(execution_id))
            data = json.loads(desc.get("input") or "{}")
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def object_size(self, key: str) -> int | None:
        if not key:
            return None
        try:
            return int(self._s3.head_object(Bucket=self.bucket, Key=key)["ContentLength"])
        except Exception:
            return None

    def get_state(self, execution_id: str) -> dict[str, Any] | None:
        response = self._table.get_item(
            Key={"execution_id": execution_id}, ConsistentRead=True
        )
        item = response.get("Item")
        return _plain(item) if item else None

    def describe_execution(self, execution_arn: str) -> dict[str, Any]:
        return self._sfn.describe_execution(executionArn=execution_arn)

    # ----------------------------------------------------------------- write
    def start_recovery_execution(self, event: Mapping[str, Any]) -> dict[str, Any]:
        response = self._sfn.start_execution(
            stateMachineArn=self.state_machine_arn,
            name=str(event["execution_id"]),
            input=json.dumps(dict(event), sort_keys=True),
        )
        return {
            "execution_id": str(event["execution_id"]),
            "execution_arn": str(response.get("executionArn") or ""),
        }

    def put_plan(self, key: str, payload: Mapping[str, Any]) -> None:
        body = json.dumps(dict(payload), sort_keys=True, default=str).encode("utf-8")
        self._s3.put_object(
            Bucket=self.bucket,
            Key=key,
            Body=body,
            ContentType="application/json",
            ServerSideEncryption="AES256",
        )

    def put_tracking_record(self, record: Mapping[str, Any]) -> None:
        self._table.put_item(Item={str(k): _to_ddb(v) for k, v in record.items()})

    # ---------------------------------------------------- smoke-test helpers
    def list_keys(self, prefix: str) -> list[str]:
        keys: list[str] = []
        paginator = self._s3.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.bucket, Prefix=prefix):
            keys.extend(obj["Key"] for obj in page.get("Contents", []))
        return keys

    def delete_key(self, key: str) -> None:
        self._s3.delete_object(Bucket=self.bucket, Key=key)

    def delete_state(self, execution_id: str) -> None:
        self._table.delete_item(Key={"execution_id": execution_id})
