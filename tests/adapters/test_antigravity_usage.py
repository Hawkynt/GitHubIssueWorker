"""The weekly quota out of ``agy -p /usage`` (F13.14), against output of the installed agent."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from github_issue_worker.adapters.agents import antigravity
from github_issue_worker.adapters.agents.antigravity import AntigravityAdapter, read_usage
from github_issue_worker.adapters.process import ProcessResult
from github_issue_worker.domain.quota import QuotaReading
from github_issue_worker.ports.agents import Invocation, MeteredAgent

USAGE = (
    Path(__file__).resolve().parent.parent / "fixtures" / "antigravity" / "usage.json"
).read_text(encoding="utf-8")
NOW = datetime(2026, 12, 31, 7, 45, tzinfo=UTC)
WEEK = QuotaReading(NOW, 1 - 0.6480788, datetime(2027, 1, 6, 6, 49, 31, tzinfo=UTC))


def answer(**week: Any) -> str:
    bucket = {"id": "gemini-weekly", "window": "weekly", **week}
    return json.dumps({"command": {"data": {"groups": [{"buckets": [bucket]}]}}})


def test_the_week_of_the_gemini_models_is_read() -> None:
    assert read_usage(USAGE, NOW) == WEEK


@pytest.mark.parametrize(("left", "used"), [(0, 1.0), (1, 0.0), (1.2, 0.0), (-0.1, 1.0)])
def test_the_used_share_stays_between_nothing_and_all(left: float, used: float) -> None:
    reading = read_usage(answer(remaining_fraction=left, reset_time="2027-01-06T06:49:31Z"), NOW)
    assert reading is not None
    assert reading.used == used


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not JSON",
        "[]",
        '{"command": null}',
        '{"command": {"data": {"groups": null}}}',
        '{"command": {"data": {"groups": [null, {"buckets": [null]}]}}}',
        answer(remaining_fraction=1),
        answer(remaining_fraction=None, reset_time="2027-01-06T06:49:31Z"),
        answer(remaining_fraction=0.5, reset_time="soon"),
        answer(remaining_fraction=0.5, reset_time="2027-01-06T06:49:31"),
        answer(id="gemini-5h", remaining_fraction=0.5, reset_time="2027-01-06T06:49:31Z"),
        answer(id="3p-weekly", remaining_fraction=0.5, reset_time="2027-01-06T06:49:31Z"),
    ],
)
def test_what_names_no_week_is_no_reading(text: str) -> None:
    assert read_usage(text, NOW) is None


def test_the_installation_is_asked_without_a_model_call(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[Invocation] = []

    def run(invocation: Invocation, timeout: float) -> ProcessResult:
        asked.append(invocation)
        assert invocation.cwd.is_dir()
        return ProcessResult(0, USAGE, "", timed_out=False)

    monkeypatch.setattr(antigravity, "run_invocation", run)
    adapter = AntigravityAdapter("/portable/agy", {"HOME": "/profile"})

    assert isinstance(adapter, MeteredAgent)
    assert adapter.weekly_quota(NOW) == WEEK
    assert asked[0].argv == ["/portable/agy", "-p", "/usage", "--output-format", "json"]
    assert asked[0].env == {"HOME": "/profile"}


@pytest.mark.parametrize("failure", [FileNotFoundError("agy"), subprocess.SubprocessError()])
def test_an_installation_that_does_not_start_gives_no_reading(
    monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    def run(invocation: Invocation, timeout: float) -> ProcessResult:
        raise failure

    monkeypatch.setattr(antigravity, "run_invocation", run)
    assert AntigravityAdapter("agy").weekly_quota(NOW) is None
