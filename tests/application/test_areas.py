"""Areas of a repository: preferred worker, limit and instructions (F3.12)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from github_issue_worker.adapters.state_store import JsonStateStore
from github_issue_worker.application.coordinator import Coordinator
from github_issue_worker.application.manager import RepositoryWatch
from github_issue_worker.configuration import parse
from github_issue_worker.domain.area import Area
from github_issue_worker.domain.bundle import Bundle
from github_issue_worker.domain.claim import ClaimState, Holder
from github_issue_worker.domain.issue import Issue
from github_issue_worker.domain.outcome import Outcome, SubIssue
from github_issue_worker.domain.queue import FleetOrder
from github_issue_worker.domain.work import RunKind
from github_issue_worker.ports.github import GitHubError
from github_issue_worker.wiring import RepositoryRun, Runtime
from tests.application.run_fakes import FakeHost, FakeWorkspace
from tests.application.test_bundle import BundleFixture
from tests.application.test_issue_run import Harness, done, ok, step
from tests.application.test_manager import ME, POLICY, T0, Fixture, issue, slot
from tests.fakes import InMemoryClaimStore

UI = frozenset({"area:ui"})
CORE = frozenset({"area:core"})
ORDERS: tuple[FleetOrder, ...] = ("weight", "fewest-issues")


def held(
    f: Fixture, number: int, labels: frozenset[str], state: ClaimState = ClaimState.WORKING
) -> None:
    """An issue another manager works; no poll of this one has reported it."""
    f.host.issues[number] = issue(number, labels)
    f.store.force_create(
        POLICY.new_claim(number, Holder("other", "w"), T0, f"issue/{number}").replace(state=state)
    )


# --- the preferred worker -----------------------------------------------------------------------


def test_given_a_preferred_worker_when_it_is_free_then_it_takes_the_issue_of_its_area() -> None:
    f = Fixture([slot("first", priority=1), slot("painter", priority=9)])
    f.watch.areas = (Area("area:ui", worker="painter"),)
    f.new_issues(issue(1, UI))
    f.manager.tick()
    assert [run.worker for run in f.runs] == ["painter"]


def test_given_an_issue_outside_the_area_then_the_priority_decides_as_before() -> None:
    f = Fixture([slot("first", priority=1), slot("painter", priority=9)])
    f.watch.areas = (Area("area:ui", worker="painter"),)
    f.new_issues(issue(1))
    f.manager.tick()
    assert [run.worker for run in f.runs] == ["first"]


def test_given_a_busy_preferred_worker_then_another_takes_the_issue_at_once() -> None:
    f = Fixture([slot("other", priority=5), slot("painter", priority=9, busy=True)])
    f.watch.areas = (Area("area:ui", worker="painter"),)
    f.new_issues(issue(1, UI))
    f.manager.tick()
    assert [run.worker for run in f.runs] == ["other"]


def test_given_no_place_left_on_the_preferred_workers_account_then_another_takes_the_issue() -> (
    None
):
    f = Fixture([slot("other", account="b", priority=5), slot("painter", account="a")])
    f.manager.reserve = lambda account: account == "b"
    f.watch.areas = (Area("area:ui", worker="painter"),)
    f.new_issues(issue(1, UI))
    f.manager.tick()
    assert [run.worker for run in f.runs] == ["other"]


def test_given_a_routing_label_then_it_wins_over_the_preferred_worker() -> None:
    f = Fixture([slot("painter"), slot("codex", "codex")])
    f.watch.areas = (Area("area:ui", worker="painter"),)
    f.new_issues(issue(1, UI | {"agent:codex"}))
    f.manager.tick()
    assert [run.worker for run in f.runs] == ["codex"]


# --- the limit ----------------------------------------------------------------------------------


@pytest.mark.parametrize("order", ORDERS)
def test_given_a_full_area_then_its_issue_queues_and_the_ones_behind_it_start(
    order: FleetOrder,
) -> None:
    f = Fixture([slot("a"), slot("b"), slot("c")])
    f.manager.order = order
    f.watch.areas = (Area("area:ui", max_active_issues=1),)
    jobs: list[object] = []
    f.manager.spawn = jobs.append
    f.new_issues(issue(1, UI), issue(2, UI, 1), issue(3, UI, 2), issue(4, CORE, 3))
    f.manager.tick()
    started = {number for number in (1, 2, 3, 4) if f.store.current(number) is not None}
    assert 4 in started and len(started) == 2
    waiting = {1, 2, 3} - started
    assert {f.host.worker_label[number] for number in waiting} == {"worker:queued"}


@pytest.mark.parametrize("order", ORDERS)
def test_given_a_place_in_the_area_when_it_gets_free_then_the_waiting_issue_starts(
    order: FleetOrder,
) -> None:
    f = Fixture([slot("free")])
    f.manager.order = order
    f.watch.areas = (Area("area:ui", max_active_issues=1),)
    held(f, 10, UI)
    f.new_issues(issue(1, UI))
    f.manager.tick()
    assert f.runs == []
    stored = f.store.read(10)
    assert stored is not None
    f.store.replace(stored.version, stored.claim.replace(state=ClaimState.DONE))
    f.manager.tick()
    assert [run.issue for run in f.runs] == [1]


@pytest.mark.parametrize(
    ("labels", "state", "blocks"),
    [
        (UI, ClaimState.WORKING, True),
        (UI, ClaimState.PAUSED, True),
        (UI, ClaimState.RELEASED, False),
        (CORE, ClaimState.WORKING, False),
    ],
)
def test_the_limit_counts_live_claims_of_the_area_by_any_manager(
    labels: frozenset[str], state: ClaimState, blocks: bool
) -> None:
    f = Fixture([slot("free")])
    f.watch.areas = (Area("area:ui", max_active_issues=1),)
    held(f, 10, labels, state)
    f.new_issues(issue(1, UI))
    f.manager.tick()
    assert (f.runs == []) == blocks


def test_given_a_claimed_issue_that_is_gone_then_it_takes_no_place_in_the_area() -> None:
    f = Fixture([slot("free")])
    f.watch.areas = (Area("area:ui", max_active_issues=1),)
    held(f, 10, UI)
    known = f.host.issue

    def deleted(number: int) -> Issue:
        if number == 10:
            raise GitHubError(410, "This issue was deleted")
        return known(number)

    f.host.issue = deleted  # type: ignore[method-assign]
    f.new_issues(issue(1, UI))
    f.manager.tick()
    assert [run.issue for run in f.runs] == [1]


def test_given_two_areas_then_the_issue_waits_while_either_is_full() -> None:
    f = Fixture([slot("free")])
    f.watch.areas = (Area("area:ui"), Area("area:core", max_active_issues=1))
    held(f, 10, CORE)
    f.new_issues(issue(1, UI | CORE), issue(2, UI, 1))
    f.manager.tick()
    assert [run.issue for run in f.runs] == [2]


def test_given_a_full_area_then_a_held_issue_of_it_goes_on() -> None:
    f = Fixture([slot("free")])
    f.watch.areas = (Area("area:ui", max_active_issues=1),)
    held(f, 10, UI)
    f.store.force_create(POLICY.new_claim(1, Holder(ME, "free"), T0, "issue/1"))
    f.new_issues(issue(1, UI))
    f.manager.tick()
    assert [run.kind for run in f.runs] == [RunKind.CONTINUATION]


@pytest.mark.parametrize("order", ORDERS)
def test_given_a_full_area_then_the_worker_goes_to_another_repository(order: FleetOrder) -> None:
    f = Fixture([slot("free")])
    f.manager.order = order
    f.watch.areas = (Area("area:ui", max_active_issues=1),)
    held(f, 10, UI)
    store = InMemoryClaimStore()
    other = RepositoryWatch(
        name="o/other",
        host=FakeHost(issues={1: issue(1)}),
        store=store,
        coordinator=Coordinator(store, f.clock, POLICY),
    )
    f.manager.repositories.append(other)
    f.manager._pending[other.name] = {1}
    f.new_issues(issue(1, UI))
    f.manager.tick()
    assert f.store.current(1) is None
    assert store.current(1) is not None


@pytest.mark.parametrize("order", ORDERS)
def test_given_a_long_queue_in_a_full_area_then_the_claims_are_read_once_a_pass(
    order: FleetOrder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each look at all claims costs a request per claim, and a full area is a normal state."""
    f = Fixture([slot("free")])
    f.manager.order = order
    f.watch.areas = (Area("area:ui", max_active_issues=1),)
    f.manager._adopted.add(f.watch.name)
    held(f, 10, UI)
    listed: list[int] = []
    issues = f.store.issues
    monkeypatch.setattr(f.store, "issues", lambda: listed.append(1) or issues())
    f.new_issues(*(issue(number, UI, number) for number in range(1, 9)))
    f.manager.tick()
    assert f.runs == [] and len(listed) == 1


