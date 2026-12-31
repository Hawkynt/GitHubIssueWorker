"""What a manager tells the others about itself (F11.10): its accounts and how many workers run.

Presence never decides who holds an issue, only the claim does.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any

from github_issue_worker.domain.quota import QuotaReading

RENEW_EVERY = timedelta(minutes=15)
OFFLINE_AFTER = timedelta(hours=1)


def account_key(account: str) -> str:
    """How presence names an account: a proposed account name holds the login's e-mail address,
    and everybody who can read the repository can read its refs."""
    return sha256(account.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True, slots=True)
class AccountPresence:
    """One account on one manager."""

    running: int = 0
    """Its workers on this manager that are on an issue."""
    maximum: int | None = None
    """``workers.max``; ``None`` when this manager does not pace the account."""
    workers: int | None = None
    """How many workers the account may run at once, on all managers together."""
    reading: QuotaReading | None = None
    """The latest reading of the weekly quota, on which ``workers`` was decided."""


@dataclass(frozen=True, slots=True)
class Presence:
    manager: str
    since: datetime
    """Since when the manager is online without a gap."""
    renewed_at: datetime
    accounts: Mapping[str, AccountPresence] = field(default_factory=dict)
    """By `account_key`."""

    def online(self, now: datetime) -> bool:
        return abs(now - self.renewed_at) < OFFLINE_AFTER

    def to_json(self) -> dict[str, Any]:
        return {
            "manager": self.manager,
            "since": _stamp(self.since),
            "renewedAt": _stamp(self.renewed_at),
            "accounts": {key: _account_json(value) for key, value in self.accounts.items()},
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Presence:
        """Raises `KeyError`, `TypeError`, `ValueError` or `AttributeError` for anything else."""
        return cls(
            str(data["manager"]),
            _time(data["since"]),
            _time(data["renewedAt"]),
            {str(key): _account(value) for key, value in data["accounts"].items()},
        )


def _stamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError(f"a time without a zone: {value}")
    return parsed.astimezone(UTC)


def _account_json(account: AccountPresence) -> dict[str, Any]:
    data: dict[str, Any] = {"running": account.running}
    if account.maximum is not None:
        data["max"] = account.maximum
    if account.workers is not None:
        data["workers"] = account.workers
    if account.reading is not None:
        data["reading"] = {
            "at": _stamp(account.reading.at),
            "used": account.reading.used,
            "resetsAt": _stamp(account.reading.resets_at),
        }
    return data


def _account(data: Mapping[str, Any]) -> AccountPresence:
    maximum, workers = data.get("max"), data.get("workers")
    reading = data.get("reading")
    return AccountPresence(
        running=max(0, int(data["running"])),
        maximum=None if maximum is None else max(1, int(maximum)),
        workers=None if workers is None else int(workers),
        reading=QuotaReading(
            _time(reading["at"]), float(reading["used"]), _time(reading["resetsAt"])
        )
        if reading
        else None,
    )
