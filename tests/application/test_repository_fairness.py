"""F3.9 — the workers are shared out across the watched repositories by priority, in turn."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

from github_issue_worker.adapters.state_store import JsonStateStore
from github_issue_worker.application.coordinator import Coordinator
from github_issue_worker.application.manager import RepositoryWatch, WorkerSlot
from github_issue_worker.configuration import ConfigurationError, parse
from github_issue_worker.wiring import Runtime
from tests.application.run_fakes import FakeHost, FakeWorkspace
from tests.application.test_manager import ME, POLICY, Fixture, issue, slot
from tests.fakes import InMemoryClaimStore


def watch(f: Fixture, name: str, numbers: range, priority: int = 1) -> RepositoryWatch:
    store = InMemoryClaimStore()
    added = RepositoryWatch(
        name=name,
        host=FakeHost(repository=name, issues={n: issue(n) for n in numbers}),
        store=store,
        coordinator=Coordinator(store, f.clock, POLICY),
        max_active_issues_per_repository=10,
        priority=priority,
    )
    f.manager._pending[name] = set(numbers)
    return added


def fleet(
    workers: list[WorkerSlot], repositories: list[tuple[str, range, int]]
) -> tuple[Fixture, list[RepositoryWatch], list[Callable[[], None]]]:
    f = Fixture(workers)
    watches = [watch(f, name, numbers, priority) for name, numbers, priority in repositories]
    f.manager.repositories = watches
    jobs: list[Callable[[], None]] = []
    f.manager.spawn = jobs.append  # runs keep going, so their workers stay busy
    return f, watches, jobs


def running(f: Fixture) -> dict[str, int]:
    counts: dict[str, int] = {}
    for worker in f.manager.workers:
        if worker.current:
            counts[worker.current[0]] = counts.get(worker.current[0], 0) + 1
    return counts


def workers(count: int) -> list[WorkerSlot]:
    return [slot(f"w{n}", account=f"a{n}") for n in range(count)]


def test_given_two_busy_repositories_when_the_manager_starts_then_each_gets_a_worker() -> None:
    f, _, _ = fleet(workers(2), [("o/first", range(1, 6), 1), ("o/second", range(1, 6), 1)])
    f.manager.tick()
    assert running(f) == {"o/first": 1, "o/second": 1}


@pytest.mark.parametrize(
    ("priorities", "free", "expected"),
    [
        ((2, 1), 3, {"o/first": 2, "o/second": 1}),
        ((1, 1), 4, {"o/first": 2, "o/second": 2}),
        ((1, 3), 4, {"o/first": 1, "o/second": 3}),
    ],
)
def test_given_priorities_when_workers_are_shared_then_each_gets_its_part(
    priorities: tuple[int, int], free: int, expected: dict[str, int]
) -> None:
    f, _, _ = fleet(
        workers(free),
        [("o/first", range(1, 9), priorities[0]), ("o/second", range(1, 9), priorities[1])],
    )
    for _ in range(4):
        f.manager.tick()
    assert running(f) == expected


def test_given_a_low_priority_repository_when_it_waits_then_it_still_gets_its_turn() -> None:
    f, _, _ = fleet(workers(2), [("o/first", range(1, 9), 5), ("o/second", range(1, 9), 1)])
    for _ in range(3):
        f.manager.tick()
    assert running(f).get("o/second", 0) >= 1


def test_given_only_one_repository_with_work_when_ticked_then_it_takes_every_worker() -> None:
    f, _, _ = fleet(workers(3), [("o/first", range(1, 9), 1), ("o/idle", range(0), 1)])
    for _ in range(2):
        f.manager.tick()
    assert running(f) == {"o/first": 3}


def test_given_a_worker_the_waiting_repository_cannot_use_when_free_then_others_take_it() -> None:
    # o/second's issues need codex; the only free worker is claude, so it is no contender.
    f, watches, _ = fleet(
        [slot("claude", account="a")], [("o/first", range(1, 3), 1), ("o/second", range(1, 3), 9)]
    )
    for number in (1, 2):
        watches[1].host.issues[number] = issue(number, labels=frozenset({"agent:codex"}))  # type: ignore[attr-defined]
    for _ in range(2):
        f.manager.tick()
    assert running(f) == {"o/first": 1}


@pytest.mark.parametrize(("first", "second", "goes"), [(5, 3, "o/second"), (2, 7, "o/first")])
def test_given_equal_shares_when_a_worker_frees_then_the_repository_served_longest_ago_goes(
    first: int, second: int, goes: str
) -> None:
    f, watches, _ = fleet(workers(1), [("o/first", range(1, 3), 1), ("o/second", range(1, 3), 1)])
    f.manager._passed |= {"o/first", "o/second"}
    f.manager._waiting.update({"o/first": {"w0"}, "o/second": {"w0"}})
    f.manager._served.update({"o/first": first, "o/second": second})
    turns = [w.name for w in watches if f.manager._turn(w, f.manager.workers)]
    assert turns == [goes]


@pytest.mark.parametrize(
    ("default", "override", "expected"), [(None, None, 1), (2, None, 2), (2, 5, 5)]
)
def test_given_a_priority_when_configured_then_it_is_wired_and_updated_live(
    tmp_path: Path, default: int | None, override: int | None, expected: int
) -> None:
    repository: dict[str, object] = {"repository": "o/r"}
    if override is not None:
        repository["priority"] = override
    body: dict[str, object] = {"repositories": [repository]}
    if default is not None:
        body["defaults"] = {"priority": default}
    config = parse(json.dumps(body))
    f = Fixture([slot("free")])
    runtime = Runtime(
        config=config,
        home=tmp_path,
        api=SimpleNamespace(clock=f.clock),
        state=JsonStateStore(tmp_path / "state.json"),
        manager_id=ME,
        workspace=FakeWorkspace(tmp_path),
    )
    watch = runtime.watch(config.repositories[0])
    assert watch.priority == expected
    f.manager.repositories = [watch]
    repository["priority"] = 7
    runtime.apply(parse(json.dumps(body)), f.manager)
    assert watch.priority == 7


@pytest.mark.parametrize("value", [0, -1])
def test_given_a_priority_below_one_when_parsed_then_it_is_refused(value: int) -> None:
    with pytest.raises(ConfigurationError):
        parse(json.dumps({"repositories": [{"repository": "o/r", "priority": value}]}))
