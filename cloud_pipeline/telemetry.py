"""Structured JSON logging (PHI/secret-redacted) and CloudWatch metric helpers."""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol

from cloud_pipeline.contracts import utc_now_iso


REDACTED_KEYS: frozenset[str] = frozenset(
    {
        "ssn",
        "passport",
        "drivers",
        "address",
        "phone",
        "phone_number",
        "first",
        "last",
        "middle",
        "maiden",
        "birthdate",
        "deathdate",
        "zip",
        "payload",
        "payload_text",
        "raw_payload",
        "aws_access_key_id",
        "aws_secret_access_key",
        "aws_session_token",
        "secret",
        "password",
        "token",
    }
)


def sanitize_for_log(data: Any) -> Any:
    """Recursively redact sensitive PHI and credential keys before logging."""
    if isinstance(data, Mapping):
        out: dict[str, Any] = {}
        for k, v in data.items():
            if str(k).strip().lower() in REDACTED_KEYS:
                out[str(k)] = "[REDACTED]"
            else:
                out[str(k)] = sanitize_for_log(v)
        return out
    if isinstance(data, (list, tuple)):
        return [sanitize_for_log(item) for item in data]
    return data


class StructuredLogger:
    """Emits single-line JSON logs safe for CloudWatch Logs Insights."""

    def __init__(self, component: str, *, capture: list[dict[str, Any]] | None = None):
        self.component = component
        self.capture = capture

    def emit(self, level: str, event: str, **fields: Any) -> dict[str, Any]:
        entry = {
            "timestamp_utc": utc_now_iso(),
            "level": level.upper(),
            "component": self.component,
            "event": event,
            **sanitize_for_log(fields),
        }
        if self.capture is not None:
            self.capture.append(entry)
        else:
            sys.stdout.write(json.dumps(entry, sort_keys=True, default=str) + "\n")
        return entry

    def info(self, event: str, **fields: Any) -> dict[str, Any]:
        return self.emit("INFO", event, **fields)

    def warning(self, event: str, **fields: Any) -> dict[str, Any]:
        return self.emit("WARNING", event, **fields)

    def error(self, event: str, **fields: Any) -> dict[str, Any]:
        return self.emit("ERROR", event, **fields)


class MetricPublisher(Protocol):
    def put_metric(
        self,
        name: str,
        value: float,
        *,
        unit: str = "Count",
        dimensions: Mapping[str, str] | None = None,
    ) -> None: ...


@dataclass
class InMemoryMetricPublisher:
    """Captures emitted CloudWatch metrics for local runs and unit tests."""

    namespace: str = "HealthcareRecovery/Phase3"
    events: list[dict[str, Any]] = field(default_factory=list)
    totals: dict[str, float] = field(default_factory=lambda: defaultdict(float))

    def put_metric(
        self,
        name: str,
        value: float,
        *,
        unit: str = "Count",
        dimensions: Mapping[str, str] | None = None,
    ) -> None:
        val = float(value)
        self.events.append(
            {
                "namespace": self.namespace,
                "name": name,
                "value": val,
                "unit": unit,
                "dimensions": dict(dimensions or {}),
                "timestamp_utc": utc_now_iso(),
            }
        )
        if unit == "Count":
            self.totals[name] += val


class CloudWatchMetricPublisher:
    """Publishes custom metrics to Amazon CloudWatch (lazy boto3 import)."""

    def __init__(self, namespace: str, *, region_name: str | None = None, client: Any | None = None):
        self.namespace = namespace
        self._region_name = region_name
        self._client = client

    @property
    def client(self) -> Any:
        if self._client is None:
            import boto3  # type: ignore[import-untyped]

            self._client = boto3.client("cloudwatch", region_name=self._region_name)
        return self._client

    def put_metric(
        self,
        name: str,
        value: float,
        *,
        unit: str = "Count",
        dimensions: Mapping[str, str] | None = None,
    ) -> None:
        datum: dict[str, Any] = {
            "MetricName": name,
            "Value": float(value),
            "Unit": unit,
        }
        if dimensions:
            datum["Dimensions"] = [
                {"Name": str(k), "Value": str(v)} for k, v in sorted(dimensions.items())
            ]
        self.client.put_metric_data(Namespace=self.namespace, MetricData=[datum])
