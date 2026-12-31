"""An agent's login that ends soon, announced while there is time to sign in again (F12.14)."""

from __future__ import annotations

from datetime import datetime, timedelta

ANNOUNCED_BEFORE = timedelta(days=7)


def ends_soon(ends_at: datetime, now: datetime) -> bool:
    return ends_at - now <= ANNOUNCED_BEFORE
