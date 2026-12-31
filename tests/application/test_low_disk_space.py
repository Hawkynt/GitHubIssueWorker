"""Low disk space: finished work is cleaned up, then nothing starts until there is room (F10.13)."""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from github_issue_worker.application.disk_space import shortage
from github_issue_worker.application.housekeeping import Housekeeping
from github_issue_worker.application.issue_run import Verdict
from github_issue_worker.domain.claim import ClaimState
from github_issue_worker.domain.work import RunKind
from github_issue_worker.ports.agents import RunReport
from tests.application.run_fakes import FakeWorkspace
from tests.application.test_issue_run import Harness, step
from tests.application.test_manager import T0, Fixture, Recorded, issue, slot


class Disk:
    """A disk with ``free`` GB, of which 5 are needed."""

    def __init__(self, free: float) -> None:
        self.free = free

    def shortage(self) -> str:
        return shortage(self.free, 5)


def on(disk: Disk, verdicts: list[Verdict] | None = None) -> tuple[Fixture, list[str]]:
    f = Fixture([slot("claude")], verdicts)
    f.manager.disk_shortage = disk.shortage
    swept: list[str] = []
    f.manager.sweep = lambda watch, mine, claimed: swept.append(watch.name)
    return f, swept


def test_the_shortage_names_the_free_and_the_needed_space() -> None:
    assert shortage(3.21, 5) == "3.2 GB free, 5 GB needed"
    assert shortage(5, 5) == ""
    assert shortage(0, 0) == ""  # switched off


def test_given_low_space_when_the_clean_up_frees_enough_then_work_starts(tmp_path: Path) -> None:
    f, _ = on(Disk(0))
    workspace = FakeWorkspace(tmp_path)
    workspace.local = {7: "issue/7-x", 8: "issue/8-x"}
    f.host.issues |= {7: replace(issue(7), state="closed"), 8: issue(8)}
    # Each worktree that is gone gives 10 GB back.
    f.manager.disk_shortage = lambda: shortage(10.0 * len(workspace.removed), 5)
    f.manager.sweep = lambda watch, mine, claimed: Housekeeping(f.host, workspace).sweep(
        mine, claimed
    )
    f.new_issues(issue(1))
    f.manager.tick()
    assert workspace.removed == [7]  # 8 is not finished: its worktree stays
    assert f.runs == [Recorded("claude", 1, RunKind.FIRST)]
    assert f.manager.low_disk == ""


def test_given_low_space_after_the_clean_up_then_issues_wait_until_there_is_room(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    disk = Disk(1)
    f, swept = on(disk)
    f.new_issues(issue(1))
    f.manager.tick()
    f.manager.tick()
    assert swept and not f.runs
    assert f.store.current(1) is None
    assert f.host.worker_label[1] == "worker:queued"  # it waits, it did not fail
    assert f.manager.low_disk == "1.0 GB free, 5 GB needed"
    assert caplog.text.count("nothing new starts") == 1

    disk.free = 20
    f.manager.tick()
    assert f.runs == [Recorded("claude", 1, RunKind.FIRST)]
    assert f.manager.low_disk == ""


def test_given_low_space_when_repositories_are_ordered_by_issues_then_nothing_starts_either() -> (
    None
):
    f, _ = on(Disk(1))
    f.manager.order = "fewest-issues"
    f.new_issues(issue(1))
    f.manager.tick()
    assert not f.runs


def test_given_low_space_when_an_issue_is_held_then_it_is_kept_and_continues_later() -> None:
    disk = Disk(20)
    f, _ = on(disk, [Verdict("blocked", until=T0)])
    f.new_issues(issue(1))
    f.manager.tick()
    disk.free = 1
    f.clock.advance(timedelta(minutes=1))
    f.manager.tick()
    assert len(f.runs) == 1
    held = f.store.current(1)
    assert held is not None and held.state is ClaimState.PAUSED

    disk.free = 20
    f.manager.tick()
    assert f.runs[-1] == Recorded("claude", 1, RunKind.CONTINUATION)


def test_the_clean_up_does_not_wait_for_the_hourly_sweep_but_repeats_only_every_ten_minutes() -> (
    None
):
    disk = Disk(20)
    f, swept = on(disk)
    f.manager.tick()
    assert len(swept) == 1  # the hourly one
    disk.free = 1
    f.manager.tick()
    assert len(swept) == 2
    f.manager.tick()
    assert len(swept) == 2
    f.clock.advance(timedelta(minutes=10))
    f.manager.tick()
    assert len(swept) == 3


def test_a_failed_clean_up_does_not_stop_the_pass() -> None:
    f, _ = on(Disk(1))

    def unreadable() -> list[int]:
        raise OSError("No space left on device")

    f.store.issues = unreadable  # type: ignore[method-assign]
    f.manager.tick()
    assert f.manager.low_disk


def test_a_paused_manager_cleans_nothing_up() -> None:
    f, swept = on(Disk(1))
    f.manager.paused = lambda: True
    f.manager.tick()
    assert not swept


def test_a_run_that_fails_while_space_is_short_is_paused_not_given_up(tmp_path: Path) -> None:
    broken = RunReport(session=None, outcome=None, error="No space left on device")
    h = Harness(
        tmp_path, lambda h: [step(h.workspace, broken, None), step(h.workspace, broken, None)]
    )
    verdict = h.run(disk_shortage=Disk(1).shortage)
    assert verdict.kind == "blocked"
    assert "1.0 GB free, 5 GB needed" in verdict.detail
    assert h.host.worker_label[42] == "worker:paused"
    assert not h.host.posted
    held = h.store.current(42)
    assert held is not None and held.state is ClaimState.PAUSED
    assert held.paused_until is not None