# --- several issues in one run (F4.8) ------------------------------------------------------------


def gathered(f: Fixture) -> tuple[int, ...]:
    """What was claimed along with issue 1, while its run goes on."""
    f.watch.max_bundle = 3
    f.manager.spawn = lambda job: None
    f.manager.tick()
    claim = f.store.current(1)
    assert claim is not None
    return claim.companions


def test_given_a_full_area_then_its_issue_is_not_taken_along_by_a_run_outside_it() -> None:
    f = Fixture([slot("free")])
    f.watch.areas = (Area("area:ui", max_active_issues=1),)
    held(f, 10, UI)
    f.new_issues(issue(1), issue(2, UI, 1), issue(3, CORE, 2))
    assert gathered(f) == (3,)


def test_given_an_area_with_one_place_then_a_run_takes_several_of_its_issues_along() -> None:
    f = Fixture([slot("free")])
    f.watch.areas = (Area("area:ui", max_active_issues=1),)
    f.new_issues(issue(1), issue(2, UI, 1), issue(3, UI, 2))
    assert gathered(f) == (2, 3)


@pytest.mark.parametrize(("limit", "starts"), [(1, False), (2, True)])
def test_given_a_bundle_in_an_area_then_it_counts_as_one(limit: int, starts: bool) -> None:
    f = Fixture([slot("free")])
    f.watch.areas = (Area("area:ui", max_active_issues=limit),)
    for number, bundle in ((10, Bundle(10, (11, 12))), (11, Bundle(10)), (12, Bundle(10))):
        f.host.issues[number] = issue(number, CORE if number == 10 else UI)
        claim = POLICY.new_claim(number, Holder("other", "w"), T0, f"issue/{number}")
        f.store.force_create(claim.replace(state=ClaimState.WORKING, bundle=bundle))
    f.new_issues(issue(1, UI))
    f.manager.tick()
    assert (f.store.current(1) is not None) == starts


