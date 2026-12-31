"""The coordinator: claims, renews, moves, releases and fences claims (F11.1, F11.3 to F11.5),
and gives up on issues that keep losing their holders (F11.12)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime

from github_issue_worker.domain.bundle import Bundle
from github_issue_worker.domain.claim import (
    Claim,
    ClaimPolicy,
    ClaimState,
    ConflictRepair,
    Holder,
    RunEntry,
)
from github_issue_worker.ports.claims import ClaimConflict, ClaimStore
from github_issue_worker.ports.clock import Clock


class ClaimLost(Exception):
    """The claim is no longer this holder's. The run must stop and discard its local work."""


@dataclass(frozen=True, slots=True)
class ClaimHandle:
    """A claim as this holder last wrote it. Every operation returns the next handle."""

    version: str
    claim: Claim


@dataclass(frozen=True, slots=True)
class Coordinator:
    store: ClaimStore
    clock: Clock
    policy: ClaimPolicy
    before_write: Callable[[], None] = lambda: None
    """A repository suspended after losing access cannot change even an existing claim."""

    def claim(self, issue: int, holder: Holder, branch: str, model: str = "") -> ClaimHandle | None:
        """Claim ``issue`` for ``holder``, or None when it is held or another claimant won."""
        self.before_write()
        now = self.clock.now()
        current = self.store.read(issue)
        try:
            if current is None:
                fresh = self.policy.new_claim(
                    issue=issue, holder=holder, now=now, branch=branch, model=model
                )
                self.before_write()
                return ClaimHandle(self.store.create(fresh), fresh)

            if not self.policy.may_claim(current.claim, now):
                return None

            taken = self.policy.taken_over(current.claim, holder, now, model=model)
            self.before_write()
            return ClaimHandle(self.store.replace(current.version, taken), taken)
        except ClaimConflict:
            return None

    def join(
        self, issue: int, leader: int, holder: Holder, branch: str, model: str = ""
    ) -> ClaimHandle | None:
        """Claim an issue nobody has started on for the bundle ``leader`` leads, or None when it
        has a claim already or another claimant won (F4.8)."""
        self.before_write()
        if self.store.read(issue) is not None:
            return None
        fresh = self.policy.new_claim(
            issue=issue, holder=holder, now=self.clock.now(), branch=branch, model=model
        ).replace(bundle=Bundle(leader), step=f"with #{leader}")
        try:
            self.before_write()
            return ClaimHandle(self.store.create(fresh), fresh)
        except ClaimConflict:
            return None

    def companions(self, leader: Claim) -> dict[int, ClaimHandle]:
        """The claims of the issues worked with ``leader``'s. One that names another leader, or
        none, was let go already."""
        found = {}
        for number in leader.companions:
            stored = self.store.read(number)
            if stored is not None and stored.claim.leader == leader.issue:
                found[number] = ClaimHandle(stored.version, stored.claim)
        return found

    def is_done(self, issue: int) -> bool:
        stored = self.store.read(issue)
        return stored is not None and stored.claim.state is ClaimState.DONE

    def follow(self, handle: ClaimHandle, leader: Claim) -> ClaimHandle:
        """Give a companion's claim to whoever holds its leader's. The leader's claim is the lock
        of the whole bundle, so this one's own lease does not matter."""
        claim = handle.claim
        if claim.state is ClaimState.WORKING and claim.holder == leader.holder:
            return handle
        moved = self.policy.taken_over(claim, leader.holder, self.clock.now(), model=leader.model)
        return self._write(handle, moved.replace(step=f"with #{leader.issue}"))

    def leave(
        self,
        handle: ClaimHandle,
        step: str,
        consumed: int | None = None,
        bundle: Bundle | None = None,
    ) -> ClaimHandle:
        """Release a companion that is no longer worked with its leader; ``bundle`` is the one it
        belongs to from now on."""
        return self.release(
            ClaimHandle(handle.version, handle.claim.replace(bundle=bundle)),
            step=step,
            consumed=consumed,
        )

    def ship(
        self, handle: ClaimHandle, bundle: Bundle | None, step: str, consumed: int | None
    ) -> ClaimHandle:
        """Release a companion whose pull request is open, in one write with the ``bundle`` it
        belongs to from now on (F4.10)."""
        own = ClaimHandle(handle.version, handle.claim.replace(bundle=bundle))
        return self.release(own, step=step, consumed=consumed)

    def set_bundle(self, handle: ClaimHandle, bundle: Bundle | None) -> ClaimHandle:
        if handle.claim.bundle == bundle:
            return handle
        return self._write(handle, handle.claim.replace(bundle=bundle))

    def give_up(self, issue: int) -> Claim | None:
        """Release a stalled claim at ``failed`` instead of taking it over once more (F11.12).

        Returns the claim as it was, the evidence for the failure, or None when it has not
        stalled or somebody else wrote it first.
        """
        self.before_write()
        now = self.clock.now()
        current = self.store.read(issue)
        if current is None or not self.policy.stalled(current.claim, now):
            return None
        try:
            self.before_write()
            self.store.replace(current.version, self.policy.given_up(current.claim, now))
        except ClaimConflict:
            return None
        return current.claim

    def renew(
        self, handle: ClaimHandle, step: str | None = None, model: str | None = None
    ) -> ClaimHandle:
        changes = {"step": step} if step is not None else {}
        if model is not None:
            changes["model"] = model
        return self._write(handle, self.policy.renewed(handle.claim, self.clock.now(), **changes))

    def fence(self, handle: ClaimHandle) -> ClaimHandle:
        """Confirm the claim is still this holder's before an outward write (F11.4).

        A claim past its expiry (the machine was off) is renewed first, and only a successful
        renewal lets the write go ahead.
        """
        self.before_write()
        current = self.store.read(handle.claim.issue)
        if current is None or current.version != handle.version:
            raise ClaimLost(f"issue {handle.claim.issue}: the claim changed since it was written")
        if self.clock.now() >= handle.claim.expires_at:
            return self.renew(handle)
        self.before_write()
        return handle

    def set_merge_conflict(self, handle: ClaimHandle, conflict: bool) -> ClaimHandle:
        """Checkpoint display state without changing the claim's ownership or lifecycle."""
        if handle.claim.merge_conflict == conflict:
            return handle
        repair = handle.claim.conflict_repair
        if repair is not None and not conflict:
            repair = replace(repair, attempts=0)  # resolved: the next conflict is a new one
        return self._write(
            handle, handle.claim.replace(merge_conflict=conflict, conflict_repair=repair)
        )

    def begin_repair(self, handle: ClaimHandle, head: str, base: str, anew: bool) -> ClaimHandle:
        """Record the attempt to resolve the conflict of ``head`` with ``base`` before it starts,
        so it is made once (F16.13). ``anew``: a person spoke, and the count starts over."""
        last = handle.claim.conflict_repair
        attempts = 1 if anew or last is None else last.attempts + 1
        return self._write(
            handle,
            handle.claim.replace(
                merge_conflict=True, conflict_repair=ConflictRepair(head, base, attempts)
            ),
        )

    def set_repairs(self, handle: ClaimHandle, repairs: int) -> ClaimHandle:
        """Remember how many repair rounds the pull request had, beyond this run (F7.9)."""
        if handle.claim.repairs == repairs:
            return handle
        return self._write(handle, handle.claim.replace(repairs=repairs))

    def pause(self, handle: ClaimHandle, until: datetime | None, reason: str = "") -> ClaimHandle:
        now = self.clock.now()
        paused = self.policy.renewed(
            handle.claim,
            now,
            state=ClaimState.PAUSED,
            paused_until=until,
            wait_reason=reason,
            takeovers=0,
        )
        return self._write(handle, paused)

    def resume(self, handle: ClaimHandle) -> ClaimHandle:
        now = self.clock.now()
        working = self.policy.renewed(
            handle.claim, now, state=ClaimState.WORKING, paused_until=None, wait_reason=""
        )
        return self._write(handle, working)

    def record_run(self, issue: int, entry: RunEntry, attempts: int = 5) -> None:
        """Append a finished run to the issue's claim, whoever holds it now (fleet history).

        A compare-and-swap like every claim write, retried when somebody wrote in between; a run
        already recorded is not recorded twice.
        """
        self.record_runs(issue, (entry,), attempts)

    def record_runs(self, issue: int, entries: tuple[RunEntry, ...], attempts: int = 5) -> None:
        """Append work and enrich old evidence in one compare-and-swap per issue."""
        self.before_write()
        for _ in range(attempts):
            current = self.store.read(issue)
            if current is None:
                return
            runs = list(current.claim.runs)
            positions = {run.key: index for index, run in enumerate(runs)}
            for entry in entries:
                index = positions.get(entry.key)
                if index is not None:
                    old = runs[index]
                    if old.active is None and entry.active is not None:
                        runs[index] = replace(old, active=entry.active)
                elif entry.active is not False:
                    positions[entry.key] = len(runs)
                    runs.append(entry)
            if tuple(runs) == current.claim.runs:
                return
            try:
                self.before_write()
                self.store.replace(current.version, current.claim.replace(runs=tuple(runs)))
                return
            except ClaimConflict:
                continue
        raise ClaimLost(f"issue {issue}: the run could not be recorded in the claim")

    def move(self, handle: ClaimHandle, holder: Holder, model: str | None = None) -> ClaimHandle:
        """Hand the claim to another worker in one compare-and-swap (local hand-off)."""
        wears = handle.claim.model if model is None else model
        taken = self.policy.taken_over(handle.claim, holder, self.clock.now(), model=wears)
        return self._write(handle, taken)

    def release(
        self,
        handle: ClaimHandle,
        step: str | None = None,
        consumed: int | None = None,
        *,
        review: int | None = None,
        head: str | None = None,
        wait_for: int | None = None,
    ) -> ClaimHandle:
        """Free the issue at once. ``step`` says what it waits for (e.g. ``needs-input``), and
        ``wait_for`` which pull request has to be closed first (F4.7)."""
        return self._finish(handle, ClaimState.RELEASED, step, consumed, review, head, wait_for)

    def complete(
        self,
        handle: ClaimHandle,
        consumed: int | None = None,
        *,
        review: int | None = None,
        head: str | None = None,
    ) -> ClaimHandle:
        return self._finish(handle, ClaimState.DONE, "done", consumed, review, head)

    def _finish(
        self,
        handle: ClaimHandle,
        state: ClaimState,
        step: str | None,
        consumed: int | None,
        review: int | None = None,
        head: str | None = None,
        wait_for: int | None = None,
    ) -> ClaimHandle:
        """``consumed`` advances consumedThrough in the same write that ends the run (F11.7), and
        so do a pull request's newest review and its head (F16.2).

        A run that ends is progress, so the count of takeovers without progress restarts.
        """
        claim = handle.claim
        through = claim.consumed_through
        if consumed is not None and (through.comment is None or consumed > through.comment):
            through = replace(through, comment=consumed)
        if review is not None and (through.review is None or review > through.review):
            through = replace(through, review=review)
        if head is not None:
            through = replace(through, head=head)
        finished = claim.replace(
            state=state,
            step=step or claim.step,
            renewed_at=self.clock.now(),
            paused_until=None,
            wait_for=wait_for,
            consumed_through=through,
            takeovers=0,
            bundle=None if state is ClaimState.DONE else claim.bundle,
        )
        return self._write(handle, finished)

    def _write(self, handle: ClaimHandle, claim: Claim) -> ClaimHandle:
        self.before_write()
        try:
            return ClaimHandle(self.store.replace(handle.version, claim), claim)
        except ClaimConflict as conflict:
            raise ClaimLost(f"issue {claim.issue}: {conflict}") from conflict
