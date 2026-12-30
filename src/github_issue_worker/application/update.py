"""Updating the worker itself: drain, install, start, and the way back (F10.12).

Everything that can fail without touching the installation comes first, while the manager still
runs. From the drain on, every path ends with a manager started again.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from github_issue_worker.domain.nightly import Nightly


class UpdateError(Exception):
    """A step of the update failed."""


class Outcome(StrEnum):
    CURRENT = "current"
    UPDATED = "updated"
    WENT_BACK = "went-back"


class Installer(Protocol):
    def check(self) -> None:
        """Raise `UpdateError` when this installation cannot be replaced."""
        ...

    def fetch(self, nightly: Nightly) -> Path: ...

    def is_installed(self, wheel: Path) -> bool: ...

    def keep(self) -> None:
        """Keep what is installed now, for `restore`."""
        ...

    def install(self, wheel: Path) -> None: ...

    def restore(self) -> None: ...


class ManagerControl(Protocol):
    def running(self) -> bool: ...

    def held_down(self) -> AbstractContextManager[None]:
        """Drain the running manager; while this is open no other one can start."""
        ...

    def start(self) -> bool:
        """Start a manager and wait until it is up; False when it does not come up."""
        ...

    def stop(self) -> None:
        """End what `start` started."""
        ...


class Update:
    def __init__(
        self, installer: Installer, manager: ManagerControl, say: Callable[[str], None]
    ) -> None:
        self._installer = installer
        self._manager = manager
        self._say = say

    def run(self, nightly: Nightly) -> Outcome:
        self._installer.check()
        wheel = self._installer.fetch(nightly)
        if self._installer.is_installed(wheel):
            self._say(f"{nightly.tag} is installed already")
            if not self._manager.running() and not self._manager.start():
                raise UpdateError(f"the manager of {nightly.tag} does not come up; see its log")
            return Outcome.CURRENT

        self._installer.keep()
        outcome = Outcome.UPDATED
        with self._manager.held_down():
            self._say(f"installing {nightly.tag}")
            try:
                self._installer.install(wheel)
            except (UpdateError, KeyboardInterrupt) as error:
                self._say(f"{nightly.tag} was not installed: {str(error) or 'interrupted'}")
                self._go_back()
                outcome = Outcome.WENT_BACK
        if self._manager.start():
            return outcome

        if outcome is Outcome.UPDATED:
            self._say(f"{nightly.tag} does not come up")
            self._manager.stop()
            with self._manager.held_down():
                self._go_back()
            if self._manager.start():
                return Outcome.WENT_BACK
        raise UpdateError("the manager does not come up with the version before either")

    def _go_back(self) -> None:
        self._say("going back to the version before")
        try:
            self._installer.restore()
        except UpdateError as error:
            # Started all the same: a failed installation often leaves the old files in place.
            self._say(f"the version before could not be installed: {error}")
