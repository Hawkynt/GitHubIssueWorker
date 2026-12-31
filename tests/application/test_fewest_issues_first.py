"""F3.10, F3.11 — the workers go to the most urgent item over all watched repositories."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from github_issue_worker.adapters.state_store import JsonStateStore
from github_issue_worker.application.coordinator import ClaimHandle
from github_issue_worker.application.issue_run import Verdict
from github_issue_worker.application.manager import RepositoryWatch, WorkerSlot
from github_issue_worker.application.poller import PollResult, PollState
from github_issue_worker.configuration import ConfigurationError, parse
from github_issue_worker.domain.backlog import BacklogFilter
from github_issue_worker.domain.claim import Holder
from github_issue_worker.domain.issue import Comment
from github_issue_worker.domain.pull_request import ReviewActivity
from github_issue_worker.ports.github import GhUnavailable
from github_issue_worker.ports.repository import Check, PullRequest, ReviewState
from github_issue_worker.wiring import Runtime
from tests.application.run_fakes import FakeHost, FakeWorkspace
from tests.application.test_conflicts import add
from tests.application.test_manager import ME, OWNER, T0, Fixture, issue, slot
from tests.application.test_merge_train import RED, handed
from tests.application.test_repository_fairness import fleet, running, workers

HOUR = timedelta(hours=1)
OLD = -60 * 24 * 30
"""Minutes: a month before the test's clock."""


def fewest(
    slots: list[WorkerSlot], repositories: dict[str, int]
) -> tuple[Fixture, dict[str, RepositoryWatch], list[Callable[[], None]]]:
    """Repositories with that many old issues each, all of them queued."""
    f, watches, jobs = fleet(
        slots, [(name, range(1, count + 1), 1) for name, count in repositories.items()]
    )
    f.manager.order = "fewest-issues"
    for watch in watches:
        watch.process_backlog = True
        host = fake(watch)
        host.issues = {n: issue(n, minutes=OLD + n) for n in host.issues}
    return f, {watch.name: watch for watch in watches}, jobs


def fake(watch: RepositoryWatch) -> FakeHost:
    assert isinstance(watch.host, FakeHost)
    return watch.host


def current(f: Fixture) -> set[tuple[str, int]]:
    return {worker.current for worker in f.manager.workers if worker.current}


def merges(watch: RepositoryWatch, slot: WorkerSlot, handle: ClaimHandle, *_: object) -> Verdict:
    watch.coordinator.complete(handle)
    return Verdict("merged")


def waited(f: Fixture, name: str, since: timedelta) -> None:
    state = f.manager.poll_states.get(name, PollState())
    f.manager.poll_states[name] = replace(state, waiting_since=f.clock.now() - since)


@pytest.mark.parametrize("names", [("o/many", "o/few"), ("o/few", "o/many")])
def test_given_equal_waits_when_a_worker_is_free_then_the_fewest_open_issues_go_first(
    names: tuple[str, str],
) -> None:
    f, _, _ = fewest(workers(1), {name: 20 if name == "o/many" else 2 for name in names})
    f.manager.tick()
    assert running(f) == {"o/few": 1}


def test_given_1500_issues_when_the_repository_waited_long_enough_then_it_gets_its_turn() -> None:
    f, watches, jobs = fewest(workers(1), {"o/many": 10, "o/few": 40})
    fake(watches["o/many"]).open_count = 1500
    fake(watches["o/few"]).open_count = 1
    f.manager.run_issue = merges
    served = []
    for _ in range(14):
        f.manager.tick()
        (worker,) = f.manager.workers
        assert worker.current is not None
        served.append(worker.current[0])
        f.clock.advance(HOUR)
        jobs.pop()()
    assert served[0] == "o/few"
    assert 1 <= served.count("o/many") <= 3


def test_given_a_new_trusted_issue_when_others_waited_longer_then_it_goes_before_them() -> None:
    f, watches, _ = fewest(workers(1), {"o/many": 20, "o/few": 1})
    waited(f, "o/few", 90 * HOUR)
    fake(watches["o/many"]).issues[7] = issue(7, minutes=-5)
    f.manager.tick()
    assert current(f) == {("o/many", 7)}


def test_given_a_new_trusted_answer_when_others_waited_longer_then_it_goes_before_them() -> None:
    f, watches, _ = fewest(workers(1), {"o/many": 20, "o/few": 1})
    waited(f, "o/few", 90 * HOUR)
    at = T0 - timedelta(minutes=5)
    fake(watches["o/many"]).issue_comments = [Comment(1, 9, OWNER, "Do it.", at, at)]
    f.manager.tick()
    assert current(f) == {("o/many", 9)}


