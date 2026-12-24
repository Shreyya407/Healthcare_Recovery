"""Lambda 6: Quarantine, delivery completion, DLQ alerting, and DynamoDB metrics.

Multiplexed cleanly by ``event["operation"]`` (or ``default`` = ``record_metrics``)
so Step Functions can invoke one least-privilege state-management Lambda for
terminal actions without duplicating boilerplate.
"""

from __future__ import annotations

from typing import Any, Mapping

from cloud_pipeline.adapters import CloudResources
from cloud_pipeline.contracts import (
    STATUS_DELIVERED,
    STATUS_FAILED,
    STATUS_PRIVACY_BLOCKED,
    STATUS_QUARANTINED,
    format_s3_uri,
    sanitized_dlq_payload,
    utc_now_iso,
    validate_record_envelope,
)


def handle(
    event: Mapping[str, Any],
    context: Any = None,
    *,
    resources: CloudResources | None = None,
) -> dict[str, Any]:
    res = resources or CloudResources.from_aws_env(component="status_lambda")
    cfg = res.config
    env = validate_record_envelope(event)
    record_id = env["record_id"]
    exec_id = env["execution_id"]
    operation = str(env.get("operation") or "record_metrics").strip().lower()

    if operation == "quarantine":
        privacy_blocked = not bool(
            env.get("privacy_allowed", (env.get("privacy") or {}).get("allowed", True))
        )
        error_info = env.get("error") or {}
        if privacy_blocked:
            status = STATUS_PRIVACY_BLOCKED
            outcome = "privacy_blocked"
            reason = "privacy_policy_denied:" + ",".join(
                (env.get("privacy") or {}).get("reasons") or ["policy_blocked"]
            )
            failure_class = "privacy_violation"
        elif error_info:
            status = STATUS_FAILED
            outcome = "failed"
            reason = str(error_info.get("Cause") or error_info.get("Error") or "workflow_error")
            failure_class = env.get("failure_class")
        else:
            status = STATUS_QUARANTINED
            outcome = "quarantined"
            failure_class = env.get("failure_class") or "invalid_format"
            reason = f"quarantined:{failure_class}"

        q_bucket = cfg.bucket_for("quarantined")
        q_key = cfg.key_for("quarantined", record_id)
        q_uri = format_s3_uri(q_bucket, q_key)
        quarantine_manifest = {
            "record_id": record_id,
            "execution_id": exec_id,
            "data_classification": str(env.get("data_classification", "synthetic-synthea")),
            "status": status,
            "outcome": outcome,
            "reason": reason,
            "failure_class": failure_class,
            "incoming_uri": env.get("incoming_uri", ""),
            "original_uri": env.get("original_uri", ""),
            "sensitivity_label": str(env.get("sensitivity_label", "")),
            "urgency_tier": str(env.get("urgency_tier", "")),
            "priority_band": str(env.get("priority_band", "")),
            "privacy": env.get("privacy"),
            "quarantined_at_utc": utc_now_iso(),
        }
        put_meta = res.object_store.put_json(
            q_bucket,
            q_key,
            quarantine_manifest,
            metadata={
                "record_id": record_id,
                "stage": "quarantined",
                "status": status,
                "data_classification": quarantine_manifest["data_classification"],
            },
            kms_key_id=cfg.kms_key_id,
        )

        # Ensure an alertable PHI-free message lands on the DLQ if requested or on error.
        send_dlq = bool(env.get("send_to_dlq", False) or error_info)
        dlq_msg_id = None
        if send_dlq:
            dlq_body = sanitized_dlq_payload(
                env,
                reason=reason,
                failure_class=failure_class,
                stage="quarantine",
                error_type=str(error_info.get("Error") or "") or None,
                quarantined_uri=q_uri,
            )
            dlq_sent = res.queue_client.send_message(
                cfg.dlq_url,
                dlq_body,
                attributes={"record_id": record_id, "status": status, "reason": outcome},
            )
            dlq_msg_id = dlq_sent["MessageId"]
            res.metrics.put_metric("DLQMessages", 1.0, dimensions={"Reason": outcome})

        res.state_repo.update_status(
            record_id,
            {
                "execution_id": exec_id,
                "status": status,
                "outcome": outcome,
                "failure_class": failure_class or "none",
                "quarantined_uri": q_uri,
                "quarantined_sha256": put_meta["sha256"],
                "quarantine_reason": reason,
                "dlq_message_id": dlq_msg_id or "",
            },
        )
        res.metrics.put_metric(
            "RecordsQuarantined",
            1.0,
            dimensions={"Outcome": outcome},
        )
        res.logger.warning(
            "record_quarantined",
            record_id=record_id,
            execution_id=exec_id,
            status=status,
            outcome=outcome,
            quarantined_uri=q_uri,
        )

        out = dict(env)
        out["status"] = status
        out["outcome"] = outcome
        out["quarantined_uri"] = q_uri
        out["quarantine_reason"] = reason
        if dlq_msg_id:
            out["dlq_message_id"] = dlq_msg_id
        return out

    if operation == "deliver":
        delivered_at = utc_now_iso()
        res.state_repo.update_status(
            record_id,
            {
                "execution_id": exec_id,
                "status": STATUS_DELIVERED,
                "outcome": "delivered",
                "delivered_at_utc": delivered_at,
            },
        )
        res.metrics.put_metric(
            "RecordsDelivered",
            1.0,
            dimensions={"PriorityBand": str(env.get("priority_band") or "standard")},
        )
        res.logger.info(
            "record_delivered",
            record_id=record_id,
            execution_id=exec_id,
            priority_band=env.get("priority_band"),
        )
        out = dict(env)
        out["status"] = STATUS_DELIVERED
        out["outcome"] = "delivered"
        out["delivered_at_utc"] = delivered_at
        return out

    if operation == "record_metrics":
        outcome = str(env.get("outcome") or "delivered")
        summary = res.state_repo.record_outcome_metric(
            exec_id,
            outcome=outcome,
            failure_class=env.get("failure_class"),
            priority_band=env.get("priority_band"),
            latency_ms=env.get("recovery_latency_ms"),
            checksum_matched=env.get("checksum_matched"),
        )
        res.metrics.put_metric(
            "RecordsProcessed",
            1.0,
            dimensions={"Outcome": outcome},
        )
        out = dict(env)
        out["metrics_summary"] = {
            "total_records": summary["total_records"],
            "recovered_count": summary["recovered_count"],
            "delivered_count": summary["delivered_count"],
            "quarantined_count": summary["quarantined_count"],
            "privacy_blocked_count": summary["privacy_blocked_count"],
            "failed_count": summary["failed_count"],
            "checksum_matched": summary["checksum_matched"],
            "checksum_checked": summary["checksum_checked"],
        }
        return out

    raise ValueError(f"Unsupported status handler operation: {operation!r}")


def lambda_handler(event: Mapping[str, Any], context: Any = None) -> dict[str, Any]:
    return handle(event, context)
