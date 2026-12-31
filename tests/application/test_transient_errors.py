"""GitHub hiccups cost a poll, never an issue, and never a traceback in the log."""

from __future__ import annotations

import logging

import pytest

from github_issue_worker.application.manager import transient
from github_issue_worker.ports.claims import ClaimStoreError
from github_issue_worker.ports.github import GhUnavailable, GitHubError, RateLimited
from tests.application.test_manager import T0, Fixture, issue, slot


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (GitHubError(502, "Server Error"), True),
        (GitHubError(500, "request failed"), True),
        (GhUnavailable("error connecting to api.github.com"), True),
        (ClaimStoreError("Empty reply from server"), True),
        (GitHubError(404, "Not Found"), False),
        (GitHubError(422, "Validation Failed"), False),
        (RateLimited(403, "rate limited", T0), False),
        (ValueError("a bug"), False),
    ],
)
def test_given_an_error_when_classified_then_only_outages_are_transient(
    error: Exception, expected: bool
) -> None:
    assert transient(error) is expected


def test_given_github_failing_for_an_issue_when_polled_then_the_next_poll_takes_it_up(
    caplog: pytest.LogCaptureFixture,
) -> None:
    f = Fixture([slot("free")])
    real = f.host.comments
    failures = [GitHubError(503, "No server is currently available")]

    def comments(number: int) -> list:  # type: ignore[type-arg]
        if failures:
            raise failures.pop()
        return real(number)

    f.host.comments = comments  # type: ignore[method-assign]
    f.new_issues(issue(1))
    with caplog.at_level(logging.WARNING):
        f.manager.tick()
    assert f.runs == []
    (record,) = [r for r in caplog.records if "#1" in r.getMessage()]
    assert record.levelno == logging.WARNING and record.exc_info is None
    assert "503" in record.getMessage()

    f.manager.tick()  # the poll reports nothing new; the deferred issue is still worked
    assert [run.issue for run in f.runs] == [1]


def test_given_a_bug_for_an_issue_when_polled_then_it_is_logged_with_its_traceback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    f = Fixture([slot("free")])

    def comments(number: int) -> list:  # type: ignore[type-arg]
        raise ValueError("a bug")

    f.host.comments = comments  # type: ignore[method-assign]
    f.new_issues(issue(1))
    with caplog.at_level(logging.ERROR):
        f.manager.tick()
    (record,) = [r for r in caplog.records if "#1" in r.getMessage()]
    assert record.levelno == logging.ERROR and record.exc_info is not None
