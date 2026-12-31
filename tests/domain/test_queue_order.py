"""F3.10 — with `fewest-issues` the most urgent item of all repositories goes first."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from github_issue_worker.domain.issue import Actor, Issue
from github_issue_worker.domain.queue import Waiting, in_order, reason, urgency

NOW = datetime(2026, 10, 30, 12, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)


def waiting(
    name: str,
    waited: timedelta,
    issues: int,
    *labels: str,
    number: int = 1,
    repair: bool = False,
    written: timedelta | None = None,
) -> Waiting:
    at = NOW - waited
    item = Issue(number, name, "", "open", Actor("o"), frozenset(labels), repair, at, at)
    return Waiting(
        f"o/{name}", item, at, issues, repair, NOW - written if written is not None else None
    )


def order(*items: Waiting) -> list[str]:
    return [item.issue.title for item in in_order(items, NOW)]


@pytest.mark.parametrize(
    ("items", "expected"),
    [
        pytest.param(
            [waiting("many", HOUR, 1500), waiting("few", HOUR, 1)], ["few", "many"], id="few first"
        ),
        pytest.param(
            [waiting("many", 5 * HOUR, 1500), waiting("few", HOUR, 1)],
            ["few", "many"],
            id="1500 issues after five times the wait",
        ),
        pytest.param(
            [waiting("many", 6 * HOUR, 1500), waiting("few", HOUR, 1)],
            ["many", "few"],
            id="1500 issues after six times the wait",
        ),
        pytest.param(
            [waiting("many", timedelta(), 9), waiting("few", timedelta(), 2)],
            ["few", "many"],
            id="nobody waited yet",
        ),
        pytest.param(
            [waiting("long", 2 * HOUR, 5), waiting("short", HOUR, 5)],
            ["long", "short"],
            id="equal counts",
        ),
        pytest.param(
            [waiting("backlog", 99 * DAY, 1), waiting("fresh", HOUR, 1500, written=HOUR)],
            ["fresh", "backlog"],
            id="newly written before the backlog",
        ),
        pytest.param(
            [waiting("backlog", 3 * DAY, 1), waiting("stale", 2 * DAY, 1, written=2 * DAY)],
            ["backlog", "stale"],
            id="written two days ago is backlog",
        ),
        pytest.param(
            [
                waiting("fresh", HOUR, 1, written=HOUR),
                waiting("high", timedelta(), 1500, "Priority:High"),
            ],
            ["high", "fresh"],
            id="priority:high before everything",
        ),
        pytest.param(
            [waiting("low", HOUR, 1, "priority:low", written=HOUR), waiting("backlog", HOUR, 1)],
            ["backlog", "low"],
            id="priority:low is never new",
        ),
    ],
)
def test_given_waiting_items_when_ordered_then_the_most_urgent_goes_first(
    items: list[Waiting], expected: list[str]
) -> None:
    assert order(*items) == expected
    assert order(*reversed(items)) == expected


@pytest.mark.parametrize(
    ("issues", "divisor"), [(0, 1.0), (1, 2.0), (3, 3.0), (7, 4.0), (1023, 11.0)]
)
def test_given_open_issues_when_the_urgency_is_taken_then_their_logarithm_divides_the_wait(
    issues: int, divisor: float
) -> None:
    assert urgency(waiting("a", HOUR, issues), NOW) == pytest.approx(3600 / divisor)


def test_given_a_pull_request_to_repair_when_compared_then_it_is_three_times_as_urgent() -> None:
    plain, repair = waiting("a", HOUR, 5), waiting("a", HOUR, 5, repair=True)
    assert urgency(repair, NOW) == pytest.approx(3 * urgency(plain, NOW))


@pytest.mark.parametrize(("hours", "first"), [(2, "repair"), (4, "issue")])
def test_given_a_pull_request_to_repair_when_an_issue_waited_longer_then_three_times_decides(
    hours: int, first: str
) -> None:
    repair = waiting("repair", HOUR, 5, repair=True)
    assert order(waiting("issue", hours * HOUR, 5), repair)[0] == first


def test_given_an_item_from_the_future_when_measured_then_it_has_not_waited() -> None:
    assert urgency(waiting("a", -HOUR, 5), NOW) == 0


def test_given_a_low_priority_item_when_its_repository_has_other_backlog_then_it_goes_later() -> (
    None
):
    low = waiting("a", 50 * HOUR, 5, "priority:low", number=1)
    normal = waiting("a", HOUR, 5, number=2)
    other = waiting("b", 2 * HOUR, 5, number=3)
    assert [w.issue.number for w in in_order([low, normal, other], NOW)] == [3, 2, 1]


def test_given_only_low_priority_items_when_ordered_then_their_repository_is_not_shut_out() -> None:
    assert order(waiting("low", 3 * HOUR, 5, "priority:low"), waiting("b", HOUR, 5))[0] == "low"


@pytest.mark.parametrize(
    ("item", "expected"),
    [
        (waiting("a", HOUR, 1, "priority:high"), "priority:high; waited 1 h, 1 open issue"),
        (
            waiting("a", 5 * timedelta(minutes=1), 7, written=timedelta(minutes=5)),
            "newly written; waited 5 min, 7 open issues",
        ),
        (waiting("a", 3 * DAY, 1500), "waited 3 d, 1500 open issues"),
        (
            waiting("a", 3 * HOUR, 4, repair=True),
            "waited 3 h, 4 open issues, a pull request to repair counts three times",
        ),
        (waiting("a", HOUR, 4, "priority:low"), "priority:low; waited 1 h, 4 open issues"),
    ],
)
def test_given_a_waiting_item_when_asked_why_then_its_reason_names_what_ranked_it(
    item: Waiting, expected: str
) -> None:
    assert reason(item, NOW) == expected
