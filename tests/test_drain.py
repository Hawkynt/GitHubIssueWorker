"""`watch --drain` and the UI end the manager once its running work is finished (F10.11)."""

from __future__ import annotations

import os
import signal
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import github_issue_worker.cli as cli
from github_issue_worker.adapters.control import ControlError
from github_issue_worker.adapters.manager_lock import manager_lock, manager_pid
from github_issue_worker.application.issue_run import Verdict
from github_issue_worker.application.manager import Manager, RepositoryWatch, WorkerSlot
from github_issue_worker.application.poller import PollResult, PollState
from github_issue_worker.configuration import Configuration, save
from github_issue_worker.domain.claim import ClaimPolicy, ClaimState, Holder
from github_issue_worker.domain.issue import Actor, Issue
from github_issue_worker.ui.live import RuntimeBackend
from tests.application.run_fakes import FakeHost
from tests.fakes import FakeClock, InMemoryClaimStore

NOW = datetime(2026, 10, 31, tzinfo=UTC)


class Fleet:
    """A real manager with one worker, one claimed issue it runs and one new issue waiting."""

    def __init__(self, tmp_path: Path) -> None:
        from github_issue_worker.adapters.state_store import JsonStateStore
        from github_issue_worker.application.coordinator import Coordinator

        self.home = tmp_path
        self.path = tmp_path / "config.json"
        self.config = Configuration()
        save(self.config, self.path)
        clock = FakeClock(NOW)
        self.store = InMemoryClaimStore()
        coordinator = Coordinator(
            self.store, clock, ClaimPolicy(timedelta(days=7), timedelta(days=1))
        )
        coordinator.claim(1, Holder("here", "w"), "issue/1")
        issues = {
            number: Issue(number, "Work", "", "open", Actor("owner"), frozenset(), False, NOW, NOW)
            for number in (1, 2)
        }
        watch = RepositoryWatch(
            "o/r", FakeHost(repository="o/r", issues=issues), coordinator, self.store
        )
        self.started, self.finish = threading.Event(), threading.Event()
        self.ran: list[int] = []

        def run(watch: object, slot: object, handle: object, issue: Issue, *_: object) -> Verdict:
            self.ran.append(issue.number)
            self.started.set()
            assert self.finish.wait(10)
            return Verdict("stopped")

        self.manager = Manager(
            "here",
            frozenset(),
            [watch],
            [WorkerSlot("w", "local", "a")],
            lambda *_: (PollResult(issues=(issues[2],)), PollState(watched_since=NOW)),
            {},
            JsonStateStore(tmp_path / "state.json"),
            clock,
            ("owner",),
            run,
            lambda job: threading.Thread(target=job).start(),
        )
        self.runtime = SimpleNamespace(
            manager_id="here",
            config=self.config,
            state=SimpleNamespace(paused=lambda: False),
            api=SimpleNamespace(clock=clock, request=lambda *_: None),
            manager=lambda: self.manager,
        )

    def call(self, *arguments: str) -> int:
        return cli.main(
            ["--config", str(self.path), "--state-dir", str(self.home), "watch", *arguments],
            home=self.home,
            runtime_factory=lambda *_: self.runtime,  # type: ignore[arg-type,return-value]
        )

    def while_watching(self, act: Callable[[], None]) -> int:
        """`watch` in this thread, as signals need it, and ``act`` beside it once a run goes."""
        problems: list[BaseException] = []

        def beside() -> None:
            try:
                assert self.started.wait(10)
                act()
            except BaseException as problem:
                problems.append(problem)
                self.finish.set()
                self.manager.drain()

        thread = threading.Thread(target=beside)
        thread.start()
        code = self.call("--no-ui")
        thread.join(10)
        assert not problems, problems
        return code


