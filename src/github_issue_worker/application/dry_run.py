"""A dry run (F10.4): every write is left out and logged instead.

What a dry run would have written it keeps in memory for the rest of the command, so a claim it
"took" is renewed and released like a real one and later steps still find it.
"""

from __future__ import annotations

import itertools
import logging

from github_issue_worker.domain.claim import Claim
from github_issue_worker.domain.presence import Presence
from github_issue_worker.ports.claims import ClaimConflict, ClaimStore, StoredClaim
from github_issue_worker.ports.presence import PresenceStore

log = logging.getLogger(__name__)

_CLAIMS = "refs/ghiw/claims"


def would(write: str) -> None:
    """Log one write a dry run leaves out."""
    log.info("dry run, not written: %s", write)


class DryRunClaims:
    """A `ClaimStore` that reads through to ``store`` and keeps its own writes in memory.

    The compare-and-swap rules still hold against what the dry run sees, so a dry run conflicts
    exactly where a real one would.
    """

    def __init__(self, store: ClaimStore) -> None:
        self._store = store
        # An issue's entry is what the dry run wrote; None marks a claim it deleted.
        self._written: dict[int, StoredClaim | None] = {}
        self._history: dict[int, list[Claim]] = {}
        self._deleted: set[int] = set()
        self._versions = itertools.count(1)

    def issues(self) -> list[int]:
        stored = set(self._store.issues())
        for issue, written in self._written.items():
            if written is None:
                stored.discard(issue)
            else:
                stored.add(issue)
        return sorted(stored)

    def read(self, issue: int) -> StoredClaim | None:
        if issue in self._written:
            return self._written[issue]
        return self._store.read(issue)

    def history(self, issue: int, limit: int) -> list[Claim]:
        if self._written.get(issue, True) is None:
            return []
        earlier = [] if issue in self._deleted else self._store.history(issue, limit)
        return [*earlier, *self._history.get(issue, [])][-limit:]

    def create(self, claim: Claim) -> str:
        if self.read(claim.issue) is not None:
            raise ClaimConflict(f"the claim of issue {claim.issue} already exists")
        return self._write(claim, "create")

    def replace(self, expected: str, claim: Claim) -> str:
        self._expect(claim.issue, expected)
        return self._write(claim, "update")

    def delete(self, issue: int, expected: str) -> None:
        self._expect(issue, expected)
        would(f"delete {_CLAIMS}/{issue}")
        self._written[issue] = None
        self._history.pop(issue, None)
        self._deleted.add(issue)

    def _expect(self, issue: int, expected: str) -> None:
        current = self.read(issue)
        if current is None or current.version != expected:
            raise ClaimConflict(f"the claim of issue {issue} changed")

    def _write(self, claim: Claim, verb: str) -> str:
        version = f"dry-run-{next(self._versions)}"
        would(f"{verb} {_CLAIMS}/{claim.issue}: {claim.state} by {claim.holder}")
        self._written[claim.issue] = StoredClaim(version, claim)
        self._history.setdefault(claim.issue, []).append(claim)
        return version


class DryRunPresence:
    """A `PresenceStore` that shows the others and keeps this manager's presence in memory."""

    def __init__(self, store: PresenceStore) -> None:
        self._store = store
        self._written: dict[str, Presence] = {}

    def read(self) -> list[Presence]:
        stored = [p for p in self._store.read() if p.manager not in self._written]
        return [*stored, *self._written.values()]

    def write(self, presence: Presence) -> None:
        would(f"update refs/ghiw/managers/{presence.manager}")
        self._written[presence.manager] = presence
