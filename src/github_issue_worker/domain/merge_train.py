"""When a pull request handed to a repository's merge train needs a worker again (F7.9 to F7.12).

The train is RepositoryTemplate's ``merge-train/train.py``: it squashes the eligible pull requests
onto the ``merge-train`` branch, one commit each, runs the full battery there once and merges them.
The names below are its interface, taken from there.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal

from github_issue_worker.domain.claim import RunEntry
from github_issue_worker.domain.pull_request import FAILED_CONCLUSIONS

TRAIN_WORKFLOW = ".github/workflows/train.yml"
TRAIN_BRANCH = "merge-train"
TRAIN_STATUS = "train/full"
REBASE_LABEL = "needs-rebase"
"""The train puts it on a pull request that conflicts with the default branch."""

TRAIN_STEP = "train"
"""The step of a released claim whose pull request the train has."""
TRAIN_LABEL = "worker:train"
HANDED_OVER: Literal["handed-over"] = "handed-over"
"""The verdict of a run that ended with the pull request at the train."""

_CAR = re.compile(r"^Merge-Train-Pull: (\d+)$", re.MULTILINE)
_COMMAND = re.compile(r"/merge(\s.*)?")

Trouble = Literal["conflict", "checks-failed", "train-failed"]


def pulls_in_batch(messages: Iterable[str]) -> frozenset[int]:
    """The pull requests the running batch contains, from the commits it adds to the base."""
    return frozenset(int(number) for text in messages for number in _CAR.findall(text))


def is_train_command(body: str) -> bool:
    """``/merge`` on the first line: a word to the train, not to a worker."""
    first = body.strip().splitlines()[:1]
    return bool(first) and _COMMAND.fullmatch(first[0].strip()) is not None


@dataclass(frozen=True, slots=True)
class AtTrain:
    """What GitHub says about an open pull request the train has."""

    mergeable_state: str
    marked_for_rebase: bool
    """It carries ``needs-rebase`` and its base has commits it lacks. The label alone is not
    enough: it stays until the train's next look, also after the branch was brought up to date."""
    conclusions: tuple[str | None, ...] = ()
    train_state: str = ""
    """The newest ``train/full`` status of its head, empty when it never boarded."""


def trouble(facts: AtTrain) -> Trouble | None:
    """Why the train will not merge the pull request as it is, or None while it may."""
    if facts.mergeable_state == "dirty" or facts.marked_for_rebase:
        return "conflict"
    if any(conclusion in FAILED_CONCLUSIONS for conclusion in facts.conclusions):
        return "checks-failed"
    if facts.train_state in ("failure", "error"):
        return "train-failed"
    return None


def credited(
    runs: tuple[RunEntry, ...], now: datetime
) -> tuple[tuple[RunEntry, ...], RunEntry | None]:
    """The runs with the merge credited to the one that handed the pull request over last, which
    then lasted until the merge as if it had waited for it; and that run, None without one."""
    for index in range(len(runs) - 1, -1, -1):
        if runs[index].verdict == "merged":
            break
        if runs[index].verdict == HANDED_OVER:
            merged = replace(runs[index], verdict="merged", finished=now)
            return (*runs[:index], merged, *runs[index + 1 :]), merged
    return runs, None
