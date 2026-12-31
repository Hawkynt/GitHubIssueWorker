"""The backlog is taken up in portions and by label (F2.9)."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from github_issue_worker.adapters.state_store import JsonStateStore
from github_issue_worker.application.issue_run import Verdict
from github_issue_worker.application.poller import PollResult
from github_issue_worker.configuration import ConfigurationError, parse
from github_issue_worker.domain.backlog import BacklogFilter
from github_issue_worker.domain.issue import Comment, Issue
from github_issue_worker.wiring import Runtime
from tests.application.test_manager import OWNER, T0, Fixture, issue, slot
from tests.fakes import FakeClock
from tests.test_wiring import FakeWorkspace


def backlog(f: Fixture, *issues: Issue) -> None:
    """Issues opened days ago; the fixture's watch began one hour ago."""
    f.watch.process_backlog = True
    for item in issues:
        f.host.issues[item.number] = item


def old(number: int, *labels: str) -> Issue:
    return issue(number, frozenset(labels), minutes=-3000 + number)


def changed(f: Fixture, item: Issue) -> None:
    f.host.issues[item.number] = item
    f.polls.append(PollResult(issues=(item,)))


def worked(f: Fixture) -> list[int]:
    return [run.issue for run in f.runs]


def test_given_a_label_filter_then_only_matching_backlog_issues_are_touched() -> None:
    f = Fixture([slot("claude")])
    f.watch.backlog = BacklogFilter.of(["ready"], ["status:blocked"])
    backlog(f, old(1), old(2, "ready"), old(3, "ready", "status:blocked"))
    for _ in range(4):
        f.manager.tick()
    assert worked(f) == [2]
    assert set(f.host.worker_label) <= {2}


def test_given_a_limit_when_no_worker_is_free_then_only_so_many_are_queued() -> None:
    f = Fixture([slot("claude", busy=True)])
    f.watch.backlog = BacklogFilter(limit=2)
    backlog(f, *(old(n) for n in range(1, 1001)))
    asked: list[int] = []
    comments = f.host.comments
    f.host.comments = lambda number: (asked.append(number), comments(number))[1]  # type: ignore[method-assign]
    f.manager.tick()
    f.manager.tick()
    assert f.host.worker_label == {1: "worker:queued", 2: "worker:queued"}
    assert asked == [1, 2, 1, 2]


def test_given_a_limit_when_one_is_finished_then_the_next_follows() -> None:
    f = Fixture([slot("claude")])
    f.watch.backlog = BacklogFilter(limit=1)
    backlog(f, old(1), old(2), old(3, "priority:high"))
    for _ in range(3):
        f.manager.tick()
    assert worked(f) == [3, 1, 2]


def test_given_a_limit_when_one_waits_for_a_person_then_the_next_follows() -> None:
    f = Fixture([slot("claude")], verdicts=[Verdict("needs-input")])
    f.watch.backlog = BacklogFilter(limit=1)
    backlog(f, old(1), old(2))
    f.manager.tick()
    f.manager.tick()
    assert worked(f) == [1, 2]


def test_given_a_limit_when_one_is_paused_then_it_keeps_its_place() -> None:
    f = Fixture([slot("claude"), slot("claude-2")], verdicts=[Verdict("paused")])
    f.watch.backlog = BacklogFilter(limit=1)
    f.limits.until["a"] = f.clock.now()
    backlog(f, old(1), old(2))
    f.manager.tick()
    assert worked(f) == [1]
    f.limits.until["a"] = f.clock.now() + timedelta(hours=1)
    f.manager.tick()
    assert worked(f) == [1] and 2 not in f.host.worker_label


def test_given_a_limit_when_a_new_issue_is_opened_then_it_is_neither_limited_nor_filtered() -> None:
    f = Fixture([slot("claude", busy=True)])
    f.watch.backlog = BacklogFilter.of(["ready"], [], limit=1)
    backlog(f, old(1, "ready"), old(2, "ready"))
    f.new_issues(issue(9))
    f.manager.tick()
    assert set(f.host.worker_label) == {1, 9}


def test_given_an_issue_not_yet_its_turn_when_it_is_edited_then_it_still_waits() -> None:
    f = Fixture([slot("claude", busy=True)])
    f.watch.backlog = BacklogFilter(limit=1)
    backlog(f, old(1), old(2))
    f.manager.tick()
    changed(f, replace(old(2), title="edited"))
    f.manager.tick()
    assert set(f.host.worker_label) == {1}


