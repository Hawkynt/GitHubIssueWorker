"""Machine-local manager ownership, independent of configuration replacement (F3.6).

OS locks, rather than PID liveness checks, release ownership on process death. A short publication
lock serializes acquisition and PID writes so a concurrent loser cannot read a partial/stale PID.
Neither file is unlinked: an already-open contender must always lock the same inode.
"""

from __future__ import annotations

import errno
import hashlib
import os
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import BinaryIO


class ManagerLockError(Exception):
    """Ownership could not be established safely."""


class AlreadyRunning(ManagerLockError):
    """A manager already owns this configuration."""

    def __init__(self, configuration: Path, pid: int) -> None:
        self.pid = pid
        super().__init__(f"{configuration}: manager already running with PID {pid}")


def _try_lock(stream: BinaryIO) -> bool:
    stream.seek(0)
    try:
        if sys.platform == "win32":
            import msvcrt

            # Lock only the sentinel byte. Other handles must still be able to read the PID.
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        if error.errno in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
            return False
        raise
    return True


def configuration_identity(configuration: Path) -> str:
    """The canonical file path as a stable key: aliases and symlinks yield the same one."""
    canonical = os.path.normcase(str(configuration.resolve()))
    return hashlib.sha256(os.fsencode(canonical)).hexdigest()


def _open_files(
    files: ExitStack, configuration: Path, directory: Path | None
) -> tuple[BinaryIO, BinaryIO]:
    """The publication file, locked, and the owner file, not yet: until the first is closed
    nobody else acquires, publishes or probes."""
    key = configuration_identity(configuration)
    directory = directory or Path(tempfile.gettempdir()) / "GitHubIssueWorker-locks"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    publication = files.enter_context((directory / f"{key}.guard").open("a+b"))
    deadline = time.monotonic() + 2
    while not _try_lock(publication):
        if time.monotonic() >= deadline:
            raise ManagerLockError(f"{configuration}: timed out publishing manager lock")
        time.sleep(0.01)
    return publication, files.enter_context((directory / f"{key}.lock").open("a+b"))


def _owner_pid(owner: BinaryIO) -> int:
    owner.seek(1)
    pid = int(owner.read().decode("ascii").strip())
    if pid <= 0:
        raise ValueError("invalid owner PID")
    return pid


def manager_pid(configuration: Path, directory: Path | None = None) -> int | None:
    """The PID of the manager that owns this configuration, or None, without becoming its owner:
    a manager starting meanwhile waits for the answer instead of being refused."""
    with ExitStack() as files:
        try:
            _, owner = _open_files(files, configuration, directory)
            return None if _try_lock(owner) else _owner_pid(owner)
        except (OSError, ValueError) as error:
            raise ManagerLockError(f"{configuration}: cannot read manager lock: {error}") from error


@contextmanager
def manager_lock(configuration: Path, directory: Path | None = None) -> Iterator[Path]:
    """Acquire exclusive ownership or report the existing PID; fail closed on I/O errors.

    The lock files live in the machine's temporary directory unless ``directory`` says otherwise.
    """
    with ExitStack() as files:
        try:
            target = configuration.resolve()
            publication, owner = _open_files(files, target, directory)
            if not _try_lock(owner):
                raise AlreadyRunning(configuration, _owner_pid(owner))
            # Do not use append writes: the PID must replace stale metadata. Byte zero is the
            # Windows lock sentinel; keeping metadata after it allows reads by contenders.
            owner.seek(0)
            owner.truncate(0)
            owner.write(b"\0" + str(os.getpid()).encode("ascii") + b"\n")
            owner.flush()
            publication.close()
        except (OSError, ValueError) as error:
            raise ManagerLockError(
                f"{configuration}: cannot acquire manager lock: {error}"
            ) from error
        yield target
