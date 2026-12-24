"""Lambda 4: Priority Dispatcher for Amazon SQS priority queues and DLQ.

Routes records to ``critical``, ``urgent``, or ``standard`` SQS queues based
on the computed priority band and urgency tier. Non-auto-recoverable records
(``invalid_format``, ``privacy_violation``) are NEVER sent to worker queues;
only sanitized PHI-free metadata is routed to the Dead-Letter Queue (DLQ).
"""

from __future__ import annotations

from typing import Any, Mapping

from cloud_pipeline.adapters import CloudResources
from cloud_pipeline.contracts import (
    STATUS_DISPATCHED,
    sanitized_dlq_payload,
    utc_now_iso,
    validate_record_envelope,
)


_BAND_ORDER: dict[str, int] = {"standard": 0, "urgent": 1, "critical": 2}


def _select_band(event: Mapping[str, Any]) -> str:
    """Choose SQS priority queue using the higher of urgency tier and score band.

    Matches Phase 2 ``QUEUE_BY_TIER`` (P0 -> critical, P1 -> urgent,
    P2 -> standard) so a critical patient is never demoted below ``critical``,
    while allowing high priority scores (e.g., overdue deadline + high failure
    severity) to promote lower tiers upward.
    """
    tier = str(event.get("urgency_tier") or "P2").strip().upper()
    tier_band = {"P0": "critical", "P1": "urgent", "P2": "standard"}.get(tier, "standard")
    score_band = str(event.get("priority_band") or "").strip().lower()
    if score_band not in _BAND_ORDER:
        return tier_band
    return tier_band if _BAND_ORDER[tier_band] >= _BAND_ORDER[score_band] else score_band


def handle(
    event: Mapping[str, Any],
    context: Any = None,
    *,
    resources: CloudResources | None = None,
) -> dict[str, Any]:
    res = resources or CloudResources.from_aws_env(component="dispatcher_lambda")
    cfg = res.config
    env = validate_record_envelope(event)
    record_id = env["record_id"]

    privacy_allowed = bool(env.get("privacy_allowed", (env.get("privacy") or {}).get("allowed", False)))
    auto_recover = bool(env.get("auto_recover", (env.get("recovery_plan") or {}).get("auto_recover", True)))
    failure_class = env.get("failure_class")
    band = _select_band(env)

    # Fail-closed routing: privacy denials and unrecoverable failures go to DLQ only.
    if not privacy_allowed or not auto_recover:
        reason = (
            "privacy_policy_denied"
            if not privacy_allowed
            else f"non_auto_recoverable:{failure_class or 'unknown'}"
        )
        dlq_body = sanitized_dlq_payload(
            env,
            reason=reason,
            failure_class=failure_class or ("privacy_violation" if not privacy_allowed else None),
            stage="dispatcher",
        )
        sent = res.queue_client.send_message(
            cfg.dlq_url,
            dlq_body,
            attributes={
                "record_id": record_id,
                "reason": reason,
                "failure_class": str(dlq_body["failure_class"] or "none"),
                "priority_band": band,
            },
        )
        res.metrics.put_metric(
            "DLQMessages",
            1.0,
            dimensions={"Reason": reason.split(":")[0]},
        )
        res.state_repo.update_status(
            record_id,
            {
                "execution_id": env["execution_id"],
                "dispatched_queue": "dlq",
                "dispatched_queue_url": cfg.dlq_url,
                "sqs_message_id": sent["MessageId"],
                "dispatched_at_utc": utc_now_iso(),
            },
        )
        res.logger.warning(
            "routed_to_dlq",
            record_id=record_id,
            execution_id=env["execution_id"],
            reason=reason,
            sqs_message_id=sent["MessageId"],
        )
        out = dict(env)
        out["dispatch"] = {
            "queue_name": "dlq",
            "queue_url": cfg.dlq_url,
            "sqs_message_id": sent["MessageId"],
            "reason": reason,
        }
        return out

    queue_url = cfg.queue_url_for(band)
    worker_body = {
        "record_id": record_id,
        "execution_id": env["execution_id"],
        "original_uri": env.get("original_uri", ""),
        "incoming_uri": env.get("incoming_uri", ""),
        "original_sha256": env.get("original_sha256", ""),
        "urgency_tier": str(env.get("urgency_tier", "P2")),
        "priority_band": band,
        "priority_score": float(env.get("priority_score", 0.0) or 0.0),
        "failure_class": failure_class,
        "recovery_action": env.get("recovery_action", "none"),
        "sensitivity_label": str(env.get("sensitivity_label", "")),
        "enqueued_at_utc": utc_now_iso(),
    }
    sent = res.queue_client.send_message(
        queue_url,
        worker_body,
        attributes={
            "record_id": record_id,
            "urgency_tier": worker_body["urgency_tier"],
            "priority_band": band,
            "priority_score": f"{worker_body['priority_score']:.6f}",
            "failure_class": str(failure_class or "none"),
            "recovery_action": str(worker_body["recovery_action"] or "none"),
        },
    )
    res.state_repo.update_status(
        record_id,
        {
            "execution_id": env["execution_id"],
            "status": STATUS_DISPATCHED,
            "dispatched_queue": band,
            "dispatched_queue_url": queue_url,
            "sqs_message_id": sent["MessageId"],
            "dispatched_at_utc": worker_body["enqueued_at_utc"],
        },
    )
    res.metrics.put_metric(
        "RecordsDispatched",
        1.0,
        dimensions={"PriorityBand": band, "UrgencyTier": worker_body["urgency_tier"]},
    )
    if worker_body["urgency_tier"] == "P0":
        res.metrics.put_metric("P0DispatchedCount", 1.0)
    res.logger.info(
        "dispatched_to_priority_queue",
        record_id=record_id,
        execution_id=env["execution_id"],
        queue_name=band,
        priority_score=worker_body["priority_score"],
        sqs_message_id=sent["MessageId"],
    )

    out = dict(env)
    out["dispatch"] = {
        "queue_name": band,
        "queue_url": queue_url,
        "sqs_message_id": sent["MessageId"],
        "reason": "priority_dispatch",
    }
    return out


def lambda_handler(event: Mapping[str, Any], context: Any = None) -> dict[str, Any]:
    return handle(event, context)
