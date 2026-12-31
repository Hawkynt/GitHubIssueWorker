"""F7.9 to F7.12: the merge train's words, and when a waiting pull request needs a worker."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from github_issue_worker.domain.claim import Claim, ClaimPolicy, Holder, RunEntry
from github_issue_worker.domain.merge_train import (
    AtTrain,
    credited,
    is_train_command,
    pulls_in_batch,
    trouble,
)

T0 = datetime(2026, 10, 30, 12, 0, tzinfo=UTC)


def entry(verdict: str, minutes: int) -> RunEntry:
    at = T0 + timedelta(minutes=minutes)
    return RunEntry("pc", "claude", "claude", "Opus", "first", verdict, at, at)


def test_the_batch_is_read_from_the_trailers_of_its_commits() -> None:
    # The message format of RepositoryTemplate's merge-train/train.py, car_message.
    car = (
        "+ Uploads retry (#7)\n\nMerge-Train-Pull: 7\nMerge-Train-Head: abc\nMerge-Train-Base: d\n"
    )
    assert pulls_in_batch([car, car.replace("Pull: 7", "Pull: 12"), "* unrelated #9"]) == {7, 12}


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("/merge", True),
        ("/merge please\nthanks", True),
        ("please /merge", False),
        ("/merged", False),
        ("", False),
    ],
)
def test_only_a_leading_merge_command_is_for_the_train(body: str, expected: bool) -> None:
    assert is_train_command(body) is expected


@pytest.mark.parametrize(
    ("facts", "expected"),
    [
        (AtTrain("clean", False, ("success", None), "pending"), None),
        (AtTrain("blocked", False), None),
        (AtTrain("dirty", False), "conflict"),
        (AtTrain("clean", True), "conflict"),
        (AtTrain("clean", False, ("success", "failure")), "checks-failed"),
        (AtTrain("clean", False, ("success",), "failure"), "train-failed"),
    ],
)
def test_what_keeps_the_train_from_merging(facts: AtTrain, expected: str | None) -> None:
    assert trouble(facts) == expected


def test_the_merge_is_credited_to_the_run_that_handed_over_last() -> None:
    runs = (entry("handed-over", 0), entry("handed-over", 60), entry("failed", 90))
    after, run = credited(runs, T0 + timedelta(hours=3))
    assert [r.verdict for r in after] == ["handed-over", "merged", "failed"]
    assert run == after[1] and run.finished == T0 + timedelta(hours=3)


def test_a_merge_is_never_credited_twice() -> None:
    runs = (entry("handed-over", 0), entry("merged", 60))
    assert credited(runs, T0) == (runs, None)


def test_the_claim_keeps_the_repair_rounds() -> None:
    policy = ClaimPolicy(timedelta(days=7), timedelta(days=1))
    claim = policy.new_claim(1, Holder("pc", "w"), T0, "issue/1").replace(repairs=2)
    assert Claim.from_json(claim.to_json()) == claim
