"""The number of workers follows the weekly quota (F13.8), with recorded readings."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from github_issue_worker.domain.quota import Pace, QuotaReading, hourly_rate, paced_workers

RESET = datetime(2026, 11, 9, 4, 0, tzinfo=UTC)
PACE = Pace(minimum=1, maximum=4)


def readings(
    last: datetime, *used: float, reset: datetime = RESET, every: float = 0.5
) -> tuple[QuotaReading, ...]:
    """Percentages read ``every`` hours apart, the last one at ``last``."""
    count = len(used)
    return tuple(
        QuotaReading(last - timedelta(hours=every * (count - 1 - i)), value / 100, reset)
        for i, value in enumerate(used)
    )


def before(hours: float) -> datetime:
    return RESET - timedelta(hours=hours)


def test_given_a_quota_used_too_fast_then_one_worker_less() -> None:
    # 2 %/h with 60 % left ends in 30 h; the reset is 100 h away.
    now = before(100)
    assert paced_workers(PACE, 3, readings(now, 34, 36, 38, 40, every=1), now) == 2


def test_given_a_quota_used_too_slowly_then_one_worker_more() -> None:
    # 0.5 %/h with 80 % left lasts 160 h; the reset is 100 h away.
    now = before(100)
    assert paced_workers(PACE, 2, readings(now, 18, 19, 20, every=2), now) == 3


def test_given_a_quota_that_ends_in_time_then_the_number_stays() -> None:
    # 1 %/h with 85 % left ends 15 h before the reset.
    now = before(100)
    assert paced_workers(PACE, 2, readings(now, 13, 14, 15, every=1), now) == 2


@pytest.mark.parametrize(("used", "expected"), [((10, 20, 30), 1), ((30, 30, 30), 4)])
def test_given_the_number_at_its_bound_then_it_stays_there(
    used: tuple[float, ...], expected: int
) -> None:
    now = before(100)
    assert paced_workers(PACE, expected, readings(now, *used, every=1), now) == expected


def test_given_an_untouched_quota_then_one_worker_more() -> None:
    now = before(150)
    assert paced_workers(PACE, 1, readings(now, 0, 0, 0), now) == 2


def test_given_a_used_up_quota_before_the_last_day_then_one_worker_less() -> None:
    now = before(60)
    assert paced_workers(PACE, 3, readings(now, 100, 100, 100), now) == 2


def test_given_the_last_day_and_quota_left_over_then_all_workers() -> None:
    # 1 %/h with 50 % left lasts far beyond the reset.
    now = before(23)
    assert paced_workers(PACE, 1, readings(now, 48, 49, 50, every=1), now) == 4


def test_given_the_last_day_and_a_quota_that_ends_in_time_then_the_number_stays() -> None:
    # 2 %/h with 10 % left ends in 5 h, 18 h before the reset.
    now = before(23)
    assert paced_workers(PACE, 2, readings(now, 86, 88, 90, every=1), now) == 2


def test_given_the_last_day_and_only_one_reading_then_all_workers() -> None:
    now = before(10)
    assert paced_workers(PACE, 1, readings(now, 50), now) == 4


def test_given_a_reset_then_the_old_weeks_rate_decides_and_the_drop_is_no_usage() -> None:
    old = readings(RESET - timedelta(minutes=15), 80, 84, 88, 92, every=1)
    now = RESET + timedelta(minutes=15)
    new = readings(now, 0, reset=RESET + timedelta(days=7))
    assert hourly_rate((*old, *new), now) == pytest.approx(0.04)
    assert paced_workers(PACE, 4, (*old, *new), now) == 3  # 4 %/h empties a week in 25 h


def test_given_a_reset_without_a_new_reading_then_the_number_stays() -> None:
    old = readings(RESET - timedelta(minutes=15), 20, 20, 20)
    assert paced_workers(PACE, 3, old, RESET + timedelta(minutes=15)) == 3


def test_given_no_reading_then_the_number_stays_within_its_bounds() -> None:
    assert paced_workers(PACE, 2, (), before(100)) == 2
    assert paced_workers(PACE, 9, (), before(100)) == 4
    assert paced_workers(PACE, 0, (), before(100)) == 1


def test_given_only_an_old_reading_then_the_number_stays() -> None:
    now = before(100)
    assert paced_workers(PACE, 2, readings(now - timedelta(hours=2), 1, 1, 1), now) == 2


def test_given_less_than_an_hour_of_readings_then_the_number_stays() -> None:
    now = before(100)
    assert paced_workers(PACE, 2, readings(now, 10, 10), now) == 2


def test_the_rate_is_that_of_the_last_six_hours() -> None:
    now = before(100)
    # 30 % in the two hours before the window, 3 % within it.
    used = readings(now, 0, 30, 31, 32, 33, every=2)
    assert hourly_rate(used, now) == pytest.approx(0.03 / 6)
