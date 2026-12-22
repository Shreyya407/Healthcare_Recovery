"""Deterministic clinical priority score.

Inputs: predicted urgency tier, failure severity, deadline, dependency count
and wait time. Weights and curves are fixed constants, so the same inputs
always produce the same score and the same rank. Ties break by urgency tier,
then by message key, never by random order.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterable

WEIGHTS: dict[str, float] = {
    "urgency": 0.40,
    "severity": 0.25,
    "deadline": 0.20,
    "wait_time": 0.10,
    "dependencies": 0.05,
}

URGENCY_SCORE: dict[str, float] = {"P0": 1.0, "P1": 0.6, "P2": 0.2}
URGENCY_RANK: dict[str, int] = {"P0": 0, "P1": 1, "P2": 2}
SEVERITY_SCORE: dict[str, float] = {"critical": 1.0, "high": 0.75, "medium": 0.5, "low": 0.25}

# Deadline urgency reaches zero when the deadline is this many hours away.
DEADLINE_HORIZON_HOURS = 168.0
# Wait time saturates with this time constant (hours).
WAIT_TIME_CONSTANT_HOURS = 24.0
# Dependency pressure saturates at this many dependencies.
DEPENDENCY_SATURATION = 5.0


def _parse_utc(value: str | datetime | None) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value).strip().replace("Z", "+00:00")
    dt = datetime.fromisoformat(text)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


@dataclass(frozen=True)
class PriorityInput:
    urgency: str  # P0 | P1 | P2
    severity: str = "low"  # critical | high | medium | low
    deadline_utc: str | None = None
    wait_time_hours: float = 0.0
    dependency_count: int = 0


@dataclass(frozen=True)
class PriorityResult:
    score: float
    band: str  # critical | urgent | standard
    components: dict[str, float]


def deadline_component(deadline_utc: str | datetime | None, now_utc: str | datetime) -> float:
    deadline = _parse_utc(deadline_utc)
    if deadline is None:
        return 0.0
    now = _parse_utc(now_utc)
    hours_left = (deadline - now).total_seconds() / 3600.0
    if hours_left <= 0:
        return 1.0
    return max(0.0, 1.0 - hours_left / DEADLINE_HORIZON_HOURS)


def wait_component(wait_time_hours: float) -> float:
    wait = max(0.0, float(wait_time_hours or 0.0))
    return 1.0 - math.exp(-wait / WAIT_TIME_CONSTANT_HOURS)


def dependency_component(dependency_count: int) -> float:
    return min(1.0, max(0, int(dependency_count or 0)) / DEPENDENCY_SATURATION)


def score_priority(item: PriorityInput, now_utc: str | datetime) -> PriorityResult:
    """Score one message in [0, 1]. Higher score means handled sooner."""
    urgency = str(item.urgency).upper()
    if urgency not in URGENCY_SCORE:
        raise ValueError(f"Unknown urgency tier: {item.urgency!r}")
    severity = str(item.severity or "low").lower()
    if severity not in SEVERITY_SCORE:
        raise ValueError(f"Unknown severity: {item.severity!r}")

    comp = {
        "urgency": URGENCY_SCORE[urgency],
        "severity": SEVERITY_SCORE[severity],
        "deadline": deadline_component(item.deadline_utc, now_utc),
        "wait_time": wait_component(item.wait_time_hours),
        "dependencies": dependency_component(item.dependency_count),
    }
    score = round(sum(WEIGHTS[k] * comp[k] for k in WEIGHTS), 6)
    band = "critical" if score >= 0.75 else ("urgent" if score >= 0.50 else "standard")
    return PriorityResult(score=score, band=band, components=comp)


def rank_messages(items: Iterable[tuple[str, PriorityInput]], now_utc: str | datetime) -> list[tuple[str, PriorityResult]]:
    """Sort messages by score (desc), urgency tier (P0 first), then key."""
    scored = [(key, score_priority(it, now_utc), str(it.urgency).upper()) for key, it in items]
    scored.sort(key=lambda t: (-t[1].score, URGENCY_RANK[t[2]], t[0]))
    return [(key, res) for key, res, _ in scored]


def rank_key(item: PriorityInput, now_utc: str | datetime, key: Any = "") -> tuple:
    """Sort key usable with ``sorted(..., key=...)``."""
    res = score_priority(item, now_utc)
    return (-res.score, URGENCY_RANK[str(item.urgency).upper()], str(key))
