"""Keeps each paced account's number of workers in step with its weekly quota (F13.8)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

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

    def refresh(self) -> None:
        """Read and decide for every account whose last decision is half an hour old."""
        for account, pace in self.paces().items():
            now = self.clock.now()
            state = self.store.pace(account)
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

    def limit(self, account: str) -> int | None:
        """How many workers of ``account`` may run at once; ``None`` when it is not paced."""
        pace = self.paces().get(account)
        if pace is None:
            return None
        state = self.store.pace(account)
        return pace.clamp(state.workers if state else pace.minimum)

    def view(self, account: str) -> AccountPace | None:
        pace, workers = self.paces().get(account), self.limit(account)
        if pace is None or workers is None:
            return None
        state = self.store.pace(account)
        last = state.readings[-1] if state and state.readings else None
        current = last is not None and last.resets_at > self.clock.now()
        return AccountPace(workers, pace.maximum, last.used if last and current else None)
