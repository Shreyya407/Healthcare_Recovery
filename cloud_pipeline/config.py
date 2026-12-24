"""Environment-driven configuration for Phase 3 AWS Cloud Integration.

No AWS credentials, secret keys, or account IDs are stored in source control.
Configuration is loaded exclusively from environment variables (injected by
AWS SAM/Lambda in cloud deployments, or constructed explicitly in tests).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Mapping


DEFAULT_PREFIXES: dict[str, str] = {
    "original": "original",
    "incoming": "incoming",
    "recovered": "recovered",
    "quarantined": "quarantined",
    "models": "models",
}


def _env_bool(env: Mapping[str, str], key: str, default: bool) -> bool:
    raw = env.get(key)
    if raw is None or raw == "":
        return default
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def _clean_prefix(value: str) -> str:
    return value.strip().strip("/")


@dataclass(frozen=True)
class CloudConfig:
    """Immutable runtime configuration for Phase 3 services and Lambdas."""

    # Region & environment metadata (no credentials)
    aws_region: str = "ap-south-1"
    environment: str = "local"

    # S3 bucket (single bucket with logical prefixes by default, or per-stage overrides)
    data_bucket: str = "hc-recovery-synthetic-local"
    original_bucket: str = ""
    incoming_bucket: str = ""
    recovered_bucket: str = ""
    quarantined_bucket: str = ""
    original_prefix: str = "original"
    incoming_prefix: str = "incoming"
    recovered_prefix: str = "recovered"
    quarantined_prefix: str = "quarantined"
    model_prefix: str = "models"
    model_key: str = "models/urgency_model.pkl"
    model_json_key: str = "models/urgency_model_weights.json"

    # SQS priority queues + DLQ
    critical_queue_url: str = "local://sqs/hc-recovery-critical"
    urgent_queue_url: str = "local://sqs/hc-recovery-urgent"
    standard_queue_url: str = "local://sqs/hc-recovery-standard"
    dlq_url: str = "local://sqs/hc-recovery-dlq"

    # DynamoDB tables
    status_table: str = "hc-recovery-record-status"
    attempts_table: str = "hc-recovery-attempts"
    metrics_table: str = "hc-recovery-metrics"

    # Security / KMS / Privacy Policy defaults
    kms_key_id: str = "alias/hc-recovery-kms"
    iam_role: str = "clinical-recovery-agent"
    encryption: str = "AES-256-KMS"
    default_destination: str = "internal_clinical"

    # CloudWatch monitoring
    cw_namespace: str = "HealthcareRecovery/Phase3"

    # Operational controls
    max_recovery_attempts: int = 3
    require_synthetic_tag: bool = True
    allowed_data_classifications: tuple[str, ...] = field(
        default_factory=lambda: ("synthetic-synthea", "synthetic")
    )

    def bucket_for(self, stage: str) -> str:
        """Return the configured S3 bucket for a pipeline stage."""
        override = {
            "original": self.original_bucket,
            "incoming": self.incoming_bucket,
            "recovered": self.recovered_bucket,
            "quarantined": self.quarantined_bucket,
            "models": self.data_bucket,
        }.get(stage, "")
        return override or self.data_bucket

    def prefix_for(self, stage: str) -> str:
        """Return the normalized S3 key prefix for a pipeline stage."""
        raw = {
            "original": self.original_prefix,
            "incoming": self.incoming_prefix,
            "recovered": self.recovered_prefix,
            "quarantined": self.quarantined_prefix,
            "models": self.model_prefix,
        }.get(stage)
        if raw is None:
            raise ValueError(f"Unknown S3 stage: {stage!r}")
        return _clean_prefix(raw)

    def key_for(self, stage: str, record_id: str, suffix: str = ".json") -> str:
        """Build a safe deterministic S3 key for a stage and record id."""
        safe_id = str(record_id).strip().replace("..", "").lstrip("/").replace("\\", "/")
        if not safe_id:
            raise ValueError("record_id must be non-empty")
        prefix = self.prefix_for(stage)
        name = safe_id if safe_id.endswith(suffix) else f"{safe_id}{suffix}"
        return f"{prefix}/{name}" if prefix else name

    def queue_url_for(self, band: str) -> str:
        """Map priority band (critical/urgent/standard/dlq) to SQS queue URL."""
        key = str(band or "").strip().lower()
        mapping = {
            "critical": self.critical_queue_url,
            "p0": self.critical_queue_url,
            "urgent": self.urgent_queue_url,
            "p1": self.urgent_queue_url,
            "standard": self.standard_queue_url,
            "p2": self.standard_queue_url,
            "dlq": self.dlq_url,
        }
        if key not in mapping:
            raise ValueError(f"Unknown queue band: {band!r}")
        return mapping[key]

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "CloudConfig":
        """Load configuration from environment variables."""
        e = os.environ if env is None else env
        return cls(
            aws_region=e.get("AWS_REGION") or e.get("AWS_DEFAULT_REGION") or "ap-south-1",
            environment=e.get("HC_ENVIRONMENT", "dev"),
            data_bucket=e.get("HC_DATA_BUCKET", "hc-recovery-synthetic-local"),
            original_bucket=e.get("HC_ORIGINAL_BUCKET", ""),
            incoming_bucket=e.get("HC_INCOMING_BUCKET", ""),
            recovered_bucket=e.get("HC_RECOVERED_BUCKET", ""),
            quarantined_bucket=e.get("HC_QUARANTINED_BUCKET", ""),
            original_prefix=e.get("HC_ORIGINAL_PREFIX", "original"),
            incoming_prefix=e.get("HC_INCOMING_PREFIX", "incoming"),
            recovered_prefix=e.get("HC_RECOVERED_PREFIX", "recovered"),
            quarantined_prefix=e.get("HC_QUARANTINED_PREFIX", "quarantined"),
            model_prefix=e.get("HC_MODEL_PREFIX", "models"),
            model_key=e.get("HC_MODEL_KEY", "models/urgency_model.pkl"),
            model_json_key=e.get("HC_MODEL_JSON_KEY", "models/urgency_model_weights.json"),
            critical_queue_url=e.get("HC_SQS_CRITICAL_URL", "local://sqs/hc-recovery-critical"),
            urgent_queue_url=e.get("HC_SQS_URGENT_URL", "local://sqs/hc-recovery-urgent"),
            standard_queue_url=e.get("HC_SQS_STANDARD_URL", "local://sqs/hc-recovery-standard"),
            dlq_url=e.get("HC_SQS_DLQ_URL", "local://sqs/hc-recovery-dlq"),
            status_table=e.get("HC_DDB_STATUS_TABLE", "hc-recovery-record-status"),
            attempts_table=e.get("HC_DDB_ATTEMPTS_TABLE", "hc-recovery-attempts"),
            metrics_table=e.get("HC_DDB_METRICS_TABLE", "hc-recovery-metrics"),
            kms_key_id=e.get("HC_KMS_KEY_ID", ""),
            iam_role=e.get("HC_IAM_ROLE_NAME", "clinical-recovery-agent"),
            encryption=e.get("HC_REQUIRED_ENCRYPTION", "AES-256-KMS"),
            default_destination=e.get("HC_ALLOWED_DESTINATION", "internal_clinical"),
            cw_namespace=e.get("HC_CW_NAMESPACE", "HealthcareRecovery/Phase3"),
            max_recovery_attempts=int(e.get("HC_MAX_RECOVERY_ATTEMPTS", "3")),
            require_synthetic_tag=_env_bool(e, "HC_REQUIRE_SYNTHETIC_TAG", True),
        )
