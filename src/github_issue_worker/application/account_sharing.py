"""Managers on one account share its number of workers through their presence (F13.11).

There is no lock across managers, so a start is announced before it happens: the manager publishes
the run it wants to start and then reads the others. Of two managers that do so at the same time,
at least the second one to publish sees the first, so together they never start too many. When both
see each other, both step back and try again on their next pass.

That works only between managers that know of each other. One that comes online therefore starts
nothing on a shared account until each other manager on it has renewed its presence, and so has
read the newcomer's.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from github_issue_worker.domain.presence import (
    RENEW_EVERY,
    AccountPresence,
    Presence,
    account_key,
)
from github_issue_worker.ports.claims import ClaimStoreError
from github_issue_worker.ports.clock import Clock
from github_issue_worker.ports.presence import PresenceStore

log = logging.getLogger(__name__)

_IN_FLIGHT = timedelta(minutes=1)
"""A presence is stamped before it is pushed; one renewed this soon after a newcomer's first may
have been followed by a read that came too early."""


@dataclass
class _Seat:
    """This manager's presence in one repository, and the others it sees there."""

    store: PresenceStore
    published: Presence | None = None
    read_at: datetime | None = None
    others: tuple[Presence, ...] = ()
    failing: bool = False


@dataclass
class AccountSharing:
    manager_id: str
    own: Callable[[], Mapping[str, AccountPresence]]
    """This manager's accounts by name, as they are now."""
    clock: Clock
    _seats: dict[str, _Seat] = field(default_factory=dict, init=False)
    _wanted: bool = field(default=False, init=False)
    """An issue waits for a worker other managers may have given back since the last look."""

    def refresh(self, stores: Mapping[str, PresenceStore]) -> None:
        """Renew this manager's presence in each repository and read the others'.

        Every quarter of an hour, at once when something changed, and every time while an issue
        waits for a shared worker.
        """
        self._seats = {name: self._seats.get(name) or _Seat(s) for name, s in stores.items()}
        accounts = self._accounts()
        wanted, self._wanted = self._wanted, False
        for name, seat in self._seats.items():
            with _Reported(name, seat):
                self._sync(seat, accounts, wanted)

    def others(self, account: str) -> tuple[AccountPresence, ...]:
        """The account on every other manager that is online."""
        key = account_key(account)
        return tuple(presence.accounts[key] for presence in self._peers(key).values())

    def room(self, account: str, total: int) -> int:
        """How many of the account's ``total`` workers are left for this manager."""
        elsewhere = self._elsewhere(account)
        self._wanted = self._wanted or elsewhere > 0
        return max(0, total - elsewhere)

    def reserve(self, account: str, total: Callable[[], int]) -> bool:
        """Whether one more worker may start now; if so the others already know of it."""
        key = account_key(account)
        accounts = self._accounts()
        running = accounts.get(key, AccountPresence()).running
        if running >= self.room(account, total()):
            return False
        peers = self._peers(key)
        if not peers:
            return True
        self._wanted = True
        if not all(self._knows_me(manager) for manager in peers):
            return False
        shared = {
            name: seat
            for name, seat in self._seats.items()
            if any(other.manager in peers for other in seat.others)
        }
        mine = accounts.get(key, AccountPresence())
        announced = {**accounts, key: replace(mine, running=running + 1)}
        reached = True
        for name, seat in shared.items():
            with _Reported(name, seat) as call:
                self._publish(seat, announced)
                self._read(seat)
            reached = reached and call.succeeded
        if reached and running < self.room(account, total()):
            return True
        for name, seat in shared.items():
            with _Reported(name, seat):
                self._publish(seat, accounts)
        return False

    def _accounts(self) -> dict[str, AccountPresence]:
        return {account_key(name): account for name, account in self.own().items()}

    def _elsewhere(self, account: str) -> int:
        return sum(other.running for other in self.others(account))

    def _peers(self, key: str) -> dict[str, Presence]:
        """The latest presence of each other online manager with the account ``key``."""
        now = self.clock.now()
        latest: dict[str, Presence] = {}
        for seat in self._seats.values():
            for other in seat.others:
                known = latest.get(other.manager)
                if known is None or other.renewed_at > known.renewed_at:
                    latest[other.manager] = other
        return {m: p for m, p in latest.items() if key in p.accounts and p.online(now)}

    def _knows_me(self, manager: str) -> bool:
        return any(
            seat.published is not None
            and other.manager == manager
            and other.renewed_at > seat.published.since + _IN_FLIGHT
            for seat in self._seats.values()
            for other in seat.others
        )

    def _sync(self, seat: _Seat, accounts: Mapping[str, AccountPresence], wanted: bool) -> None:
        now = self.clock.now()
        if seat.published is not None and not seat.published.online(now):
            seat.published = None  # the others count this manager as gone, so it comes back anew
        last = seat.published
        if last is None or now - last.renewed_at >= RENEW_EVERY or last.accounts != accounts:
            self._publish(seat, accounts)
        if (
            last is None
            or seat.read_at is None
            or now - seat.read_at >= RENEW_EVERY
            or (wanted and seat.others)
        ):
            self._read(seat)

    def _publish(self, seat: _Seat, accounts: Mapping[str, AccountPresence]) -> None:
        since = seat.published.since if seat.published else self._online_since(seat)
        presence = Presence(self.manager_id, since, self.clock.now(), dict(accounts))
        seat.store.write(presence)
        seat.published = presence

    def _online_since(self, seat: _Seat) -> datetime:
        """A restart within the hour is no gap: the others still count this manager."""
        now = self.clock.now()
        for presence in seat.store.read():
            if presence.manager == self.manager_id and presence.online(now):
                return presence.since
        return now

    def _read(self, seat: _Seat) -> None:
        now = self.clock.now()
        seat.others = tuple(p for p in seat.store.read() if p.manager != self.manager_id)
        seat.read_at = now


class _Reported:
    """Swallows a failed exchange, so it never stops the manager's pass, and logs it once until
    the repository answers again."""

    def __init__(self, repository: str, seat: _Seat) -> None:
        self._repository = repository
        self._seat = seat
        self.succeeded = False

    def __enter__(self) -> _Reported:
        return self

    def __exit__(self, kind: object, error: BaseException | None, trace: object) -> bool:
        self.succeeded = error is None
        if error is None:
            self._seat.failing = False
            return False
        if not isinstance(error, Exception):
            return False
        if not self._seat.failing:
            known = isinstance(error, ClaimStoreError)
            log.warning(
                "%s: presence not exchanged: %s",
                self._repository,
                error,
                exc_info=None if known else error,
            )
        self._seat.failing = True
        return True