def test_given_priority_high_when_a_new_issue_waits_then_the_label_goes_first() -> None:
    f, watches, _ = fewest(workers(1), {"o/many": 20, "o/few": 1})
    fake(watches["o/few"]).issues[1] = issue(1, minutes=-5)
    fake(watches["o/many"]).issues[3] = issue(3, frozenset({"priority:high"}), minutes=OLD)
    f.manager.tick()
    assert current(f) == {("o/many", 3)}


def pull_request(watch: RepositoryWatch, number: int, conclusion: str) -> None:
    host = fake(watch)
    watch.pull_requests = True
    host.issues[number] = replace(issue(number, minutes=OLD), is_pull_request=True)
    host.pulls[number] = PullRequest(
        number, "s", "u", "clean", head_ref="topic", head_repository=watch.name
    )
    host.pull_bodies[number] = ("topic", "")
    host.head_of["topic"] = "s"
    host.check_results = [[Check("ci", "completed", conclusion)]]


@pytest.mark.parametrize(("conclusion", "first"), [("failure", 9), ("success", 1)])
def test_given_a_pull_request_when_it_needs_repair_then_it_goes_before_the_issues(
    conclusion: str, first: int
) -> None:
    f, watches, _ = fewest(workers(1), {"o/r": 3})
    pull_request(watches["o/r"], 9, conclusion)
    fake(watches["o/r"]).issues[1] = issue(1, minutes=OLD - 9)
    f.manager._pending["o/r"].add(9)
    waited(f, "o/r", HOUR)
    f.manager.tick()
    assert current(f) == {("o/r", first)}


def test_given_a_started_issue_when_the_next_worker_is_given_out_then_the_wait_restarts() -> None:
    f, _, _ = fewest(workers(2), {"o/a": 3, "o/b": 3})
    waited(f, "o/a", 5 * HOUR)
    waited(f, "o/b", 4 * HOUR)
    f.manager.tick()
    assert running(f) == {"o/a": 1, "o/b": 1}
    assert f.manager.poll_states["o/a"].waiting_since == T0


def test_given_only_one_repository_with_work_when_ticked_then_it_takes_every_worker() -> None:
    f, _, _ = fewest(workers(3), {"o/a": 5, "o/idle": 0})
    f.manager.tick()
    assert running(f) == {"o/a": 3}


def test_given_a_full_repository_when_it_is_first_in_order_then_the_worker_goes_on() -> None:
    f, watches, _ = fewest(workers(2), {"o/a": 3, "o/b": 30})
    watches["o/a"].max_active_issues_per_repository = 1
    waited(f, "o/a", 5000 * HOUR)
    f.manager.tick()
    f.manager.tick()
    assert running(f) == {"o/a": 1, "o/b": 1}


def test_given_an_issue_the_free_worker_cannot_run_when_first_then_the_next_is_taken() -> None:
    f, watches, _ = fewest([slot("claude")], {"o/a": 1, "o/b": 9})
    fake(watches["o/a"]).issues[1] = issue(1, frozenset({"agent:codex"}), minutes=OLD)
    f.manager.workers.append(slot("codex", "codex", busy=True))
    f.manager.tick()
    assert running(f) == {"o/b": 1}


def test_given_a_repository_whose_poll_fails_when_ticked_then_it_holds_nobody_back() -> None:
    f, _, _ = fewest(workers(1), {"o/a": 1, "o/b": 9})
    poll = f.manager.poll

    def failing(name: str, state: PollState) -> tuple[PollResult, PollState]:
        if name == "o/a":
            raise GhUnavailable("no network")
        return poll(name, state)

    f.manager.poll = failing
    f.manager.tick()
    assert running(f) == {"o/b": 1}


def test_given_an_issue_that_always_fails_when_first_then_its_repository_goes_on() -> None:
    f, watches, _ = fewest(workers(1), {"o/a": 2})
    host = fake(watches["o/a"])
    comments, looked = host.comments, []

    def failing(number: int) -> list[Comment]:
        looked.append(number)
        if looked.count(1) == 2 and number == 1:  # offered well, then broken when it starts
            raise ValueError("unreadable")
        return comments(number)

    host.comments = failing  # type: ignore[method-assign]
    f.manager.tick()
    assert current(f) == {("o/a", 2)}


