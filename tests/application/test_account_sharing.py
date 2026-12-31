"""Managers on one account share its number of workers through their presence (F13.11)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from github_issue_worker.adapters.state_store import JsonStateStore
from github_issue_worker.application.account_sharing import AccountSharing
from github_issue_worker.application.pacing import Pacer
from github_issue_worker.domain.presence import AccountPresence
from github_issue_worker.domain.quota import Pace, QuotaReading
from github_issue_worker.domain.work import RunKind
from tests.application.test_manager import T0, Fixture, Recorded, issue, slot
from tests.application.test_merge_train import handed, reject
from tests.fakes import FakeClock, InMemoryPresence

RESET = T0 + timedelta(days=5)
MINUTE = timedelta(minutes=1)


class Machine:
    """One manager on the shared account ``a``, reduced to its number of running workers."""

    def __init__(
        self,
        name: str,
        path: Path,
        clock: FakeClock,
        repository: InMemoryPresence,
        maximum: int | None = 4,
        used: float | None = 0.0,
    ) -> None:
        self.repositories = {"r": repository}
        self.clock = clock
        self.used = used
        self.maximum = maximum
        self.running = 0
        self.asked = 0
        self.name = name
        self.store = JsonStateStore(path / f"{name}.json")
        self.start()

    def start(self) -> None:
        self.sharing = AccountSharing(self.name, self.own, self.clock)
        self.pacer = Pacer(self.paces, self.read, self.store, self.clock, self.sharing.others)

    def paces(self) -> dict[str, Pace]:
        return {} if self.maximum is None else {"a": Pace(1, self.maximum)}

    def own(self) -> dict[str, AccountPresence]:
        state = self.store.pace("a") if self.maximum else None
        return {
            "a": AccountPresence(
                self.running,
                self.maximum,
                state.workers if state else None,
                state.readings[-1] if state and state.readings else None,
            )
        }

    def read(self, account: str, now: datetime) -> QuotaReading | None:
        self.asked += 1
        return None if self.used is None else QuotaReading(now, self.used, RESET)

    def tick(self) -> None:
        self.sharing.refresh(self.repositories)  # type: ignore[arg-type]
        self.pacer.refresh()

    def try_start(self) -> bool:
        """As the manager does: the cheap question first, the reservation just before the start."""
        total = self.pacer.limit("a")
        assert total is not None
        if self.running >= self.sharing.room("a", total):
            return False
        if not self.sharing.reserve("a", lambda: self.pacer.limit("a") or 0):
            return False
        self.running += 1
        return True


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(T0)


@pytest.fixture
def repository() -> InMemoryPresence:
    return InMemoryPresence()


@pytest.fixture
def machine(
    tmp_path: Path, clock: FakeClock, repository: InMemoryPresence
) -> Callable[..., Machine]:
    def make(name: str, maximum: int | None = 4, used: float | None = 0.0) -> Machine:
        return Machine(name, tmp_path, clock, repository, maximum, used)

    return make


def passes(clock: FakeClock, minutes: int, *machines: Machine) -> None:
    for _ in range(minutes):
        for each in machines:
            each.tick()
        clock.advance(MINUTE)


def acquainted(clock: FakeClock, *machines: Machine) -> None:
    """Long enough for the number to reach its maximum and for each to know the others."""
    passes(clock, 6 * 60, *machines)


def test_given_two_managers_then_together_they_run_no_more_than_the_maximum(
    machine: Callable[..., Machine], clock: FakeClock
) -> None:
    a, b = machine("a"), machine("b")
    acquainted(clock, a, b)
    started = [each.try_start() for _ in range(4) for each in (a, b)]
    assert started == [True] * 4 + [False] * 4
    assert (a.running, b.running) == (2, 2)

    a.running -= 1  # its run is done; b hears of it on the next pass
    passes(clock, 2, a, b)
    assert b.try_start()
    assert not a.try_start()


def test_given_both_start_the_last_one_at_the_same_time_then_not_both_run(
    machine: Callable[..., Machine], clock: FakeClock, repository: InMemoryPresence
) -> None:
    a, b = machine("a"), machine("b")
    acquainted(clock, a, b)
    a.running, b.running = 2, 1
    passes(clock, 2, a, b)
    second: list[bool] = []
    repository.after_write = lambda: second.append(b.try_start())
    first = a.try_start()
    assert [first, *second].count(True) <= 1
    assert a.running + b.running <= 4
    for _ in range(3):
        passes(clock, 1, a, b)
        a.try_start()
        b.try_start()
    assert a.running + b.running == 4


def test_given_one_goes_offline_then_the_other_gets_its_workers_after_an_hour(
    machine: Callable[..., Machine], clock: FakeClock
) -> None:
    a, b = machine("a"), machine("b")
    acquainted(clock, a, b)
    a.running = 3
    passes(clock, 1, a, b)
    assert b.try_start() and not b.try_start()
    passes(clock, 45, b)
    assert not b.try_start()
    passes(clock, 20, b)
    assert [b.try_start() for _ in range(4)] == [True, True, True, False]


def test_given_one_comes_back_then_it_waits_until_the_other_knows_it(
    machine: Callable[..., Machine], clock: FakeClock
) -> None:
    a, b = machine("a"), machine("b")
    acquainted(clock, a, b)
    a.running = 1
    passes(clock, 90, a)
    b.start()
    b.tick()
    assert not b.try_start()  # a has not looked since, and would start its fourth on its own
    waited = 0
    while not b.try_start():
        passes(clock, 1, a, b)
        waited += 1
        assert waited < 20
    assert [b.try_start() for _ in range(3)] == [True, True, False]
    assert not a.try_start()


def test_given_a_restart_within_the_hour_then_it_goes_on_at_once(
    machine: Callable[..., Machine], clock: FakeClock
) -> None:
    a, b = machine("a"), machine("b")
    acquainted(clock, a, b)
    b.start()
    passes(clock, 1, b)
    assert b.try_start()


def test_given_different_maxima_then_the_lowest_holds_while_its_manager_is_online(
    machine: Callable[..., Machine], clock: FakeClock
) -> None:
    a, b = machine("a", maximum=4), machine("b", maximum=2)
    acquainted(clock, a, b)
    assert (a.pacer.limit("a"), b.pacer.limit("a")) == (2, 2)
    assert a.try_start() and b.try_start()
    assert not a.try_start() and not b.try_start()
    view = a.pacer.view("a")
    assert view is not None and view.maximum == 2

    acquainted(clock, a)  # b is gone
    assert a.pacer.limit("a") == 4


def test_given_a_newcomer_then_it_takes_the_number_over_and_only_one_decides(
    machine: Callable[..., Machine], clock: FakeClock
) -> None:
    a = machine("a")
    acquainted(clock, a)
    assert a.pacer.limit("a") == 4
    b = machine("b")
    passes(clock, 20, a, b)
    assert (a.pacer.limit("a"), b.pacer.limit("a")) == (4, 4)


def test_given_two_managers_then_the_number_grows_by_one_every_half_hour_not_by_two(
    machine: Callable[..., Machine], clock: FakeClock
) -> None:
    a, b = machine("a", maximum=9), machine("b", maximum=9)
    seen = []
    for _ in range(6):
        passes(clock, 30, a, b)
        seen.append((a.pacer.limit("a"), b.pacer.limit("a")))
    assert seen[-1][0] is not None and seen[-1][0] <= 6
    assert all(x is not None and y is not None and abs(x - y) <= 1 for x, y in seen)


def test_given_a_manager_that_cannot_read_the_quota_then_it_follows_the_other(
    machine: Callable[..., Machine], clock: FakeClock
) -> None:
    a, b = machine("a"), machine("b", used=None)
    acquainted(clock, b, a)
    assert (a.pacer.limit("a"), b.pacer.limit("a")) == (4, 4)


def test_given_a_manager_that_does_not_pace_the_account_then_its_workers_count_too(
    machine: Callable[..., Machine], clock: FakeClock
) -> None:
    a, b = machine("a"), machine("b", maximum=None)
    b.running = 3
    acquainted(clock, a, b)
    assert [a.try_start() for _ in range(2)] == [True, False]


def test_given_an_unreachable_repository_then_nothing_starts_until_the_other_counts_as_offline(
    machine: Callable[..., Machine],
    clock: FakeClock,
    repository: InMemoryPresence,
    caplog: pytest.LogCaptureFixture,
) -> None:
    a, b = machine("a"), machine("b")
    acquainted(clock, a, b)
    repository.unreachable = True
    assert not a.try_start()
    with caplog.at_level(logging.WARNING):
        passes(clock, 65, a)
    assert len(caplog.records) <= 1
    assert a.try_start()


def test_given_one_broken_repository_then_the_others_are_still_exchanged(
    machine: Callable[..., Machine], clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_clone() -> None:
        raise OSError("disk full")

    a, broken = machine("a"), InMemoryPresence()
    monkeypatch.setattr(broken, "read", no_clone)
    a.repositories = {"broken": broken, **a.repositories}
    a.tick()
    assert a.repositories["r"].writes == 1


def test_presence_is_renewed_every_quarter_of_an_hour_and_when_something_changed(
    machine: Callable[..., Machine], clock: FakeClock, repository: InMemoryPresence
) -> None:
    a = machine("a", maximum=None)
    a.tick()
    assert repository.writes == 1
    passes(clock, 15, a)
    assert repository.writes == 1
    passes(clock, 1, a)
    assert repository.writes == 2
    a.running = 1
    passes(clock, 1, a)
    assert repository.writes == 3


def test_presence_names_no_account_and_carries_the_latest_reading(
    machine: Callable[..., Machine], clock: FakeClock, repository: InMemoryPresence
) -> None:
    a = machine("a", used=0.3)
    passes(clock, 2, a)
    [(key, account)] = repository.refs["a"].accounts.items()
    assert key == "ca978112ca1bbdca"  # the start of SHA-256("a")
    assert account.reading == QuotaReading(T0, 0.3, RESET)
    assert (account.running, account.maximum, account.workers) == (0, 4, 1)


def test_given_no_reservation_then_the_issue_queues_and_nothing_is_claimed() -> None:
    f = Fixture([slot("one"), slot("other", account="b", priority=200)])
    f.manager.reserve = lambda account: False
    f.new_issues(issue(1))
    f.manager.tick()
    assert f.runs == [] and f.store.current(1) is None
    assert f.host.worker_label[1] == "worker:queued"
    f.manager.reserve = lambda account: account == "b"
    f.manager.tick()
    assert f.runs == [Recorded("other", 1, RunKind.FIRST)]


def test_given_no_reservation_then_an_issue_at_the_train_keeps_its_label(tmp_path: Path) -> None:
    f = handed(tmp_path)
    f.manager.reserve = lambda account: False
    reject(f)
    f.later()
    assert len(f.prompts) == 1 and f.host.worker_label[1] == "worker:train"
    f.manager.reserve = lambda account: True
    f.later()
    assert len(f.prompts) == 2


def test_given_a_drain_then_the_presence_is_still_renewed_and_a_failure_does_not_end_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    f = Fixture([slot("one")])
    f.manager.tick()
    seen: list[list[str]] = []
    f.manager.refresh_accounts = lambda watches: seen.append([w.name for w in watches])
    f.manager.stopping = lambda: True
    f.manager.tick()
    assert seen == []
    f.manager.show_presence()
    assert seen == [[f.watch.name]]

    def broken(watches: object) -> None:
        raise OSError("disk full")

    f.manager.refresh_accounts = broken
    f.manager.show_presence()
    assert "presence not renewed" in caplog.text


def test_accounts_are_exchanged_only_through_repositories_with_confirmed_access() -> None:
    f = Fixture([slot("one")])
    seen: list[list[str]] = []
    f.manager.refresh_accounts = lambda watches: seen.append([w.name for w in watches])
    f.manager.tick()
    f.manager.tick()
    f.watch.suspension_reason = "lost push access"
    f.manager.tick()
    assert seen == [[], [f.watch.name], []]
