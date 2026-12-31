"""An owner's repositories on a running manager, and what watching them costs (F1.7, F2.10)."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from github_issue_worker import wiring
from github_issue_worker.adapters.state_store import JsonStateStore
from github_issue_worker.application.github_host import WORKER_LABELS
from github_issue_worker.application.manager import Manager, WorkerSlot
from github_issue_worker.configuration import load, parse, save
from github_issue_worker.ports.github import GhUnavailable, GitHubError, Response
from github_issue_worker.wiring import Runtime
from tests.application.run_fakes import FakeWorkspace
from tests.fakes import FakeClock, InMemoryClaimStore

NOW = datetime(2026, 12, 30, tzinfo=UTC)


class Account:
    """GitHub as far as watching needs it: a listing, conditional issue polls, access checks.

    ``counted`` holds what the rate limit counts, ``free`` the conditional requests answered 304.
    """

    def __init__(self, *names: str) -> None:
        self.clock = FakeClock(NOW)
        self.repositories = {name: {"archived": False, "push": True} for name in names}
        self.issues: dict[str, list[dict[str, Any]]] = {}
        self.offline = False
        self.counted: Counter[str] = Counter()
        self.free: Counter[str] = Counter()
        self.writes: list[tuple[str, str]] = []

    def update(self, repository: str, number: int) -> None:
        stamp = f"{self.clock.now():%Y-%m-%dT%H:%M:%SZ}"
        self.issues[repository] = [
            {"number": number, "title": "t", "created_at": stamp, "updated_at": stamp}
        ]

    def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        body: Any = None,
    ) -> Response:
        if self.offline:
            raise GhUnavailable("dial tcp: no such host")
        if method != "GET":
            self.writes.append((method, path))
        kind = "/".join(path.split("/")[3:]) or path.split("/")[0]
        found: Any = []
        if path == "user/repos":
            found = [
                {
                    "full_name": name,
                    "archived": state["archived"],
                    "permissions": {"push": state["push"]},
                }
                for name, state in self.repositories.items()
            ]
        elif kind == "repos":
            found = {"default_branch": "main", "permissions": {"push": True}}
        elif kind == "labels":
            found = [{"name": name} for name in WORKER_LABELS]
        elif kind == "issues":
            since = (params or {}).get("since", "")
            repository = path.removeprefix("repos/").removesuffix("/issues")
            found = [
                item for item in self.issues.get(repository, []) if item["updated_at"] >= since
            ]
        elif kind != "issues/comments" and not kind.startswith("git/matching-refs"):
            raise GitHubError(404, path)
        etag = f'"{json.dumps(found)}"'
        if (headers or {}).get("If-None-Match") == etag:
            self.free[kind] += 1
            return Response(304, {"etag": etag})
        self.counted[kind] += 1
        return Response(200, {"etag": etag}, found)


def start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, account: Account, *entries: dict[str, object]
) -> tuple[Runtime, Manager]:
    monkeypatch.setattr(wiring, "GitClaimStore", lambda *_, **__: InMemoryClaimStore())
    runtime = Runtime(
        parse(json.dumps({"repositories": list(entries)})),
        tmp_path,
        account,  # type: ignore[arg-type]
        JsonStateStore(tmp_path / "state.json"),
        "here",
        FakeWorkspace(tmp_path),  # type: ignore[arg-type]
        state_path=tmp_path / "state.json",
    )
    manager = runtime.manager()
    manager.start()
    return runtime, manager


def watched(manager: Manager) -> list[str]:
    return [watch.name for watch in manager.repositories]


def later(account: Account, manager: Manager, minutes: int = 10) -> None:
    account.clock.advance(timedelta(minutes=minutes))
    manager.tick()


def test_given_an_owner_with_50_repositories_when_polled_for_an_hour_then_the_budget_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = Account(*(f"o/r{number}" for number in range(50)))
    _, manager = start(tmp_path, monkeypatch, account, {"owner": "o"})
    manager.tick()
    later(account, manager, 1)
    assert sum(account.counted.values()) <= 4 * 50 + 1  # the README's "Start"

    account.counted.clear()
    account.free.clear()
    for _ in range(60):
        later(account, manager, 1)
    # The README's table: access check and housekeeping per repository, the listing every 10 min.
    assert account.counted == {"repos": 50, "git/matching-refs/heads/issue/": 50, "user": 6}
    assert account.free == {"issues": 50 * 60}
    assert not account.writes


def test_given_a_changed_issue_when_polled_then_comments_are_read_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = Account("o/a", "o/b")
    _, manager = start(tmp_path, monkeypatch, account, {"owner": "o"})
    manager.tick()
    later(account, manager, 1)
    account.counted.clear()
    monkeypatch.setattr(Manager, "_consider", lambda *_, **__: None)
    account.clock.advance(timedelta(minutes=1))
    account.update("o/a", 7)
    for _ in range(5):
        later(account, manager, 1)
    assert account.counted["issues/comments"] == 1


def test_given_new_and_archived_repositories_when_listed_again_then_the_watch_list_follows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = Account("o/a", "o/b", "o/read-only", "x/y")
    account.repositories["o/read-only"]["push"] = False
    _, manager = start(tmp_path, monkeypatch, account, {"owner": "o"})
    assert watched(manager) == ["o/a", "o/b"]
    account.repositories["o/new"] = {"archived": False, "push": True}
    account.repositories["o/a"]["archived"] = True
    later(account, manager, 9)
    assert watched(manager) == ["o/a", "o/b"]
    later(account, manager, 1)
    assert watched(manager) == ["o/b", "o/new"]
    assert not account.writes


def test_given_a_running_issue_when_its_repository_is_archived_then_it_stays_until_the_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = Account("o/a", "o/b")
    runtime, manager = start(tmp_path, monkeypatch, account, {"owner": "o"})
    slot = WorkerSlot("w", "claude", "a", busy=True, current=("o/a", 1))
    runtime.slots.append(slot)
    account.repositories["o/a"]["archived"] = True
    later(account, manager)
    assert watched(manager) == ["o/a", "o/b"]
    slot.busy, slot.current = False, None
    later(account, manager)
    assert watched(manager) == ["o/b"]


def test_given_a_repository_that_comes_back_when_listed_then_its_claims_are_adopted_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = Account("o/a")
    _, manager = start(tmp_path, monkeypatch, account, {"owner": "o"})
    manager.tick()
    adopted: list[str] = []
    adopt = Manager._adopt
    monkeypatch.setattr(
        Manager, "_adopt", lambda self, watch: (adopted.append(watch.name), adopt(self, watch))
    )
    account.repositories["o/a"]["archived"] = True
    later(account, manager)
    account.repositories["o/a"]["archived"] = False
    later(account, manager)
    assert watched(manager) == ["o/a"] and adopted == ["o/a"]


def test_given_an_unreachable_github_when_listed_then_the_last_list_stays_and_is_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = Account("o/a")
    account.offline = True
    _, manager = start(tmp_path, monkeypatch, account, {"owner": "o"}, {"repository": "x/y"})
    assert watched(manager) == ["x/y"]
    account.offline = False
    later(account, manager, 1)
    assert watched(manager) == ["x/y", "o/a"]
    account.offline = True
    later(account, manager, 10)
    assert watched(manager) == ["x/y", "o/a"]


def test_given_a_changed_owner_entry_when_applied_then_it_takes_effect_live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = Account("o/a", "o/b")
    runtime, manager = start(tmp_path, monkeypatch, account, {"repository": "x/y"})
    assert "user" not in account.counted
    added: dict[str, object] = {"owner": "o", "priority": 3}
    runtime.apply(parse(json.dumps({"repositories": [added]})), manager)
    assert [(w.name, w.priority) for w in manager.repositories] == [("o/a", 3), ("o/b", 3)]
    added["except"] = ["a"]
    runtime.apply(parse(json.dumps({"repositories": [added]})), manager)
    assert watched(manager) == ["o/b"] and list(runtime.watches) == ["o/b"]


@pytest.mark.parametrize("running", [True, False])
def test_given_a_covered_repository_when_removed_then_it_is_excepted_and_stays_away(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, running: bool
) -> None:
    account = Account("o/a", "o/b")
    runtime, manager = start(tmp_path, monkeypatch, account, {"owner": "o"})
    path = tmp_path / "config.json"
    save(runtime.config, path)
    if not running:
        runtime.watches.clear()
    runtime.remove_repository("o/a", path, manager if running else None)
    assert load(path).owners[0].except_ == ["a"]
    if running:
        later(account, manager)
        assert watched(manager) == ["o/b"]