@pytest.mark.parametrize(("busy", "along"), [(False, ()), (True, (2,))])
def test_given_an_issue_with_a_preferred_worker_then_only_a_busy_one_lets_it_be_taken_along(
    busy: bool, along: tuple[int, ...]
) -> None:
    f = Fixture([slot("first", priority=1), slot("painter", priority=9, busy=busy)])
    f.watch.areas = (Area("area:ui", worker="painter"),)
    f.new_issues(issue(1), issue(2, UI, 1))
    assert gathered(f) == along


def test_given_a_run_on_issues_of_two_areas_then_the_brief_has_the_instructions_of_both(
    tmp_path: Path,
) -> None:
    f = BundleFixture(tmp_path)
    f.watch.areas = AREAS
    f.new_issues(issue(1, UI), issue(2, CORE, 1))
    f.manager.tick()
    phases = [phase for _, phase, _ in f.prompts]
    assert phases == ["understand", "implement"]
    for _, _, brief in f.prompts:
        assert "Render every page." in brief and "No I/O here." in brief


# --- the brief ----------------------------------------------------------------------------------


AREAS = (
    Area("area:ui", paths=("src/ui/**", "docs/screens/*"), instructions="Render every page."),
    Area("area:core", instructions="No I/O here."),
)


def test_given_an_area_when_its_issue_is_worked_then_the_brief_has_its_paths_and_instructions(
    tmp_path: Path,
) -> None:
    understood = ok(Outcome("done", "Clear.", restatement="Goal: retry."))
    h = Harness(
        tmp_path,
        lambda h: [step(h.workspace, understood, commit=None), step(h.workspace, ok(done()))],
    )
    h.issue = issue(42, UI | {"bug"})
    assert h.run(understand_first=True, areas=AREAS).kind == "merged"
    assert len(h.agent.runs) == 2
    for run in h.agent.runs:
        assert "`area:ui`" in run.prompt and "Render every page." in run.prompt
        assert "`src/ui/**`, `docs/screens/*`" in run.prompt
        assert "No I/O here." not in run.prompt