def test_given_an_issue_another_manager_took_meanwhile_when_handed_out_then_the_next_goes() -> None:
    f, watches, _ = fewest(workers(1), {"o/a": 1, "o/b": 9})
    poll = f.manager.poll

    def polled(name: str, state: PollState) -> tuple[PollResult, PollState]:
        if name == "o/b":  # the last repository of the pass
            watches["o/a"].coordinator.claim(1, Holder("laptop", "claude"), "issue/1")
        return poll(name, state)

    f.manager.poll = polled
    f.manager.tick()
    assert running(f) == {"o/b": 1}


def test_given_a_count_github_refuses_when_ticked_then_the_work_goes_on_and_it_is_asked_again() -> (
    None
):
    f, watches, _ = fewest(workers(1), {"o/a": 2})
    fake(watches["o/a"]).count_errors = [GhUnavailable("no network")]
    f.manager.tick()
    assert running(f) == {"o/a": 1}
    f.manager.tick()
    assert fake(watches["o/a"]).counted == 1


def test_given_an_unchanged_repository_when_ticked_then_its_issues_are_counted_once() -> None:
    f, watches, _ = fewest(workers(1), {"o/a": 4})
    for _ in range(3):
        f.manager.tick()
    assert fake(watches["o/a"]).counted == 1
    f.polls.append(PollResult(issues=(issue(2, minutes=OLD),)))
    f.manager.tick()
    assert fake(watches["o/a"]).counted == 2


def test_given_skipped_issues_when_counted_then_they_leave_the_repository_as_urgent_as_before() -> (
    None
):
    f, watches, _ = fewest(workers(1), {"o/skips": 2, "o/plain": 6})
    skipped = {n: issue(n, frozenset({"worker:skip"}), minutes=OLD) for n in range(50, 90)}
    fake(watches["o/skips"]).issues.update(skipped)
    f.manager.tick()
    assert running(f) == {"o/skips": 1}