@pytest.fixture
def fleet(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Fleet:
    monkeypatch.setattr(cli, "_DRAIN_WAIT_SECONDS", 0.01)
    return Fleet(tmp_path)


def until(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.01)


@pytest.mark.os_integration
def test_given_a_running_issue_when_watch_drains_then_it_finishes_and_both_exit_with_zero(
    fleet: Fleet, capsys: pytest.CaptureFixture[str]
) -> None:
    drained: list[int] = []

    def act() -> None:
        waiter = threading.Thread(target=lambda: drained.append(fleet.call("--drain")))
        waiter.start()
        until(fleet.manager.stopping)
        time.sleep(0.05)
        assert not drained  # waits for the run, as the manager does
        fleet.finish.set()
        waiters.append(waiter)

    waiters: list[threading.Thread] = []
    assert fleet.while_watching(act) == 0
    waiters[0].join(10)
    assert drained == [0]
    assert fleet.ran == [1]  # issue 2 was waiting for the worker and is not started
    claim = fleet.store.read(2)
    assert claim is None or claim.claim.state is not ClaimState.WORKING
    assert str(os.getpid()) in capsys.readouterr().out


@pytest.mark.os_integration
def test_given_a_running_issue_when_the_ui_drains_then_the_manager_finishes_and_exits_with_zero(
    fleet: Fleet,
) -> None:
    backend = RuntimeBackend(
        fleet.runtime,  # type: ignore[arg-type]
        fleet.manager,
        fleet.path,
        lambda *_: [],
    )

    def act() -> None:
        assert backend.draining() is False
        backend.drain()
        assert backend.draining() is True
        assert fleet.manager.workers[0].busy
        fleet.finish.set()

    assert fleet.while_watching(act) == 0
    assert fleet.ran == [1]


@pytest.mark.os_integration
def test_given_a_drain_when_interrupted_once_then_the_running_work_still_finishes(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from github_issue_worker.adapters import process

    monkeypatch.setattr(process, "terminate_all", lambda: pytest.fail("killed the running agent"))
    handlers: list[Callable[[int, None], None]] = []
    monkeypatch.setattr(
        cli.signal, "signal", lambda number, handler: handlers.append(handler) or signal.SIG_DFL
    )

    def act() -> None:
        fleet.manager.drain()
        handlers[0](signal.SIGINT, None)
        fleet.finish.set()

    assert fleet.while_watching(act) == 0
    assert "Ctrl+C again" in capsys.readouterr().err


def test_given_no_manager_when_watch_drains_then_it_is_done_and_starts_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "config.json"
    path.write_text("not json", encoding="utf-8")  # an update may have to get past this
    code = cli.main(
        ["--config", str(path), "watch", "--drain"],
        home=tmp_path,
        runtime_factory=lambda *_: pytest.fail("started a manager"),
    )
    assert code == 0
    assert "no manager is running" in capsys.readouterr().out


def test_given_a_restarted_manager_when_draining_then_the_command_does_not_wait_for_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owners = iter([11, 11, 12])
    asked: list[Path] = []
    monkeypatch.setattr(cli, "_DRAIN_WAIT_SECONDS", 0)
    monkeypatch.setattr(cli, "manager_pid", lambda *_: next(owners))
    monkeypatch.setattr(cli, "request_drain", lambda directory, path: asked.append(path))
    path = tmp_path / "config.json"
    assert cli.main(["--config", str(path), "watch", "--drain"], home=tmp_path) == 0
    assert asked == [path.resolve()]


def test_given_a_manager_that_does_not_answer_when_draining_then_the_command_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(directory: Path, path: Path) -> None:
        raise ControlError("manager control unavailable; retry")

    monkeypatch.setattr(cli, "manager_pid", lambda *_: 11)
    monkeypatch.setattr(cli, "request_drain", refuse)
    assert cli.main(["--config", str(tmp_path / "c.json"), "watch", "--drain"], home=tmp_path) == 2
    assert "retry" in capsys.readouterr().err


def test_given_a_manager_already_exiting_when_draining_then_its_silence_is_no_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owners = iter([11, None])

    def gone(directory: Path, path: Path) -> None:
        raise ControlError("manager control unavailable; retry")

    monkeypatch.setattr(cli, "manager_pid", lambda *_: next(owners))
    monkeypatch.setattr(cli, "request_drain", gone)
    assert cli.main(["--config", str(tmp_path / "c.json"), "watch", "--drain"], home=tmp_path) == 0


@pytest.mark.parametrize("other", ["--once", "--paused", "--no-ui"])
def test_given_an_option_of_a_starting_manager_when_draining_then_it_is_refused(
    tmp_path: Path, other: str
) -> None:
    with pytest.raises(SystemExit) as refused:
        cli.main(["--config", str(tmp_path / "c.json"), "watch", "--drain", other], home=tmp_path)
    assert refused.value.code == 2


def test_the_owner_of_a_configuration_is_told_without_becoming_it(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    assert manager_pid(path, tmp_path) is None
    with manager_lock(path, tmp_path):
        assert manager_pid(path, tmp_path) == os.getpid()
    assert manager_pid(path, tmp_path) is None
