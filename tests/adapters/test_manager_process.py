"""A manager held down, started, and judged by whether it comes up (F10.12)."""

from __future__ import annotations

import os
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from github_issue_worker.adapters import manager_process
from github_issue_worker.adapters.manager_lock import AlreadyRunning, manager_lock
from github_issue_worker.adapters.manager_process import DrainInterrupted, ManagerProcess
from github_issue_worker.adapters.service import ServiceError, ServiceStatus

MANAGER = """
import os, sys, time
from pathlib import Path
from github_issue_worker.adapters.manager_lock import manager_lock
directory, publishes, lives, code = Path(sys.argv[1]), sys.argv[2], float(sys.argv[3]), sys.argv[4]
with manager_lock(directory / "config.json", directory / "locks"):
    if publishes == "yes":
        (directory / "control.json").write_text(str(os.getpid()))
    time.sleep(lives)
sys.exit(int(code))
"""


@pytest.fixture(autouse=True)
def signals(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    before = {n: manager_process.signal.getsignal(n) for n in (2, 15)}
    yield
    for number, handler in before.items():
        manager_process.signal.signal(number, handler)


def process(
    tmp_path: Path,
    *child: str,
    drain: Callable[[], int] = lambda: 0,
    service: object = None,
    up_within: float = 20,
    up_for: float = 0.3,
) -> ManagerProcess:
    return ManagerProcess(
        tmp_path / "config.json",
        tmp_path,
        drain,
        [sys.executable, "-c", MANAGER, str(tmp_path), *child],
        service,  # type: ignore[arg-type]
        lambda text: None,
        locks=tmp_path / "locks",
        up_within=up_within,
        up_for=up_for,
        gone_within=10,
        poll=0.02,
    )


@pytest.mark.os_integration
def test_given_a_manager_that_publishes_its_channel_and_stays_then_it_is_up(tmp_path: Path) -> None:
    (tmp_path / "control.json").write_text("left by a crash")
    manager = process(tmp_path, "yes", "1.5", "3")
    assert manager.start()
    assert manager.running()
    assert manager.wait() == 3


@pytest.mark.os_integration
@pytest.mark.parametrize(
    "child", [("no", "0", "2"), ("yes", "0.1", "1")], ids=["refuses", "dies-after-coming-up"]
)
def test_given_a_manager_that_ends_then_it_did_not_come_up(
    tmp_path: Path, child: tuple[str, ...]
) -> None:
    manager = process(tmp_path, *child)
    assert not manager.start()
    manager.stop()


@pytest.mark.os_integration
def test_given_a_manager_that_hangs_at_its_start_then_it_is_given_up_and_stopped(
    tmp_path: Path,
) -> None:
    (tmp_path / "control.json").write_text("left by a crash")
    manager = process(tmp_path, "no", "60", "0", up_within=1.5)
    assert not manager.start()
    manager.stop()
    assert not manager.running()


@pytest.mark.os_integration
def test_given_the_user_ends_it_while_it_starts_then_that_is_no_failure(tmp_path: Path) -> None:
    manager = process(tmp_path, "yes", "60", "0", up_for=30)

    def end() -> None:
        while not manager.running():
            time.sleep(0.02)
        manager._interrupt(15, None)

    thread = threading.Thread(target=end)
    thread.start()
    assert manager.start()
    thread.join()
    assert manager.wait() != 0


def test_given_a_manager_started_in_between_then_it_is_drained_too_and_none_starts_meanwhile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pids = iter([11, 12])
    drained: list[int] = []
    monkeypatch.setattr(manager_process, "manager_pid", lambda *_: next(pids))
    real, refused = manager_lock, iter([True, False])

    def lock(path: Path, directory: Path | None) -> object:
        if next(refused):
            raise AlreadyRunning(path, 12)
        return real(path, directory)

    monkeypatch.setattr(manager_process, "manager_lock", lock)
    manager = process(tmp_path, drain=lambda: drained.append(1) or 0)  # type: ignore[func-returns-value]
    with (
        manager.held_down(),
        pytest.raises(AlreadyRunning) as owner,
        real(tmp_path / "config.json", tmp_path / "locks"),
    ):
        pass
    assert drained == [1, 1]
    assert owner.value.pid == os.getpid()


def test_given_the_wait_for_the_drain_is_interrupted_then_nothing_is_held(tmp_path: Path) -> None:
    config, locks = tmp_path / "config.json", tmp_path / "locks"
    manager = process(tmp_path, drain=lambda: 130)
    with manager_lock(config, locks), pytest.raises(DrainInterrupted), manager.held_down():
        pass


def test_given_a_service_then_it_is_started_and_stopped_as_one(tmp_path: Path) -> None:
    class Service:
        steps: list[str] = []  # noqa: RUF012

        def start(self) -> None:
            self.steps.append("start")
            raise ServiceError("no bus")

        def stop(self) -> None:
            self.steps.append("stop")

        def status(self) -> ServiceStatus:
            return ServiceStatus(True)

    manager = process(tmp_path, service=Service())
    assert not manager.start()
    manager.stop()
    assert manager.wait() == 0
    assert Service.steps == ["start", "stop"]
