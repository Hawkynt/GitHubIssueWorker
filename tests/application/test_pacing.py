"""Paced accounts in the running manager: cadence, persistence, who may start (F13.8, F13.10)."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from github_issue_worker.adapters.state_store import JsonStateStore
from github_issue_worker.application.issue_run import Verdict
from github_issue_worker.application.pacing import AccountPace, Pacer
from github_issue_worker.domain.quota import Pace, QuotaReading
from github_issue_worker.domain.work import RunKind
from tests.application.test_fewest_issues_first import current, fewest
from tests.application.test_manager import T0, Fixture, Recorded, issue, slot
from tests.application.test_repository_fairness import workers
from tests.fakes import FakeClock

RESET = T0 + timedelta(days=5)


class Account:
    """A paced account whose agent answers with ``used``, or not at all."""

    def __init__(self, path: Path, used: float | None = 0.0) -> None:
        self.path = path
        self.used = used
        self.asked: list[datetime] = []
        self.clock = FakeClock(T0)
        self.paces = {"a": Pace(1, 4)}
        self.pacer = self.started()

    def started(self) -> Pacer:
        return Pacer(lambda: self.paces, self.read, JsonStateStore(self.path), self.clock)

    def read(self, account: str, now: datetime) -> QuotaReading | None:
        self.asked.append(now)
        return None if self.used is None else QuotaReading(now, self.used, RESET)

    def run(self, half_hours: int) -> None:
        for _ in range(half_hours):
            self.pacer.refresh()
            self.clock.advance(timedelta(minutes=30))


def test_a_slowly_used_account_gets_one_worker_more_every_half_hour(tmp_path: Path) -> None:
    account = Account(tmp_path / "state.json")
    assert account.pacer.limit("a") == 1
    account.run(2)
    assert account.pacer.limit("a") == 1  # less than an hour of readings
    account.run(1)
    assert account.pacer.limit("a") == 2
    account.run(5)
    assert account.pacer.limit("a") == 4


def test_between_two_decisions_the_agent_is_not_asked(tmp_path: Path) -> None:
    account = Account(tmp_path / "state.json")
    account.pacer.refresh()
    account.clock.advance(timedelta(minutes=29))
    account.pacer.refresh()
    assert account.asked == [T0]


def test_an_agent_that_cannot_tell_is_asked_every_half_hour_and_stays_at_min(
    tmp_path: Path,
) -> None:
    account = Account(tmp_path / "state.json", used=None)
    account.run(6)
    assert len(account.asked) == 6
    assert account.pacer.view("a") == AccountPace(1, 4, None)


def test_the_number_and_the_readings_survive_a_restart(tmp_path: Path) -> None:
    account = Account(tmp_path / "state.json", used=0.2)
    account.run(3)
    account.pacer = account.started()
    assert account.pacer.view("a") == AccountPace(2, 4, 0.2)
    account.run(1)
    assert account.pacer.limit("a") == 3


def test_a_changed_configuration_counts_at_once(tmp_path: Path) -> None:
    account = Account(tmp_path / "state.json")
    account.run(6)
    account.paces["a"] = Pace(1, 2)
    assert account.pacer.limit("a") == 2
    account.paces.clear()
    assert account.pacer.limit("a") is None
    assert account.pacer.view("a") is None


def test_given_a_limit_of_two_then_two_workers_run_and_the_other_issue_queues() -> None:
    f = Fixture([slot("one"), slot("two"), slot("three"), slot("other", account="b")])
    jobs = []
    f.manager.spawn = jobs.append
    f.manager.worker_limit = {"a": 2}.get
    f.new_issues(*(issue(n) for n in range(1, 5)))
    f.manager.tick()
    assert sorted(s.name for s in f.manager.workers if s.busy) == ["one", "other", "two"]
    assert f.host.worker_label[4] == "worker:queued"

    jobs.pop(0)()  # one of the two is done, so the waiting issue starts
    f.manager.tick()
    assert len([s for s in f.manager.workers if s.busy]) == 3


def test_given_low_memory_then_new_issues_queue_until_there_is_enough() -> None:
    f = Fixture([slot("one")])
    low = True
    f.manager.memory_low = lambda: low
    f.new_issues(issue(1))
    f.manager.tick()
    assert f.runs == [] and f.host.worker_label[1] == "worker:queued"
    low = False
    f.manager.tick()
    assert f.runs == [Recorded("one", 1, RunKind.FIRST)]


def test_given_low_memory_then_a_held_issue_keeps_its_claim_and_continues_later() -> None:
    f = Fixture([slot("one")], verdicts=[Verdict("paused", until=T0 + timedelta(hours=1))])
    f.new_issues(issue(1))
    f.manager.tick()
    f.clock.advance(timedelta(hours=2))
    low = True
    f.manager.memory_low = lambda: low
    f.manager.tick()
    claim = f.store.current(1)
    assert len(f.runs) == 1 and claim is not None and claim.state.holds
    low = False
    f.manager.tick()
    assert f.runs[-1] == Recorded("one", 1, RunKind.CONTINUATION)


def test_given_fewest_issues_first_then_the_limit_of_the_account_still_counts() -> None:
    f, _, jobs = fewest([slot("one"), slot("two"), slot("three")], {"o/few": 1, "o/many": 9})
    f.manager.worker_limit = lambda account: 1
    f.manager.tick()
    assert current(f) == {("o/few", 1)}

    jobs.pop(0)()
    f.manager.tick()
    assert len(current(f)) == 1


def test_given_fewest_issues_first_and_low_memory_then_nothing_starts_until_there_is_enough() -> (
    None
):
    f, _, _ = fewest(workers(1), {"o/few": 1, "o/many": 9})
    low = True
    f.manager.memory_low = lambda: low
    f.manager.tick()
    assert current(f) == set()
    assert f.manager.places[0].repository == "o/few"
    low = False
    f.manager.tick()
    assert current(f) == {("o/few", 1)}
