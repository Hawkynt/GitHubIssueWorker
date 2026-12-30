"""Presence stored as hidden git refs, one per manager (F11.10).

``refs/ghiw/managers/<manager>`` points at a commit without parents whose tree holds
``presence.json``. Only that manager writes it, so unlike a claim it needs no compare-and-swap.
"""

from __future__ import annotations

import logging

from github_issue_worker.adapters.git_refs import HiddenRefs
from github_issue_worker.domain.presence import Presence
from github_issue_worker.ports.claims import ClaimStoreError

log = logging.getLogger(__name__)

_MANAGERS = "refs/ghiw/managers"
_SEEN = "refs/ghiw-seen/managers"
_FILE = "presence.json"


class GitPresenceStore(HiddenRefs):
    """A `PresenceStore` over a local clone of the watched repository and its remote."""

    def read(self) -> list[Presence]:
        self._run(
            "fetch",
            "--quiet",
            "--no-tags",
            "--prune",
            self._remote,
            f"+{_MANAGERS}/*:{_SEEN}/*",
        )
        commits = self._run("for-each-ref", "--format=%(objectname)", f"{_SEEN}/").stdout.split()
        if not commits:
            return []
        found: list[Presence] = []
        for commit in commits:
            # One by one: a ref somebody else's version filled must not hide the others.
            listed = self._run("cat-file", "--batch", stdin=f"{commit}:{_FILE}\n").stdout
            try:
                found.extend(Presence.from_json(data) for data in self._documents(listed))
            except (AttributeError, KeyError, TypeError, ValueError):
                log.debug("unreadable presence %s", commit)
        return found

    def write(self, presence: Presence) -> None:
        commit = self._commit_file(
            _FILE,
            presence.to_json(),
            message=f"presence of {presence.manager}",
            author=presence.manager,
            manager=presence.manager,
        )
        pushed = self._run(
            "push",
            "--quiet",
            self._push_url,
            f"+{commit}:{_MANAGERS}/{presence.manager}",
            check=False,
        )
        if pushed.returncode != 0:
            raise ClaimStoreError(f"writing the presence: {pushed.stderr.strip()}")