def test_given_a_restart_when_the_state_is_read_back_then_the_wait_goes_on(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    JsonStateStore(path).set_poll_state("o/r", PollState(waiting_since=T0))
    assert JsonStateStore(path).poll_state("o/r").waiting_since == T0


def test_given_waiting_issues_when_ticked_then_each_has_its_place_and_reason() -> None:
    f, watches, _ = fewest(workers(1), {"o/a": 2, "o/b": 1})
    fake(watches["o/b"]).issues[1] = issue(1, frozenset({"priority:high"}), minutes=OLD)
    f.manager.workers[0].busy = True
    waited(f, "o/a", HOUR)
    f.manager.tick()
    places = f.manager.places
    assert [(p.repository, p.number, p.position) for p in places] == [
        ("o/b", 1, 1),
        ("o/a", 1, 2),
        ("o/a", 2, 3),
    ]
    assert places[0].reason.startswith("priority:high")
    assert places[1].reason == "waited 1 h, 2 open issues"
    assert fake(watches["o/a"]).worker_label == {1: "worker:queued", 2: "worker:queued"}


def test_given_an_issue_that_started_when_ticked_then_it_has_no_place_and_no_queued_label() -> None:
    f, watches, _ = fewest(workers(1), {"o/a": 2})
    f.manager.tick()
    assert [(p.number, p.position) for p in f.manager.places] == [(2, 1)]
    assert 1 not in fake(watches["o/a"]).worker_label


def test_given_a_paused_manager_when_ticked_then_nothing_starts_and_nothing_has_a_place() -> None:
    f, _, _ = fewest(workers(1), {"o/a": 2})
    f.manager.paused = lambda: True
    f.manager.tick()
    assert not running(f) and f.manager.places == ()


def test_given_the_weights_when_repositories_wait_then_the_first_of_each_has_a_place() -> None:
    f, _, _ = fleet(workers(1), [("o/a", range(1, 4), 1), ("o/b", range(1, 4), 3)])
    f.manager.workers[0].busy = True
    f.manager.workers[0].current = ("o/a", 9)
    f.manager.tick()
    assert [(p.repository, p.number, p.position, p.reason) for p in f.manager.places] == [
        ("o/b", 1, 1, "0 issues running here, priority 3"),
        ("o/a", 1, 2, "1 issue running here, priority 1"),
    ]


@pytest.mark.parametrize(
    ("body", "expected"),
    [({}, "weight"), ({"fleet": {"order": "fewest-issues"}}, "fewest-issues")],
)
def test_given_an_order_when_configured_then_it_is_wired_and_updated_live(
    tmp_path: Path, body: dict[str, object], expected: str
) -> None:
    f = Fixture([slot("free")])
    runtime = Runtime(
        config=parse(json.dumps(body)),
        home=tmp_path,
        api=SimpleNamespace(clock=f.clock),
        state=JsonStateStore(tmp_path / "state.json"),
        manager_id=ME,
        workspace=FakeWorkspace(tmp_path),
    )
    manager = runtime.manager()
    assert manager.order == expected
    runtime.apply(parse('{"fleet": {"order": "fewest-issues"}}'), manager)
    assert manager.order == "fewest-issues"
    runtime.apply(parse("{}"), manager)
    assert manager.order == "weight"


def test_given_an_unknown_order_when_parsed_then_it_is_refused() -> None:
    with pytest.raises(ConfigurationError):
        parse('{"fleet": {"order": "random"}}')


def test_given_a_trusted_review_when_threads_are_open_then_the_pull_request_needs_repair() -> None:
    f, watches, _ = fewest(workers(1), {"o/r": 2})
    pull_request(watches["o/r"], 9, "success")
    fake(watches["o/r"]).reviews[9] = ReviewState(
        "CHANGES_REQUESTED", (), (ReviewActivity(1, "Hawkynt", "CHANGES_REQUESTED", "no"),)
    )
    f.manager._pending["o/r"].add(9)
    waited(f, "o/r", HOUR)
    f.manager.tick()
    assert current(f) == {("o/r", 9)}


# --- together with the backlog limit (F2.9) -------------------------------------------------------


def test_given_a_backlog_limit_when_workers_are_free_then_only_so_many_are_offered() -> None:
    f, watches, _ = fewest(workers(3), {"o/few": 3, "o/many": 9})
    f.manager._pending.clear()  # nothing is queued yet: all of them are backlog
    watches["o/few"].backlog = BacklogFilter(limit=1)
    watches["o/many"].backlog = BacklogFilter(limit=2)
    f.manager.tick()
    f.manager.tick()
    assert current(f) == {("o/few", 1), ("o/many", 1), ("o/many", 2)}
    assert set(fake(watches["o/few"]).worker_label) <= {1}
    assert set(fake(watches["o/many"]).worker_label) <= {1, 2}
    assert not f.manager.places


# --- together with the conflicts (F16.11, F16.12) and the merge train (F7.9) ---------------------


def test_given_a_stack_in_conflict_when_a_worker_is_free_then_its_bottom_goes_first() -> None:
    f = Fixture([slot("claude")])
    f.manager.order = "fewest-issues"
    f.watch.process_backlog = f.watch.pull_requests = True
    f.host.issues[1] = issue(1, minutes=OLD - 9)
    add(f, 9)
    add(f, 8, base="b9")  # stacked on the newer one
    waited(f, f.watch.name, HOUR)
    f.manager.spawn = lambda job: None  # the run keeps going
    f.manager.tick()
    assert current(f) == {(f.watch.name, 9)}
    assert f.host.worker_label[8] == "worker:queued"
    claim = f.store.current(9)
    assert claim is not None and claim.conflict_repair is not None


def test_given_an_own_pull_request_in_conflict_when_all_are_busy_then_it_counts_as_a_repair() -> (
    None
):
    f = Fixture([slot("claude", busy=True)])
    f.manager.order = "fewest-issues"
    f.watch.pull_requests = True
    f.host.issues[1] = issue(1, minutes=OLD)
    handle = f.coordinator.claim(1, Holder(ME, "claude"), "issue/1-x")
    assert handle is not None
    f.coordinator.release(handle, step="awaiting-review")
    add(f, 9, "issue/1-x")
    f.manager.tick()
    (place,) = f.manager.places
    assert place.number == 1 and "a pull request to repair" in place.reason


def test_given_a_red_train_when_the_worker_is_busy_then_the_issue_waits_with_the_trains_label(
    tmp_path: Path,
) -> None:
    f = handed(tmp_path)
    f.manager.order = "fewest-issues"
    f.host.checks_of[f.head()] = RED
    f.manager.workers[0].busy = True
    f.later()
    (place,) = f.manager.places
    assert place.number == 1 and "a pull request to repair" in place.reason
    assert f.host.worker_label[1] == "worker:train"

    f.manager.workers[0].busy = False
    f.later()
    assert len(f.prompts) == 2 and f.step(1) == "train"
