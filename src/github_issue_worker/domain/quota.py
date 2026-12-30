"""How many of an account's workers run at once, so its weekly quota is used up in time (F13.8).

Pure: from the readings of the last hours and the current number to the next number. The rate is
what the account really used, by this manager or by anything else on it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import pairwise
from math import inf

DECIDE_EVERY = timedelta(minutes=30)
RATE_WINDOW = timedelta(hours=6)
_RATE_NEEDS = timedelta(hours=1)
"""Agents report whole percents; over less time than this the rounding outweighs the usage."""
_CURRENT = 2 * DECIDE_EVERY
"""A reading older than this says nothing about now."""
_SAME_RESET = timedelta(days=1)
"""Reset times are rounded by the agent; a new week moves them by far more."""


@dataclass(frozen=True, slots=True)
class QuotaReading:
    """What an agent said about its account's weekly quota."""

    at: datetime
    used: float
    """The used share, 0 to 1."""
    resets_at: datetime


@dataclass(frozen=True, slots=True)
class Pace:
    """How many workers an account may run, and when before the reset its quota shall end."""

    minimum: int
    maximum: int
    earliest: timedelta = timedelta(hours=24)
    latest: timedelta = timedelta(hours=6)

    def clamp(self, workers: int) -> int:
        return max(self.minimum, min(workers, self.maximum))


def recent(readings: Sequence[QuotaReading], now: datetime) -> tuple[QuotaReading, ...]:
    """The readings the rate is made of."""
    return tuple(r for r in readings if now - RATE_WINDOW <= r.at <= now)


def hourly_rate(readings: Sequence[QuotaReading], now: datetime) -> float | None:
    """The share used per hour over the last six hours, or ``None`` with too little to tell.

    The time between two readings on either side of a reset is left out: what was used in it is
    unknown, while the hours before it still tell how fast the account is used.
    """
    used, observed = 0.0, timedelta()
    for earlier, later in pairwise(recent(readings, now)):
        same_week = abs(later.resets_at - earlier.resets_at) < _SAME_RESET
        if same_week and later.used >= earlier.used:
            used += later.used - earlier.used
            observed += later.at - earlier.at
    return used / (observed / timedelta(hours=1)) if observed >= _RATE_NEEDS else None


def paced_workers(pace: Pace, workers: int, readings: Sequence[QuotaReading], now: datetime) -> int:
    """The number of workers for the next half hour, given the current one."""
    workers = pace.clamp(workers)
    known = recent(readings, now)
    if not known or now - known[-1].at > _CURRENT or known[-1].resets_at <= now:
        return workers
    latest = known[-1]
    rate = hourly_rate(readings, now)
    last_day = now >= latest.resets_at - pace.earliest
    if rate is None:
        return pace.maximum if last_day else workers

    left = max(0.0, 1 - latest.used)
    lasts = 0.0 if not left else left / rate if rate else inf
    to_reset = (latest.resets_at - now) / timedelta(hours=1)
    too_slow = lasts > to_reset - pace.latest / timedelta(hours=1)
    if last_day:
        return pace.maximum if too_slow else workers
    if too_slow:
        return pace.clamp(workers + 1)
    if lasts < to_reset - pace.earliest / timedelta(hours=1):
        return pace.clamp(workers - 1)
    return workers
