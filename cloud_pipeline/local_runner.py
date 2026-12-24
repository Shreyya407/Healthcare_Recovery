"""Local workflow orchestrator mirroring the Phase 3 Step Functions ASL.

Executes the exact state transitions, Choice routing, retry/catch behavior,
real S3 recovery, SQS priority dispatch, DynamoDB persistence, and CloudWatch
metric publishing using either ``InMemory`` adapters or real/moto AWS clients.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping

from cloud_pipeline.adapters import CloudResources
from cloud_pipeline.lambdas import (
    detection_handler,
    dispatcher_handler,
    inference_handler,
    privacy_handler,
    recovery_handler,
    status_handler,
)


UrgencyCallable = Callable[[Mapping[str, Any]], str]


def run_record_workflow(
    event: Mapping[str, Any],
    resources: CloudResources,
    *,
    urgency_fn: UrgencyCallable | None = None,
    now_utc: str | None = None,
    max_retries: int | None = None,
) -> dict[str, Any]:
    """Execute one record through the exact Phase 3 Step Functions workflow."""
    retry_limit = (
        resources.config.max_recovery_attempts
        if max_retries is None
        else max(1, int(max_retries))
    )

    try:
        # Step 1: Hard Fail-Closed Privacy Gate (runs before ML / dispatch / delivery)
        state = privacy_handler.handle(event, resources=resources)

        if not state.get("privacy_allowed", False):
            # Denied: send sanitized alert to DLQ via dispatcher, quarantine in S3, record metrics.
            state["auto_recover"] = False
            state["failure_class"] = "privacy_violation"
            state["recovery_action"] = "block_and_escalate"
            state = dispatcher_handler.handle(state, resources=resources)
            state = status_handler.handle(
                {**state, "operation": "quarantine", "send_to_dlq": False},
                resources=resources,
            )
            return status_handler.handle(
                {**state, "operation": "record_metrics"},
                resources=resources,
            )

        # Step 2: ML Urgency Inference & Deterministic Priority Scoring (zero leakage)
        state = inference_handler.handle(
            state,
            resources=resources,
            urgency_fn=urgency_fn,
            now_utc=now_utc,
        )

        # Step 3: 7-Class Failure Detection & Recovery Planning
        state = detection_handler.handle(state, resources=resources)

        # Step 4: SQS Priority Dispatcher (+ DLQ for non-auto-recoverable failures)
        state = dispatcher_handler.handle(state, resources=resources)

        # Step 5: Choice Routing after Detection & Dispatch
        failure_class = state.get("failure_class")
        auto_recover = bool(state.get("auto_recover", True))

        if not auto_recover:
            state = status_handler.handle(
                {**state, "operation": "quarantine", "send_to_dlq": False},
                resources=resources,
            )
        elif failure_class:
            # Auto-recoverable failure: retry with Step Functions-equivalent Catch -> Quarantine+DLQ.
            plan_attempts = int((state.get("recovery_plan") or {}).get("max_attempts", 1) or 1)
            attempts_allowed = max(1, min(plan_attempts, retry_limit))
            last_exc: Exception | None = None
            recovered = False
            for _ in range(attempts_allowed):
                try:
                    state = recovery_handler.handle(state, resources=resources)
                    recovered = True
                    break
                except recovery_handler.RecoveryError as exc:
                    last_exc = exc
                    if exc.error_type in {"privacy_policy_denied", "checksum_mismatch", "invalid_original_json"}:
                        # Non-transient integrity/privacy errors do not retry blindly.
                        break
            if not recovered:
                err_name = type(last_exc).__name__ if last_exc else "RecoveryError"
                err_msg = str(last_exc) if last_exc else "Recovery exhausted retries"
                state = status_handler.handle(
                    {
                        **state,
                        "operation": "quarantine",
                        "send_to_dlq": True,
                        "error": {"Error": err_name, "Cause": err_msg},
                    },
                    resources=resources,
                )
        else:
            # Clean record: mark DELIVERED.
            state = status_handler.handle(
                {**state, "operation": "deliver"},
                resources=resources,
            )

        # Step 6: Aggregate run performance metrics in DynamoDB + CloudWatch
        return status_handler.handle(
            {**state, "operation": "record_metrics"},
            resources=resources,
        )

    except Exception as exc:
        # Global Catch mirroring Step Functions Catch -> Quarantine + DLQ + Metrics
        fallback_state = status_handler.handle(
            {
                **dict(event),
                "operation": "quarantine",
                "send_to_dlq": True,
                "error": {"Error": type(exc).__name__, "Cause": str(exc)},
            },
            resources=resources,
        )
        return status_handler.handle(
            {**fallback_state, "operation": "record_metrics"},
            resources=resources,
        )


def run_batch_workflow(
    events: list[Mapping[str, Any]],
    resources: CloudResources,
    *,
    urgency_fn: UrgencyCallable | None = None,
    now_utc: str | None = None,
) -> dict[str, Any]:
    """Process a batch in deterministic priority order (P0 -> P1 -> P2)."""
    results = [
        run_record_workflow(ev, resources, urgency_fn=urgency_fn, now_utc=now_utc)
        for ev in events
    ]
    queue_depths = {
        "critical": resources.queue_client.get_queue_depth(resources.config.critical_queue_url),
        "urgent": resources.queue_client.get_queue_depth(resources.config.urgent_queue_url),
        "standard": resources.queue_client.get_queue_depth(resources.config.standard_queue_url),
        "dlq": resources.queue_client.get_queue_depth(resources.config.dlq_url),
    }
    return {
        "processed": len(results),
        "results": results,
        "queue_depths": queue_depths,
    }
