from __future__ import annotations

import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from github_issue_worker.adapters.git_presence import GitPresenceStore
from github_issue_worker.application.dry_run import DryRunPresence
from github_issue_worker.domain.presence import AccountPresence, Presence
from github_issue_worker.domain.quota import QuotaReading
from github_issue_worker.ports.claims import ClaimStoreError

pytestmark = pytest.mark.external_interop

T0 = datetime(2026, 10, 30, 12, 0, 0, 250, tzinfo=UTC)


def git(*args: str, cwd: Path) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)
    return result.stdout.strip()


@pytest.fixture
def remote(tmp_path: Path) -> Path:
    bare = tmp_path / "remote.git"
    git("init", "-q", "--bare", str(bare), cwd=tmp_path)
    return bare


def store(remote: Path, name: str) -> GitPresenceStore:
    where = remote.parent / name
    git("clone", "-q", str(remote), str(where), cwd=remote.parent)
    return GitPresenceStore(where)


def presence(manager: str, running: int = 1) -> Presence:
    account = AccountPresence(running, 4, 2, QuotaReading(T0, 0.46, T0 + timedelta(days=3)))
    return Presence(manager, T0, T0, {"0123": account, "4567": AccountPresence()})


def test_managers_read_each_other_s_latest_presence(remote: Path) -> None:
    here, there = store(remote, "here"), store(remote, "there")
    assert here.read() == []
    here.write(presence("office-pc-7f3a"))
    there.write(presence("laptop-01ab"))
    here.write(presence("office-pc-7f3a", running=3))
    expected = [presence("laptop-01ab"), presence("office-pc-7f3a", running=3)]
    assert there.read() == expected and here.read() == expected
    # Renewed every quarter of an hour for years: no history piles up.
    assert git("rev-list", "--count", "refs/ghiw/managers/office-pc-7f3a", cwd=remote) == "1"


def test_an_unreadable_or_deleted_presence_does_not_hide_the_others(remote: Path) -> None:
    here = store(remote, "here")
    for manager in ("a", "b", "c"):
        here.write(presence(manager))
    broken = here._commit_file("presence.json", {"v": 2}, message="x", author="a", manager="a")
    git("push", "-q", "origin", f"+{broken}:refs/ghiw/managers/a", cwd=remote.parent / "here")
    git("update-ref", "-d", "refs/ghiw/managers/b", cwd=remote)
    assert here.read() == [presence("c")]


def test_an_unreachable_remote_is_a_store_error(remote: Path) -> None:
    here = store(remote, "here")
    remote.rename(remote.with_name("gone.git"))
    with pytest.raises(ClaimStoreError):
        here.read()
    with pytest.raises(ClaimStoreError):
        here.write(presence("a"))


def test_a_dry_run_sees_the_others_and_writes_nothing(remote: Path) -> None:
    here = store(remote, "here")
    here.write(presence("laptop-01ab"))
    dry = DryRunPresence(here)
    dry.write(presence("office-pc-7f3a"))
    assert {p.manager for p in dry.read()} == {"laptop-01ab", "office-pc-7f3a"}
    assert [p.manager for p in here.read()] == ["laptop-01ab"]
