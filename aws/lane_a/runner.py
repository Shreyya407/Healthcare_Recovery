"""Local runner for the Lane A state machine logic.

Runs the same four handlers in the same order as
``infrastructure/lane_a/state_machine.asl.json``:

    Ingest -> Validate -> Choice(IsValid?)
      VALID   -> Process -> Store -> completed
      INVALID -> stop (quarantine state already written by Validate)
      error   -> stop (FAILED state already written by the failing handler)

Use the in-memory adapters (default) or pass your own.
"""

from __future__ import annotations

from typing import Any

from aws.lane_a.common import LaneAError
from aws.lane_a.memory_adapters import InMemoryDynamoDB, InMemoryS3
from aws.lane_a.ingest_lambda import handle_ingest
from aws.lane_a.process_lambda import handle_process
from aws.lane_a.store_lambda import handle_store
from aws.lane_a.validate_lambda import handle_validate


def run_pipeline(
    event: dict[str, Any],
    storage: Any = None,
    state: Any = None,
) -> dict[str, Any]:
    """Run Ingest -> Validate -> Process -> Store locally and return the event."""
    storage = storage if storage is not None else InMemoryS3()
    state = state if state is not None else InMemoryDynamoDB()
    current = dict(event)
    try:
        current = handle_ingest(current, storage=storage, state=state)
        current = handle_validate(current, storage=storage, state=state)
        if current.get("validation_status") != "VALID":
            current = dict(current)
            current["final_status"] = "INVALID"
            return current
        current = handle_process(current, storage=storage, state=state)
        current = handle_store(current, storage=storage, state=state)
        current = dict(current)
        current["final_status"] = "COMPLETED"
        return current
    except LaneAError as exc:
        current = dict(current)
        current.update(
            {
                "status": "FAILED",
                "final_status": "FAILED",
                "failure_category": exc.failure_category,
                "error": str(exc),
            }
        )
        return current