def test_given_the_labels_of_a_backlog_issue_change_then_it_joins_or_leaves() -> None:
    f = Fixture([slot("claude", busy=True)])
    f.watch.backlog = BacklogFilter.of([], ["status:blocked"])
    backlog(f, old(1), old(2, "status:blocked"))
    f.manager.tick()
    assert f.host.worker_label == {1: "worker:queued"}
    changed(f, old(1, "status:blocked"))
    changed(f, old(2))
    f.manager.tick()
    f.manager.tick()
    assert f.host.worker_label.get(1) is None and f.host.worker_label[2] == "worker:queued"


def test_given_the_filter_changes_when_ticking_then_the_backlog_is_looked_at_again() -> None:
    f = Fixture([slot("claude")])
    f.watch.backlog = BacklogFilter.of(["ready"], [])
    backlog(f, old(1))
    f.manager.tick()
    assert not f.runs
    f.watch.backlog = BacklogFilter()
    f.manager.tick()
    assert worked(f) == [1]


def test_given_an_issue_left_out_when_the_owner_comments_then_it_is_worked() -> None:
    f = Fixture([slot("claude")])
    f.watch.backlog = BacklogFilter.of([], ["roadmap"])
    backlog(f, old(1, "roadmap"))
    f.manager.tick()
    assert not f.runs
    said = Comment(7, 1, OWNER, "Please do this one.", T0, T0)
    f.host.issue_comments.append(said)
    f.polls.append(PollResult(issues=(old(1, "roadmap"),), comments=(said,)))
    f.manager.tick()
    assert worked(f) == [1]


def test_given_a_restart_when_a_new_issue_was_waiting_then_the_filter_does_not_drop_it() -> None:
    f = Fixture([slot("claude")])
    f.watch.backlog = BacklogFilter.of(["ready"], [], limit=1)
    backlog(f, old(1, "ready"), issue(9))  # 9 is newer than the watch; no poll reports it again
    f.manager.tick()
    f.manager.tick()
    assert sorted(worked(f)) == [1, 9]


def test_given_pull_requests_on_when_the_backlog_is_listed_then_they_are_not_filtered() -> None:
    f = Fixture([slot("claude")])
    f.watch.pull_requests = True
    f.watch.backlog = BacklogFilter.of(["ready"], [], limit=1)
    backlog(f, replace(old(5), is_pull_request=True))
    asked: list[int] = []
    f.host.pull_request = lambda number: asked.append(number)  # type: ignore[method-assign,assign,return-value,func-returns-value]
    f.manager.tick()
    assert asked == [5]


def _runtime(tmp_path: Path, body: dict[str, object]) -> Runtime:
    return Runtime(
        config=parse(json.dumps(body)),
        home=tmp_path,
        api=SimpleNamespace(clock=FakeClock(datetime(2026, 10, 30, tzinfo=UTC))),  # type: ignore[arg-type]
        state=JsonStateStore(tmp_path / "state.json"),
        manager_id="m",
        workspace=FakeWorkspace(tmp_path),  # type: ignore[arg-type]
    )


def test_given_defaults_and_overrides_then_the_watch_gets_the_override_live(tmp_path: Path) -> None:
    defaults = {"backlogLimit": 5, "backlogExcludeLabels": ["roadmap"]}
    runtime = _runtime(tmp_path, {"defaults": defaults, "repositories": [{"repository": "o/r"}]})
    watch = runtime.watch(runtime.config.repositories[0])
    assert watch.backlog == BacklogFilter.of([], ["roadmap"], limit=5)

    f = Fixture([])
    f.manager.repositories = [watch]
    override = {"repository": "o/r", "backlogLimit": 2, "backlogExcludeLabels": []}
    runtime.apply(parse(json.dumps({"defaults": defaults, "repositories": [override]})), f.manager)
    assert watch.backlog == BacklogFilter(limit=2)


def test_given_a_limit_below_one_then_the_configuration_is_refused() -> None:
    with pytest.raises(ConfigurationError) as refused:
        parse('{"defaults": {"backlogLimit": 0}}')
    assert refused.value.problems[0].path == "defaults.backlogLimit"