def test_given_an_issue_outside_every_area_then_the_brief_names_none(tmp_path: Path) -> None:
    h = Harness(tmp_path, lambda h: [step(h.workspace, ok(done()))])
    assert h.run(areas=AREAS).kind == "merged"
    assert "## Area" not in h.agent.runs[0].prompt


def test_given_triage_choosing_the_area_then_the_next_run_has_its_instructions(
    tmp_path: Path,
) -> None:
    understood = ok(Outcome("done", "Clear.", restatement="Goal: x.", labels=("area:core",)))
    h = Harness(
        tmp_path,
        lambda h: [step(h.workspace, understood, commit=None), step(h.workspace, ok(done()))],
    )
    h.issue = issue(42)
    h.host.repo_labels = {"area:core", "bug"}
    assert h.run(understand_first=True, areas=AREAS).kind == "merged"
    first, second = h.agent.runs
    assert "No I/O here." not in first.prompt and "No I/O here." in second.prompt


def test_given_a_split_issue_of_an_area_then_its_parts_belong_to_it(tmp_path: Path) -> None:
    parts = (SubIssue("One", "a", ()), SubIssue("Two", "b", ()))
    split = ok(Outcome("done", "Clear.", restatement="Goal: x.", sub_issues=parts))
    h = Harness(tmp_path, lambda h: [step(h.workspace, split, commit=None)])
    h.issue = issue(42, UI | {"bug"})
    assert h.run(understand_first=True, areas=AREAS).kind == "split"
    children = h.host.sub_issues(42)
    assert len(children) == 2
    assert all(child.labels == {"area:ui", "worker:queued"} for child in children)


# --- the wiring ---------------------------------------------------------------------------------


def test_given_areas_in_the_configuration_then_scheduling_and_runs_use_them_also_when_changed(
    tmp_path: Path,
) -> None:
    def config(limit: int) -> str:
        area = {"label": "area:ui", "paths": ["src/ui/**"], "maxActiveIssues": limit}
        return json.dumps({"repositories": [{"repository": "o/r", "areas": [area]}]})

    f = Fixture([slot("free")])
    first = parse(config(1))
    runtime = Runtime(
        config=first,
        home=tmp_path,
        api=SimpleNamespace(clock=f.clock),  # type: ignore[arg-type]
        state=JsonStateStore(tmp_path / "state.json"),
        manager_id=ME,
        workspace=FakeWorkspace(tmp_path),  # type: ignore[arg-type]
    )
    watch = runtime.watch(first.repositories[0])
    f.manager.repositories = [watch]
    for limit in (1, 2):
        runtime.apply(parse(config(limit)), f.manager)
        expected = (Area("area:ui", paths=("src/ui/**",), max_active_issues=limit),)
        assert watch.areas == expected
        assert isinstance(watch.settings, RepositoryRun) and watch.settings.areas == expected
