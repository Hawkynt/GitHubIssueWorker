"""Keeps each paced account's number of workers in step with its weekly quota (F13.8)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Protocol

from github_issue_worker.domain.presence import AccountPresence
from github_issue_worker.domain.quota import (
    DECIDE_EVERY,
    Pace,
    QuotaReading,
    paced_workers,
    recent,
)
from github_issue_worker.ports.clock import Clock

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PaceState:
    """What is kept of a paced account across restarts."""

    workers: int
    decided_at: datetime
    readings: tuple[QuotaReading, ...] = ()


@dataclass(frozen=True, slots=True)
class AccountPace:
    """A paced account as `status` and the UI show it (F13.13)."""

    workers: int
    maximum: int
    used: float | None = None
    """The used share of the week; ``None`` without a reading of this week."""

    @property
    def text(self) -> str:
        used = "weekly use unknown" if self.used is None else f"{self.used:.0%} of the week used"
        return f"{used}, {self.workers} of {self.maximum} workers"


class PaceStore(Protocol):
    def pace(self, account: str) -> PaceState | None: ...
    def set_pace(self, account: str, state: PaceState) -> None: ...


@dataclass
class Pacer:
    paces: Callable[[], Mapping[str, Pace]]
    """The paced accounts, read each time so a changed configuration counts at once."""
    read: Callable[[str, datetime], QuotaReading | None]
    store: PaceStore
    clock: Clock
    others: Callable[[str], Sequence[AccountPresence]] = lambda account: ()
    """The account on the other managers that are online (F13.11)."""

    def refresh(self) -> None:
        """Read and decide for every account whose last decision is half an hour old."""
        for account in self.paces():
            pace = self._pace(account)
            if pace is None:
                continue
            now = self.clock.now()
            state = self._follow(account, now)
            if state is not None and abs(now - state.decided_at) < DECIDE_EVERY:
                continue
            reading = self.read(account, now)
            readings = recent(state.readings if state else (), now)
            if reading is not None:
                readings = (*readings, reading)
            before = pace.clamp(state.workers if state else pace.minimum)
            workers = paced_workers(pace, before, readings, now)
            self.store.set_pace(account, PaceState(workers, now, readings))
            if workers != before or state is None:
                used = f"{reading.used:.0%} of the week used" if reading else "weekly use unknown"
                log.info("account %s: %d workers at once (%s)", account, workers, used)

    def _pace(self, account: str) -> Pace | None:
        """The account's pace, with the lowest maximum of the managers that share it."""
        pace = self.paces().get(account)
        if pace is None:
            return None
        shared = [other.maximum for other in self.others(account) if other.maximum is not None]
        maximum = min([pace.maximum, *shared])
        return replace(pace, minimum=min(pace.minimum, maximum), maximum=maximum)

    def _follow(self, account: str, now: datetime) -> PaceState | None:
        """The decision made on the latest reading, whichever manager made it.

        A number no reading stands behind is only that manager's minimum and moves nobody.
        """
        state = self.store.pace(account)
        followed = state
        for other in self.others(account):
            if other.workers is None or other.reading is None:
                continue
            readings = followed.readings if followed else ()
            if not readings or other.reading.at > readings[-1].at:
                earlier = recent(state.readings if state else (), now)
                followed = PaceState(other.workers, other.reading.at, (*earlier, other.reading))
        if followed is not None and followed is not state:
            self.store.set_pace(account, followed)
        return followed

    def limit(self, account: str) -> int | None:
        """How many workers of ``account`` may run at once, on all managers together; ``None``
        when it is not paced."""
        pace = self._pace(account)
        if pace is None:
            return None
        state = self.store.pace(account)
        return pace.clamp(state.workers if state else pace.minimum)

    def view(self, account: str) -> AccountPace | None:
        pace, workers = self._pace(account), self.limit(account)
        if pace is None or workers is None:
            return None
        state = self.store.pace(account)
        last = state.readings[-1] if state and state.readings else None
        current = last is not None and last.resets_at > self.clock.now()
        return AccountPace(workers, pace.maximum, last.used if last and current else None)
