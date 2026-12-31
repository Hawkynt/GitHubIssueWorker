"""Claims: which worker works an issue, and the rules for when somebody else may take it.

A claim is valid for ``validity`` after its last renewal. Another worker may take it over only once
``validity + grace`` has passed without a renewal, so a holder returning right at the edge of its
validity is never raced. Released and done claims are free at once.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

from github_issue_worker.domain.bundle import Bundle


class ClaimState(StrEnum):
    """Lifecycle of a claim. Only ``working`` and ``paused`` hold the issue."""

    WORKING = "working"
    PAUSED = "paused"
    RELEASED = "released"
    DONE = "done"

    @property
    def holds(self) -> bool:
        return self in (ClaimState.WORKING, ClaimState.PAUSED)


@dataclass(frozen=True, slots=True)
class Holder:
    """A worker of a manager: the only kind of party that can hold a claim."""

    manager: str
    worker: str

    def __str__(self) -> str:
        return f"{self.manager}/{self.worker}"


@dataclass(frozen=True, slots=True)
class ConsumedThrough:
    """The newest comment and review already handled by a completed run."""

    comment: int | None = None
    review: int | None = None
    """A pull request's newest review or review comment the run saw (F16.2)."""
    head: str | None = None
    """The pull request's head commit the run left; a later head whose checks fail wakes it."""


