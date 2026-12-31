"""Areas: parts of a repository whose issues are treated in their own way (F3.12)."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Area:
    """What applies to the issues and pull requests that carry ``label``."""

    label: str
    paths: tuple[str, ...] = ()
    """Globs of the files the area lives in: a hint for the agent, not a boundary."""
    worker: str | None = None
    """The worker that takes an issue of the area when it is free."""
    instructions: str = ""
    max_active_issues: int | None = None
    """Soft limit of live claims in the area over all managers; None is no limit."""

    def has(self, labels: Iterable[str]) -> bool:
        """GitHub's labels ignore case, so this does too."""
        return self.label.casefold() in {label.casefold() for label in labels}


def areas_of(areas: Iterable[Area], labels: Iterable[str]) -> tuple[Area, ...]:
    """The areas an issue with ``labels`` belongs to, in configured order."""
    labels = frozenset(labels)
    return tuple(area for area in areas if area.has(labels))
