"""Issues that are worked together in one run (F4.8).

The first issue leads: its claim lists the others, and theirs name it, so whoever holds the
leader's claim has the whole bundle and nobody works one of the others by itself.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Any

from github_issue_worker.domain.issue import Issue
from github_issue_worker.domain.queue import HIGH_PRIORITY_LABEL
from github_issue_worker.domain.split import parent_of


@dataclass(frozen=True, slots=True)
class Bundle:
    """What a claim says about the bundle its issue belongs to."""

    id: int
    """The number of the issue that leads it."""
    issues: tuple[int, ...] = ()
    """On the leader's claim, the others."""
    agreed: bool = False
    """The understanding run chose them. Until then they are only candidates."""
    left: tuple[int, ...] = ()
    """Issues no longer worked with it since the work began, taken out or shipped on their own
    (F4.10); their commits must not be shipped here."""

    def without(self, numbers: Iterable[int]) -> Bundle | None:
        """The leader's bundle once ``numbers`` left it; None when nothing is left to remember."""
        gone = [number for number in numbers if number in self.issues]
        rest = replace(
            self,
            issues=tuple(number for number in self.issues if number not in gone),
            left=(*self.left, *gone) if self.agreed else self.left,
        )
        return rest if rest.issues or rest.left else None

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            **({"issues": list(self.issues)} if self.issues else {}),
            **({"agreed": True} if self.agreed else {}),
            **({"left": list(self.left)} if self.left else {}),
        }

    @staticmethod
    def from_json(data: dict[str, Any]) -> Bundle:
        return Bundle(
            id=int(data["id"]),
            issues=tuple(int(number) for number in data.get("issues") or ()),
            agreed=bool(data.get("agreed", False)),
            left=tuple(int(number) for number in data.get("left") or ()),
        )


def may_join(issue: Issue) -> bool:
    """Whether an issue may be worked together with others, as far as it says so itself."""
    return (
        issue.state == "open"
        and not issue.is_pull_request
        and HIGH_PRIORITY_LABEL not in {label.casefold() for label in issue.labels}
        and parent_of(issue) is None
    )


def own_labels(issue: Issue) -> frozenset[str]:
    """The labels that say what the issue is about, without the workers' own."""
    return frozenset(label for label in issue.labels if not label.startswith("worker"))


def candidates(leader: Issue, queued: Iterable[Issue]) -> list[Issue]:
    """The queued issues that may be worked with ``leader``: those that share a label with it
    first, else in the order given."""
    about = own_labels(leader)
    return sorted(
        (issue for issue in queued if issue.number != leader.number and may_join(issue)),
        key=lambda issue: not about & own_labels(issue),
    )


def _named(subject: str, numbers: Sequence[int]) -> list[int]:
    return [number for number in numbers if re.search(rf"#{number}(?!\d)", subject)]


def foreign_commits(subjects: Iterable[str], left: Sequence[int]) -> list[str]:
    """The commits of issues that left the bundle, by their subjects."""
    return [subject for subject in subjects if _named(subject, left)]


def separate(
    commits: Iterable[tuple[str, frozenset[str]]], issues: Sequence[int]
) -> tuple[tuple[int, ...], ...]:
    """The issues that need a pull request together, from each commit's subject and the files it
    changes (F4.10): those with a file in common, also through a third one. All of them when a
    commit names none, because nobody knows whose it is."""
    files: dict[int, set[str]] = {number: set() for number in issues}
    for subject, changed in commits:
        named = _named(subject, issues)
        if len(named) != 1:
            return (tuple(issues),)
        files[named[0]] |= changed
    groups: list[tuple[set[int], set[str]]] = []
    for number, changed_here in files.items():
        members, touched = {number}, set(changed_here)
        rest = []
        for group in groups:
            if group[1] & touched:
                members |= group[0]
                touched |= group[1]
            else:
                rest.append(group)
        groups = [*rest, (members, touched)]
    found = [tuple(n for n in issues if n in members) for members, _ in groups]
    return tuple(sorted(found, key=lambda group: issues.index(group[0])))


def commit_problem(subjects: Sequence[str], issues: Sequence[int]) -> str | None:
    """Why the commits do not keep the issues of a bundle apart, or None: every issue needs a
    commit that names it, and no commit may name two."""
    missing = [number for number in issues if not any(_named(s, [number]) for s in subjects)]
    mixed = [subject for subject in subjects if len(_named(subject, issues)) > 1]
    problems = []
    if missing:
        listed = ", ".join(f"#{number}" for number in missing)
        problems.append(f"No commit names {listed} in its subject.")
    if mixed:
        problems.append(
            "These commits name more than one issue; split them:\n"
            + "\n".join(f"- {subject}" for subject in mixed)
        )
    if not problems:
        return None
    return (
        "Every issue of this run needs a commit of its own, with its number at the end of the "
        "subject, like `+ retries are counted (#43)`.\n\n" + "\n".join(problems)
    )


def without_closing(body: str, numbers: Iterable[int]) -> str:
    """A pull request's body without the ``Closes`` lines of ``numbers``."""
    dropped = {f"Closes #{number}" for number in numbers}
    return "\n".join(line for line in body.splitlines() if line.strip() not in dropped)