def _timestamp(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_timestamp(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class RunEntry:
    """One finished run on the issue, kept in the claim so every manager reads the same history."""

    manager: str
    worker: str
    agent: str
    model: str
    kind: str
    verdict: str
    started: datetime
    finished: datetime
    active: bool | None = None
    models: tuple[str, ...] = ()
    issues: tuple[int, ...] = ()
    """All issues a bundle's run worked, its leader first; empty for an issue worked alone. They
    share the run's time and cost (F4.11)."""
    cost_usd: float | None = None
    """What the whole run cost, None when its agent does not say."""

    def to_json(self) -> dict[str, Any]:
        return {
            "manager": self.manager,
            "worker": self.worker,
            "agent": self.agent,
            "model": self.model,
            "kind": self.kind,
            "verdict": self.verdict,
            "started": _timestamp(self.started),
            "finished": _timestamp(self.finished),
            **({"active": self.active} if self.active is not None else {}),
            **({"models": list(self.models)} if self.models else {}),
            **({"issues": list(self.issues)} if self.issues else {}),
            **({"costUsd": self.cost_usd} if self.cost_usd is not None else {}),
        }

    @staticmethod
    def from_json(data: dict[str, Any]) -> RunEntry:
        cost = data.get("costUsd")
        return RunEntry(
            manager=str(data["manager"]),
            worker=str(data["worker"]),
            agent=str(data.get("agent", "")),
            model=str(data.get("model", "")),
            kind=str(data.get("kind", "")),
            verdict=str(data["verdict"]),
            started=_parse_timestamp(data["started"]),
            finished=_parse_timestamp(data["finished"]),
            active=data.get("active") if isinstance(data.get("active"), bool) else None,
            models=tuple(str(model) for model in data.get("models") or ()),
            issues=tuple(int(number) for number in data.get("issues") or ()),
            cost_usd=float(cost) if isinstance(cost, int | float) else None,
        )

    @property
    def key(self) -> tuple[str, str, datetime]:
        """Which run this is: claims store times to the second, local history finer."""
        return (self.manager, self.worker, self.started.replace(microsecond=0))


@dataclass(frozen=True, slots=True)
class ConflictRepair:
    """The last attempt to resolve a pull request's conflicts with its base (F16.13)."""

    head: str
    base: str
    attempts: int = 0
    """Attempts in a row that left it conflicting; 0 once it could be merged again."""


@dataclass(frozen=True, slots=True)
class Claim:
    """The content of ``refs/ghiw/claims/<issue>``."""

    issue: int
    holder: Holder
    generation: int
    state: ClaimState
    step: str
    claimed_at: datetime
    renewed_at: datetime
    expires_at: datetime
    branch: str
    paused_until: datetime | None = None
    consumed_through: ConsumedThrough = ConsumedThrough()
    takeovers: int = 0
    merge_conflict: bool = False
    conflict_repair: ConflictRepair | None = None
    wait_for: int | None = None
    """The open pull request a released issue waits for before it is started (F4.7)."""
    wait_reason: str = ""
    model: str = ""
    """The model the holder runs, normalised, so other managers can show it."""
    runs: tuple[RunEntry, ...] = ()
    """Every finished run on the issue, by any manager, oldest first."""
    repairs: int = 0
    """Repair rounds since the last trusted input, across the runs of a pull request that waits
    at the merge train in between (F7.9)."""
    bundle: Bundle | None = None
    """The issues worked together with this one (F4.8)."""

    @property
    def leader(self) -> int | None:
        """The issue whose claim decides over this one, when another leads its bundle."""
        return self.bundle.id if self.bundle and self.bundle.id != self.issue else None

    @property
    def companions(self) -> tuple[int, ...]:
        """The issues that are worked with this one, when it leads a bundle."""
        return self.bundle.issues if self.bundle and self.leader is None else ()

    def replace(self, **changes: Any) -> Claim:
        return dataclasses.replace(self, **changes)

    def to_json(self) -> dict[str, Any]:
        return {
            **({"mergeConflict": True} if self.merge_conflict else {}),
            **(
                {"conflictRepair": dataclasses.asdict(self.conflict_repair)}
                if self.conflict_repair
                else {}
            ),
            **({"waitFor": self.wait_for} if self.wait_for else {}),
            **({"waitReason": self.wait_reason} if self.wait_reason else {}),
            **({"model": self.model} if self.model else {}),
            **({"repairs": self.repairs} if self.repairs else {}),
            **({"bundle": self.bundle.to_json()} if self.bundle else {}),
            **({"runs": [run.to_json() for run in self.runs]} if self.runs else {}),
            "issue": self.issue,
            "holder": {"manager": self.holder.manager, "worker": self.holder.worker},
            "generation": self.generation,
            "state": self.state.value,
            "step": self.step,
            "claimedAt": _timestamp(self.claimed_at),
            "renewedAt": _timestamp(self.renewed_at),
            "expiresAt": _timestamp(self.expires_at),
            "pausedUntil": _timestamp(self.paused_until) if self.paused_until else None,
            "consumedThrough": {
                "comment": self.consumed_through.comment,
                "review": self.consumed_through.review,
                "head": self.consumed_through.head,
            },
            "takeovers": self.takeovers,
            "branch": self.branch,
        }

    @staticmethod
    def from_json(data: dict[str, Any]) -> Claim:
        paused_until = data.get("pausedUntil")
        consumed = data.get("consumedThrough") or {}
        repair = data.get("conflictRepair")
        return Claim(
            merge_conflict=data.get("mergeConflict", False),
            conflict_repair=ConflictRepair(
                head=str(repair.get("head", "")),
                base=str(repair.get("base", "")),
                attempts=int(repair.get("attempts", 0)),
            )
            if repair
            else None,
            wait_for=data.get("waitFor"),
            wait_reason=data.get("waitReason", ""),
            model=str(data.get("model", "")),
            repairs=int(data.get("repairs", 0)),
            bundle=Bundle.from_json(data["bundle"]) if data.get("bundle") else None,
            runs=tuple(RunEntry.from_json(run) for run in data.get("runs") or ()),
            issue=int(data["issue"]),
            holder=Holder(manager=data["holder"]["manager"], worker=data["holder"]["worker"]),
            generation=int(data["generation"]),
            state=ClaimState(data["state"]),
            step=data["step"],
            claimed_at=_parse_timestamp(data["claimedAt"]),
            renewed_at=_parse_timestamp(data["renewedAt"]),
            expires_at=_parse_timestamp(data["expiresAt"]),
            paused_until=_parse_timestamp(paused_until) if paused_until else None,
            consumed_through=ConsumedThrough(
                comment=consumed.get("comment"),
                review=consumed.get("review"),
                head=consumed.get("head"),
            ),
            takeovers=int(data.get("takeovers", 0)),
            branch=data["branch"],
        )


@dataclass(frozen=True, slots=True)
class ClaimPolicy:
    """The timing rules of claims (F11.3) and how many takeovers an issue survives (F11.12)."""

    validity: timedelta
    grace: timedelta
    max_takeovers: int = 3

    def new_claim(
        self, issue: int, holder: Holder, now: datetime, branch: str, model: str = ""
    ) -> Claim:
        return Claim(
            model=model,
            issue=issue,
            holder=holder,
            generation=1,
            state=ClaimState.WORKING,
            step="triage",
            claimed_at=now,
            renewed_at=now,
            expires_at=now + self.validity,
            branch=branch,
        )

    def is_abandoned(self, claim: Claim, now: datetime) -> bool:
        """A held claim nobody renewed for validity plus grace."""
        return claim.state.holds and now >= claim.renewed_at + self.validity + self.grace

    def may_claim(self, claim: Claim | None, now: datetime) -> bool:
        """Whether a worker other than the holder may claim the issue now."""
        return claim is None or not claim.state.holds or self.is_abandoned(claim, now)

    def stalled(self, claim: Claim, now: datetime) -> bool:
        """An abandoned claim already taken over ``max_takeovers`` times without progress."""
        return self.is_abandoned(claim, now) and claim.takeovers >= self.max_takeovers

    def given_up(self, claim: Claim, now: datetime) -> Claim:
        """The stalled claim, released to wait at ``failed`` for a trusted comment."""
        return claim.replace(
            state=ClaimState.RELEASED,
            step="failed",
            renewed_at=now,
            paused_until=None,
            wait_reason="",
            takeovers=0,
        )

    def renewed(self, claim: Claim, now: datetime, **changes: Any) -> Claim:
        return claim.replace(renewed_at=now, expires_at=now + self.validity, **changes)

    def taken_over(self, claim: Claim, holder: Holder, now: datetime, model: str = "") -> Claim:
        """The claim after ``holder`` takes it, keeping the issue's branch, consumed events and
        finished runs, and wearing the new holder's model."""
        return claim.replace(
            holder=holder,
            model=model,
            generation=claim.generation + 1,
            state=ClaimState.WORKING,
            claimed_at=now,
            renewed_at=now,
            expires_at=now + self.validity,
            paused_until=None,
            wait_for=None,
            wait_reason="",
            takeovers=claim.takeovers + (1 if self.is_abandoned(claim, now) else 0),
        )


def takeover_evidence(claim: Claim, max_takeovers: int) -> str:
    """Why a stalled issue was given up: what the comment marking it failed reports."""
    lines = [
        f"I gave up on this issue: {claim.takeovers} takeovers without progress "
        f"(maxTakeovers is {max_takeovers}), and its holder was lost again.",
        "",
        f"- step reached: `{claim.step}`",
        f"- last holder: {claim.holder}, last renewed {_timestamp(claim.renewed_at)}",
        f"- claim generation: {claim.generation}",
    ]
    if claim.runs:
        lines += ["", "Finished runs:"]
        lines += [
            f"- {_timestamp(run.started)} {run.manager}/{run.worker} ({run.kind}): {run.verdict}"
            for run in claim.runs
        ]
    lines += ["", "Comment here and the work starts again."]
    return "\n".join(lines)


@dataclass(frozen=True, slots=True)
class ClaimChange:
    """One row of a claim's history (F14.6): a version, or a run of renewals folded into one."""

    at: datetime
    """When the version was written; for folded renewals, the newest of them."""
    holder: Holder
    generation: int
    state: ClaimState
    step: str
    what: str
    """What this version changed, in words: ``claimed``, ``taken over``, ``step``, ``paused``, …"""
    renewals: int = 0
    """How many consecutive renew-only versions this row stands for; 0 for any other change."""


_LEASE = frozenset({"renewed_at", "expires_at"})


def _changed(before: Claim, after: Claim) -> set[str]:
    return {
        name
        for name in (field.name for field in dataclasses.fields(Claim))
        if getattr(before, name) != getattr(after, name)
    }


def _what(before: Claim | None, after: Claim) -> str:
    if before is None:
        return "claimed"
    if after.generation > before.generation:
        return "taken over" if after.holder != before.holder else "claimed again"
    if after.state != before.state:
        if before.state is ClaimState.PAUSED and after.state is ClaimState.WORKING:
            return "resumed"
        return after.state.value
    changed = _changed(before, after)
    if "step" in changed:
        return "step"
    if "runs" in changed:
        return "run recorded"
    if "merge_conflict" in changed:
        return "merge conflict" if after.merge_conflict else "merge conflict resolved"
    if "bundle" in changed:
        return "bundle"
    return "renewed" if changed <= _LEASE else "changed"


def claim_history(versions: Sequence[Claim], complete: bool = True) -> list[ClaimChange]:
    """The rows of a claim's history, newest first, from its versions oldest first.

    A claim is renewed every few minutes for as long as it is held, so consecutive versions that
    only moved the lease become one row that counts them. When ``versions`` are only the newest
    part of the history (not ``complete``), the oldest one serves as the baseline of the next and
    gets no row of its own: what it changed is not known.
    """
    rows: list[ClaimChange] = []
    before: Claim | None = None
    if not complete and versions:
        before, versions = versions[0], versions[1:]
    for claim in versions:
        what = _what(before, claim)
        before = claim
        if what == "renewed" and rows and rows[-1].what == "renewed":
            rows[-1] = dataclasses.replace(
                rows[-1], at=claim.renewed_at, renewals=rows[-1].renewals + 1
            )
            continue
        rows.append(
            ClaimChange(
                at=claim.renewed_at,
                holder=claim.holder,
                generation=claim.generation,
                state=claim.state,
                step=claim.step,
                what=what,
                renewals=1 if what == "renewed" else 0,
            )
        )
    return rows[::-1]
