"""F12.14: a login that ends within seven days is shown and logged, from what the agent says."""

from __future__ import annotations

import json
import logging
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from github_issue_worker.adapters.agents.claude import ClaudeAdapter
from github_issue_worker.adapters.state_store import JsonStateStore
from github_issue_worker.application.manager import WorkerSlot
from github_issue_worker.configuration import Configuration
from github_issue_worker.domain.login import ends_soon
from github_issue_worker.ports.agents import AuthenticationStatus
from github_issue_worker.ui import pages
from github_issue_worker.ui.live import RuntimeBackend
from github_issue_worker.ui.model import Snapshot, WorkerView
from github_issue_worker.wiring import Runtime
from tests.application.run_fakes import FakeWorkspace
from tests.fakes import FakeClock

FIXTURES = Path(__file__).parent / "fixtures" / "claude"
END = datetime(2027, 1, 11, 20, 47, 34, 776000, tzinfo=UTC)
"""The end in the recorded answer."""


def recorded(name: str, **changes: object) -> str:
    return json.dumps(json.loads((FIXTURES / name).read_text(encoding="utf-8")) | changes)


def ask(answer: str, code: int = 0) -> AuthenticationStatus:
    with patch("github_issue_worker.adapters.agents.claude.subprocess.run") as call:
        call.return_value = subprocess.CompletedProcess([], code, answer, "")
        return ClaudeAdapter("claude").authentication()


def test_the_end_of_the_login_is_read_from_the_recorded_status() -> None:
    status = ask(recorded("auth-status.json"))
    assert status.authenticated is True and status.ends_at == END


def test_a_signed_out_installation_has_no_login_that_ends() -> None:
    status = ask(recorded("auth-status-signed-out.json"), code=1)
    assert status.authenticated is False and status.ends_at is None


@pytest.mark.parametrize("value", [None, "", "soon", 1799700454, "2027-01-11T20:47:34"])
def test_an_end_that_cannot_be_read_leaves_the_login_good(value: object) -> None:
    status = ask(recorded("auth-status.json", loginExpiresAt=value))
    assert status.authenticated is True and status.ends_at is None


@pytest.mark.parametrize(
    ("left", "soon"),
    [
        (timedelta(days=7, seconds=1), False),
        (timedelta(days=7), True),
        (timedelta(hours=1), True),
        (timedelta(hours=-1), True),
    ],
)
def test_a_login_ends_soon_from_seven_days_before(left: timedelta, soon: bool) -> None:
    assert ends_soon(END, END - left) is soon


class Watched:
    """A manager's runtime whose two workers share an installation with the recorded login."""

    def __init__(self, tmp_path: Path, left: timedelta) -> None:
        self.clock = FakeClock(END - left)
        self.runtime = Runtime(
            config=Configuration(),
            home=tmp_path,
            api=SimpleNamespace(clock=self.clock),  # type: ignore[arg-type]
            state=JsonStateStore(tmp_path / "state.json"),
            manager_id="m",
            workspace=FakeWorkspace(tmp_path),  # type: ignore[arg-type]
        )
        self.runtime.adapters["claude"] = ClaudeAdapter("claude")
        self.runtime.slots[:] = [
            WorkerSlot("claude", "claude", "a"),
            WorkerSlot("claude.2", "claude", "a", worker="claude"),
            WorkerSlot("codex", "codex", "b"),
        ]

    def check(self, answer: str | None = None, code: int = 0) -> None:
        self.runtime._auth_checked.clear()
        with patch("github_issue_worker.adapters.agents.claude.subprocess.run") as call:
            call.return_value = subprocess.CompletedProcess(
                [], code, answer or recorded("auth-status.json"), ""
            )
            self.runtime.refresh_auth()

    @property
    def ends(self) -> list[datetime | None]:
        return [slot.login_ends for slot in self.runtime.slots]


def warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


def test_a_login_with_more_than_a_week_left_is_not_mentioned(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    watched = Watched(tmp_path, timedelta(days=12))
    watched.check()
    assert watched.ends == [None, None, None] and not warnings(caplog)


def test_a_login_in_its_last_week_is_logged_once_for_each_day_left(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    watched = Watched(tmp_path, timedelta(days=6, hours=12))
    watched.check()
    watched.clock.advance(timedelta(minutes=1))
    watched.check()
    assert watched.ends == [END, END, None]
    assert len(warnings(caplog)) == 1
    assert "worker claude: login ends 2027-01-11 20:47 UTC (in 6d 12h)" in warnings(caplog)[0]
    assert "claude auth login" in warnings(caplog)[0]
    watched.clock.advance(timedelta(days=1))
    watched.check()
    assert len(warnings(caplog)) == 2
    assert all(slot.auth_error is None for slot in watched.runtime.slots)


def test_a_new_sign_in_ends_the_warning(tmp_path: Path) -> None:
    watched = Watched(tmp_path, timedelta(days=2))
    watched.check()
    watched.check(recorded("auth-status.json", loginExpiresAt="2027-02-10T08:00:00.000Z"))
    assert watched.ends == [None, None, None]


def test_an_ended_login_is_reported_as_signed_out_instead(tmp_path: Path) -> None:
    watched = Watched(tmp_path, timedelta(hours=1))
    watched.check()
    watched.check(recorded("auth-status-signed-out.json"), code=1)
    assert watched.ends == [None, None, None]
    assert watched.runtime.slots[0].auth_error


def test_no_answer_keeps_what_was_known(tmp_path: Path) -> None:
    watched = Watched(tmp_path, timedelta(days=2))
    watched.check()
    watched.check("unknown command auth", code=1)
    assert watched.ends == [END, END, None]


def test_the_cockpit_shows_the_end_on_the_lane_of_the_worker() -> None:
    now = END - timedelta(days=6, hours=12)
    ending = WorkerView("claude", "Claude Code", "a", "-", "idle", login_ends=END)
    other = WorkerView("codex", "Codex", "b", "-", "idle")
    html = pages.cockpit_fragment(Snapshot("m", now, (ending, other), (), ()), [])
    lane, rest = html.split('aria-label="claude"', 1)[1].split('aria-label="codex"', 1)
    assert "Login ends" in lane and "2027-01-11 20:47 UTC" in lane
    assert 'data-until="2027-01-11T20:47:34.776000+00:00">6d 12h<' in lane
    assert "Login ends" not in rest and "Login ends" not in html.split('aria-label="claude"')[0]


def test_the_live_view_takes_the_end_from_the_worker(tmp_path: Path) -> None:
    watched = Watched(tmp_path, timedelta(days=2))
    watched.check()
    backend = object.__new__(RuntimeBackend)
    backend._runtime = watched.runtime
    backend._history_at = float("inf")
    backend._history = []
    backend._fleet = []
    backend._claims = ()
    view = backend._worker(watched.runtime.slots[0], watched.clock.now())
    assert view.login_ends == END and view.state == "idle"
