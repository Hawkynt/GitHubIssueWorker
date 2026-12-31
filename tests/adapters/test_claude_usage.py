"""The weekly quota out of ``claude -p /usage`` (F13.9), against captured output."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from github_issue_worker.adapters.agents import claude
from github_issue_worker.adapters.agents.claude import ClaudeAdapter, read_usage
from github_issue_worker.adapters.process import ProcessResult
from github_issue_worker.domain.quota import QuotaReading
from github_issue_worker.ports.agents import Invocation, MeteredAgent

CAPTURED = (
    Path(__file__).resolve().parent.parent / "fixtures" / "claude" / "usage.json"
).read_text(encoding="utf-8")
TEXT = json.loads(CAPTURED)["result"]
NOW = datetime(2026, 12, 30, 21, 30, tzinfo=UTC)
WEEK = QuotaReading(NOW, 0.46, datetime(2027, 1, 4, 4, 0, tzinfo=UTC))  # 5am in Berlin


def test_the_captured_usage_gives_the_week_of_all_models() -> None:
    assert read_usage(TEXT, NOW) == WEEK


def test_an_account_without_a_five_hour_limit_is_normal() -> None:
    text = "\n".join(line for line in TEXT.splitlines() if "Current session" not in line)
    assert read_usage(text, NOW) == WEEK


@pytest.mark.parametrize(
    ("resets", "expected"),
    [
        ("Dec 31, 12:30am (Europe/Berlin)", datetime(2026, 12, 30, 23, 30, tzinfo=UTC)),
        ("12pm (UTC)", datetime(2026, 12, 31, 12, 0, tzinfo=UTC)),
        ("11:59pm (UTC)", datetime(2026, 12, 30, 23, 59, tzinfo=UTC)),
    ],
)
def test_a_reset_in_this_year_or_today_leaves_parts_out(resets: str, expected: datetime) -> None:
    reading = read_usage(f"Current week (all models): 7% used · resets {resets}", NOW)
    assert reading == QuotaReading(NOW, 0.07, expected)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "You are using an API key",
        "Current week (all models): 0% used",
        "Current week (all models): 7% used · resets Jan 4, 5am (Nowhere/Land)",
        "Current week (all models): 7% used · resets Feb 31, 5am (UTC)",
    ],
)
def test_what_cannot_be_read_is_no_reading(text: str) -> None:
    assert read_usage(text, NOW) is None


def test_the_installation_is_asked_without_a_session(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[Invocation] = []

    def answer(invocation: Invocation, timeout: float) -> ProcessResult:
        asked.append(invocation)
        return ProcessResult(0, CAPTURED, "")

    monkeypatch.setattr(claude, "run_invocation", answer)
    adapter = ClaudeAdapter("claude", env={"CLAUDE_CONFIG_DIR": "/p"})
    assert isinstance(adapter, MeteredAgent)
    assert adapter.weekly_quota(NOW) == WEEK
    assert asked[0].argv[1:3] == ["-p", "/usage"]
    assert "--no-session-persistence" in asked[0].argv
    assert asked[0].env == {"CLAUDE_CONFIG_DIR": "/p"}


def test_an_installation_that_does_not_answer_gives_no_reading() -> None:
    assert ClaudeAdapter("/no/such/claude").weekly_quota(NOW) is None
    assert ClaudeAdapter(sys.executable).weekly_quota(NOW) is None  # prints no JSON
