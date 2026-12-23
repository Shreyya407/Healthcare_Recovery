from priority.scoring import PriorityInput, rank_messages, score_priority

NOW = "2026-01-02T00:00:00Z"


def test_score_is_deterministic():
    item = PriorityInput(urgency="P0", severity="high", deadline_utc="2026-01-01T00:00:00Z", wait_time_hours=5)
    a, b = score_priority(item, NOW), score_priority(item, NOW)
    assert a == b
    assert 0.0 <= a.score <= 1.0


def test_urgency_orders_p0_over_p1_over_p2():
    p0 = score_priority(PriorityInput("P0"), NOW)
    p1 = score_priority(PriorityInput("P1"), NOW)
    p2 = score_priority(PriorityInput("P2"), NOW)
    assert p0.score > p1.score > p2.score


def test_deadline_wait_and_dependencies_raise_score():
    base = PriorityInput("P1", "medium")
    overdue = PriorityInput("P1", "medium", deadline_utc="2026-01-01T00:00:00Z")
    future = PriorityInput("P1", "medium", deadline_utc="2026-02-01T00:00:00Z")
    waiting = PriorityInput("P1", "medium", wait_time_hours=48)
    deps = PriorityInput("P1", "medium", dependency_count=5)
    assert score_priority(overdue, NOW).score > score_priority(future, NOW).score
    assert score_priority(waiting, NOW).score > score_priority(base, NOW).score
    assert score_priority(deps, NOW).score > score_priority(base, NOW).score


def test_rank_is_stable_and_p0_first():
    items = [
        ("m-p2", PriorityInput("P2")),
        ("m-p1", PriorityInput("P1")),
        ("m-p0-b", PriorityInput("P0")),
        ("m-p0-a", PriorityInput("P0")),
    ]
    ranked = rank_messages(items, NOW)
    assert [k for k, _ in ranked] == ["m-p0-a", "m-p0-b", "m-p1", "m-p2"]
    # Input order does not change the result.
    assert [k for k, _ in rank_messages(list(reversed(items)), NOW)] == [k for k, _ in ranked]
