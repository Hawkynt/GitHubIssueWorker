"""The weekly quota out of ``codex app-server`` (F13.12), against output of the installed Codex."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from github_issue_worker.adapters.agents import codex
from github_issue_worker.adapters.agents.codex import CodexAdapter, read_rate_limits
from github_issue_worker.domain.quota import QuotaReading
from github_issue_worker.ports.agents import Invocation, MeteredAgent

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "codex"
NOW = datetime(2026, 12, 30, 21, 30, tzinfo=UTC)
WEEK = QuotaReading(NOW, 0.46, datetime.fromtimestamp(1799035200, UTC))


def lines(name: str) -> list[str]:
    return (FIXTURES / name).read_text(encoding="utf-8").splitlines()


def answer(primary: Any, secondary: Any = None) -> str:
    return json.dumps(
        {"id": 1, "result": {"rateLimits": {"primary": primary, "secondary": secondary}}}
    )


@pytest.mark.parametrize("name", ["rate-limits.ndjson", "rate-limits-week-only.ndjson"])
def test_the_week_is_found_with_and_without_a_five_hour_window(name: str) -> None:
    assert read_rate_limits(lines(name)[-1], NOW) == WEEK


@pytest.mark.parametrize(
    "line",
    [
        lines("rate-limits-signed-out.ndjson")[-1],
        "",
        "not JSON",
        "[]",
        '{"id": 1, "result": null}',
        '{"id": 1, "result": {"rateLimits": null}}',
        answer(None),
        answer({"usedPercent": 15, "windowDurationMins": 300, "resetsAt": 1798673400}),
        answer({"usedPercent": 15, "windowDurationMins": 43200, "resetsAt": 1798673400}),
        answer({"usedPercent": 46, "windowDurationMins": 10080, "resetsAt": None}),
        answer({"usedPercent": 46, "windowDurationMins": 10080, "resetsAt": 10**18}),
        answer({"usedPercent": None, "windowDurationMins": 10080, "resetsAt": 1799035200}),
    ],
)
def test_what_names_no_week_is_no_reading(line: str) -> None:
    assert read_rate_limits(line, NOW) is None


@pytest.mark.parametrize(
    ("name", "expected"),
    [("rate-limits.ndjson", WEEK), ("rate-limits-signed-out.ndjson", None)],
)
def test_the_installation_is_asked_without_a_model_call(
    monkeypatch: pytest.MonkeyPatch, name: str, expected: QuotaReading | None
) -> None:
    asked: list[Invocation] = []

    def converse(
        invocation: Invocation, timeout: float, answers: Callable[[str], bool]
    ) -> str | None:
        asked.append(invocation)
        return next((line for line in lines(name) if answers(line)), None)

    monkeypatch.setattr(codex, "converse", converse)
    adapter = CodexAdapter("codex", env={"CODEX_HOME": "/p"})
    assert isinstance(adapter, MeteredAgent)
    assert adapter.weekly_quota(NOW) == expected
    assert asked[0].argv == ["codex", "app-server"]
    assert asked[0].env == {"CODEX_HOME": "/p"}
    messages = [json.loads(line) for line in asked[0].stdin.splitlines()]
    assert [m["method"] for m in messages] == [
        "initialize",
        "initialized",
        "account/rateLimits/read",
    ]


def test_an_installation_that_does_not_answer_gives_no_reading() -> None:
    assert CodexAdapter("/no/such/codex").weekly_quota(NOW) is None
    assert CodexAdapter(sys.executable).weekly_quota(NOW) is None  # knows no app-server
