"""The order in which queued issues are taken: in a repository (F3.1, F3.7), and over all of them
when those with few open issues go first (F3.10)."""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from github_issue_worker.domain.issue import Issue

HIGH_PRIORITY_LABEL = "priority:high"
LOW_PRIORITY_LABEL = "priority:low"

FleetOrder = Literal["weight", "fewest-issues"]
"""``weight`` shares the workers by each repository's priority (F3.9), ``fewest-issues`` gives them
to the most urgent item of all repositories (F3.10)."""

REPAIR_FACTOR = 3
"""How much more urgent a pull request that needs repair is than an issue."""
NEWLY_WRITTEN = timedelta(days=1)
"""How long what a trusted person wrote goes before the backlog."""


def queue_rank(labels: frozenset[str]) -> int:
    """0 for ``priority:high``, 1 for no priority label, 2 for ``priority:low``; high wins a tie."""
    names = {label.casefold() for label in labels}
    if HIGH_PRIORITY_LABEL in names:
        return 0
    if LOW_PRIORITY_LABEL in names:
        return 2
    return 1


def queue_key(issue: Issue) -> tuple[int, datetime, int]:
    """Sort key: priority band first, then the oldest pending event, then the issue number."""
    return queue_rank(issue.labels), issue.updated_at, issue.number


@dataclass(frozen=True, slots=True)
class Waiting:
    """An issue or pull request that wants a worker, with what decides its turn (F3.10)."""

    repository: str
    issue: Issue
    since: datetime
    """When it was queued, or when its repository was last given a worker, whichever is later."""
    open_issues: int
    """The repository's open issues, without those a worker never touches."""
    repair: bool = False
    """A pull request with a conflict, red checks, requested changes or open review threads."""
    written: datetime | None = None
    """When a trusted person wrote what it waits with; None when nobody did."""

    @property
    def rank(self) -> int:
        return queue_rank(self.issue.labels)


@dataclass(frozen=True, slots=True)
class QueuePlace:
    """Where a waiting item stands and why (F3.11); position 1 is next."""

    repository: str
    number: int
    position: int
    reason: str


def urgency(item: Waiting, now: datetime) -> float:
    """The waiting time in seconds, divided by ``1 + log2(1 + open issues)``."""
    waited = max((now - item.since).total_seconds(), 0.0)
    factor = REPAIR_FACTOR if item.repair else 1
    return factor * waited / (1 + math.log2(1 + item.open_issues))


def _band(item: Waiting, now: datetime) -> int:
    """0 for ``priority:high``, 1 for what was newly written, 2 for the backlog."""
    if item.rank == 0:
        return 0
    if item.rank == 1 and item.written is not None and now - item.written <= NEWLY_WRITTEN:
        return 1
    return 2


def in_order(items: Iterable[Waiting], now: datetime) -> list[Waiting]:
    """The most urgent first. A repository's ``priority:low`` items are never more urgent than
    the rest of its backlog, but compete with the other repositories."""
    items = list(items)
    least: dict[str, float] = {}
    for item in items:
        if item.rank == 1 and _band(item, now) == 2:
            value = urgency(item, now)
            least[item.repository] = min(value, least.get(item.repository, value))

    def key(item: Waiting) -> tuple[int, float, int, int, bool, datetime, int, str]:
        value = urgency(item, now)
        if item.rank == 2:
            value = min(value, least.get(item.repository, value))
        return (
            _band(item, now),
            -value,
            item.open_issues,
            item.rank,
            not item.repair,
            item.issue.updated_at,
            item.issue.number,
            item.repository,
        )

    return sorted(items, key=key)


def _span(delta: timedelta) -> str:
    minutes = max(int(delta.total_seconds()) // 60, 0)
    if minutes < 60:
        return f"{minutes} min"
    return f"{minutes // 60} h" if minutes < 48 * 60 else f"{minutes // (24 * 60)} d"


def reason(item: Waiting, now: datetime) -> str:
    """Why the item stands where it does, in words."""
    band = _band(item, now)
    if band == 0:
        lead = f"{HIGH_PRIORITY_LABEL}; "
    elif band == 1:
        lead = "newly written; "
    else:
        lead = f"{LOW_PRIORITY_LABEL}; " if item.rank == 2 else ""
    issues = f"{item.open_issues} open issue{'' if item.open_issues == 1 else 's'}"
    repair = ", a pull request to repair counts three times" if item.repair else ""
    return f"{lead}waited {_span(now - item.since)}, {issues}{repair}"
