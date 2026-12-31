"""Where managers publish their presence in one watched repository (F11.10)."""

from __future__ import annotations

from typing import Protocol

from github_issue_worker.domain.presence import Presence


class PresenceStore(Protocol):
    """Raises `ClaimStoreError` when the repository cannot be reached."""

    def read(self) -> list[Presence]:
        """Every manager's presence, the reader's own and stale ones included."""
        ...

    def write(self, presence: Presence) -> None:
        """Replace the presence of ``presence.manager``, whose only writer is that manager."""
        ...
