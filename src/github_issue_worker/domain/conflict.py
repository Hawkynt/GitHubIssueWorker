"""Pull requests that conflict with their base: which are repaired, and in which order
(F16.11 to F16.13). The same listing tells a new issue which files are being changed (F4.7)."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from github_issue_worker.domain.claim import Claim, ClaimState

MAX_CONFLICT_ATTEMPTS = 3
"""Runs that may try to resolve a pull request's conflicts before the worker asks."""

_ISSUE_BRANCH = re.compile(r"issue/(\d+)(?:-|$)")
_REPAIRED_AFTER = frozenset({"awaiting-review", "failed"})
"""Steps of a released claim that a conflict brings back; an open question waits for its answer."""


@dataclass(frozen=True, slots=True)
class OpenPull:
    """An open pull request as the repository's listing shows it."""

    number: int
    head_ref: str
    head_sha: str
    base_ref: str
    base_sha: str
    """Where the base branch is now, not where it was when the pull request was opened."""
    conflict: bool | None = False
    """None while GitHub still works out whether it can be merged."""
    same_repository: bool = True
    title: str = ""
    author: str = ""
    files: tuple[str, ...] = ()
    """The first files it changes, of ``file_count``."""
    file_count: int = 0

    @property
    def work_item(self) -> int:
        """The number it is worked under: its issue's when the manager opened it for one."""
        found = _ISSUE_BRANCH.match(self.head_ref) if self.same_repository else None
        return int(found.group(1)) if found else self.number


def below(pull: OpenPull, pulls: Iterable[OpenPull]) -> tuple[OpenPull, ...]:
    """The pull requests ``pull`` is stacked on, the nearest first."""
    by_head = {other.head_ref: other for other in pulls if other.same_repository}
    found: list[OpenPull] = []
    seen = {pull.number}
    lower = by_head.get(pull.base_ref)
    while lower is not None and lower.number not in seen:
        found.append(lower)
        seen.add(lower.number)
        lower = by_head.get(lower.base_ref)
    return tuple(found)


def repair_order(
    conflicts: Iterable[OpenPull],
    pulls: Sequence[OpenPull],
    rank: Callable[[OpenPull], int] = lambda pull: 1,
) -> list[OpenPull]:
    """The bottom of a stack first, then by ``rank`` (the priority label), then the oldest."""
    return sorted(conflicts, key=lambda pull: (len(below(pull, pulls)), rank(pull), pull.number))


def wants_repair(claim: Claim | None, pull: OpenPull) -> bool:
    """Whether the conflict alone asks for a run: once per head and base (F16.13)."""
    if not pull.conflict:
        return False
    if claim is None:
        return True
    if claim.state is not ClaimState.RELEASED:
        return False
    tried = claim.conflict_repair
    if tried is not None and (tried.head, tried.base) == (pull.head_sha, pull.base_sha):
        return False
    if claim.step == "needs-input":
        seen = claim.consumed_through.head
        return seen is not None and seen != pull.head_sha
    return claim.step in _REPAIRED_AFTER
