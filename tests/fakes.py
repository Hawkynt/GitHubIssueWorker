"""In-memory stand-ins for the ports, for fast application tests."""

from __future__ import annotations

import itertools
import json
from collections.abc import Callable
from datetime import datetime, timedelta

from github_issue_worker.domain.claim import Claim
from github_issue_worker.domain.presence import Presence
from github_issue_worker.ports.claims import ClaimConflict, ClaimStoreError, StoredClaim


class FakeClock:
    def __init__(self, start: datetime) -> None:
        self._now = start

    def now(self) -> datetime:
        return self._now

    def advance(self, by: timedelta) -> None:
        self._now += by


class InMemoryClaimStore:
    """Compare-and-swap semantics of the git claim store, without git."""

    def __init__(self) -> None:
        self._claims: dict[int, StoredClaim] = {}
        self._history: dict[int, list[Claim]] = {}
        self._versions = itertools.count(1)
        self.interleave_before_write: Callable[[], None] | None = None

    def current(self, issue: int) -> Claim | None:
        stored = self._claims.get(issue)
        return stored.claim if stored else None

    def force_create(self, claim: Claim) -> None:
        self._claims[claim.issue] = StoredClaim(f"v{next(self._versions)}", claim)
        self._history.setdefault(claim.issue, []).append(claim)

    def issues(self) -> list[int]:
        return sorted(self._claims)

    def read(self, issue: int) -> StoredClaim | None:
        return self._claims.get(issue)

    def create(self, claim: Claim) -> str:
        self._interleave()
        if claim.issue in self._claims:
            raise ClaimConflict("a claim already exists")
        return self._store(claim)

    def replace(self, expected: str, claim: Claim) -> str:
        self._interleave()
        current = self._claims.get(claim.issue)
        if current is None or current.version != expected:
            raise ClaimConflict("stale version")
        return self._store(claim)

    def delete(self, issue: int, expected: str) -> None:
        self._interleave()
        current = self._claims.get(issue)
        if current is None or current.version != expected:
            raise ClaimConflict("stale version")
        del self._claims[issue]
        self._history.pop(issue, None)

    def history(self, issue: int, limit: int) -> list[Claim]:
        return self._history.get(issue, [])[-limit:]

    def _interleave(self) -> None:
        hook, self.interleave_before_write = self.interleave_before_write, None
        if hook:
            hook()

    def _store(self, claim: Claim) -> str:
        version = f"v{next(self._versions)}"
        self._claims[claim.issue] = StoredClaim(version, claim)
        self._history.setdefault(claim.issue, []).append(claim)
        return version


class InMemoryPresence:
    """One repository's presence refs, shared by the managers of a test."""

    def __init__(self) -> None:
        self.refs: dict[str, Presence] = {}
        self.writes = 0
        self.unreachable = False
        self.after_write: Callable[[], None] | None = None

    def read(self) -> list[Presence]:
        if self.unreachable:
            raise ClaimStoreError("no route to host")
        return list(self.refs.values())

    def write(self, presence: Presence) -> None:
        if self.unreachable:
            raise ClaimStoreError("no route to host")
        # Through JSON, like the real one, so a field that does not survive it fails here.
        self.refs[presence.manager] = Presence.from_json(json.loads(json.dumps(presence.to_json())))
        self.writes += 1
        hook, self.after_write = self.after_write, None
        if hook:
            hook()
