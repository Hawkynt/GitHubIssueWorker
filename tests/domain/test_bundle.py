"""F4.8: which issues may be worked together, and how their commits are told apart."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from github_issue_worker.domain.bundle import (
    Bundle,
    candidates,
    commit_problem,
    foreign_commits,
    may_join,
    separate,
    without_closing,
)
from github_issue_worker.domain.issue import Actor, Issue
from github_issue_worker.product import MARKER_PREFIX

T0 = datetime(2026, 10, 30, 12, 0, tzinfo=UTC)


def issue(number: int, *labels: str) -> Issue:
    return Issue(
        number, f"I{number}", "", "open", Actor("Hawkynt"), frozenset(labels), False, T0, T0
    )


def test_urgent_split_closed_and_pull_requests_are_never_bundled() -> None:
    assert may_join(issue(1, "bug", "priority:low"))
    assert not may_join(issue(1, "Priority:High"))
    assert not may_join(replace(issue(1), is_pull_request=True))
    assert not may_join(replace(issue(1), state="closed"))
    assert not may_join(replace(issue(1), body=f"{MARKER_PREFIX}sub-issue of #9 -->"))


def test_issues_that_share_a_label_come_first_and_the_workers_own_labels_do_not_count() -> None:
    queued = [issue(1, "ui"), issue(2, "worker:queued"), issue(3, "docs"), issue(4, "ui")]
    found = candidates(issue(1, "ui", "worker:queued"), queued)
    assert [item.number for item in found] == [4, 2, 3]


def test_an_issue_that_leaves_after_the_work_began_is_remembered() -> None:
    assert Bundle(1, (2, 3)).without([2]) == Bundle(1, (3,))
    assert Bundle(1, (2, 3)).without([2, 3]) is None
    begun = Bundle(1, (2, 3), agreed=True).without([2, 3, 9])
    assert begun == Bundle(1, (), agreed=True, left=(2, 3))
    assert Bundle.from_json(begun.to_json()) == begun


@pytest.mark.parametrize(
    ("subjects", "problem"),
    [
        (["+ a (#4)", "+ b (#42)"], None),
        (["+ a (#4)", "+ b (#42)", "* tidied"], None),
        (["+ a (#42)"], "No commit names #4 "),
        (["+ a (#4)", "+ b (#42)", "+ both (#4, #42)"], "- + both (#4, #42)"),
    ],
)
def test_every_issue_needs_a_commit_of_its_own(subjects: list[str], problem: str | None) -> None:
    found = commit_problem(subjects, (4, 42))
    assert found is None if problem is None else problem in (found or "")


def test_the_traces_of_an_issue_that_left_are_found() -> None:
    assert foreign_commits(["+ a (#4)", "+ b (#42)"], (4,)) == ["+ a (#4)"]
    assert without_closing("+ a\n\nCloses #4\nCloses #42", (4,)) == "+ a\n\nCloses #42"


@pytest.mark.parametrize(
    ("commits", "groups"),
    [
        ([("+ a (#1)", "a"), ("+ b (#2)", "b"), ("+ c (#3)", "c")], ((1,), (2,), (3,))),
        ([("+ a (#1)", "a"), ("+ b (#2)", "bc"), ("+ c (#3)", "c")], ((1,), (2, 3))),
        ([("+ a (#1)", "a"), ("+ b (#2)", "b"), ("+ c (#3)", "ab")], ((1, 2, 3),)),
        (
            [("+ a (#1)", "a"), ("+ b (#2)", "b"), ("+ a (#1)", "c"), ("+ c (#3)", "c")],
            ((1, 3), (2,)),
        ),
        ([("+ a (#1)", "a"), ("+ b (#2)", "b"), ("+ c (#3)", "c"), ("* tidy", "d")], ((1, 2, 3),)),
    ],
)
def test_issues_are_kept_together_by_the_files_they_share(
    commits: list[tuple[str, str]], groups: tuple[tuple[int, ...], ...]
) -> None:
    touched = [(subject, frozenset(files)) for subject, files in commits]
    assert separate(touched, (1, 2, 3)) == groups
