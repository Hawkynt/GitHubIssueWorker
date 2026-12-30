"""Which issues opened before the watch began are worked, and how many at once (F2.9)."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class BacklogFilter:
    limit: int | None = None
    """How many backlog issues are queued or in work at once; None: all of them."""
    required: frozenset[str] = frozenset()
    excluded: frozenset[str] = frozenset()
    """Label names, case-folded; build them with `of`."""

    @classmethod
    def of(
        cls, required: Iterable[str], excluded: Iterable[str], limit: int | None = None
    ) -> BacklogFilter:
        return cls(
            limit,
            frozenset(label.casefold() for label in required),
            frozenset(label.casefold() for label in excluded),
        )

    def takes(self, labels: Iterable[str]) -> bool:
        """Every required label is there and no excluded one."""
        names = {label.casefold() for label in labels}
        return self.required <= names and not self.excluded & names
