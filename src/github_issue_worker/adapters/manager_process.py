"""The manager of a configuration as a process: held down, started and watched coming up (F10.12).

It is up once it owns the configuration's lock and has published its control channel, which it does
after its configuration, its GitHub login and its workspace proved good, and still runs a while
later.
"""

from __future__ import annotations

import signal
import subprocess
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, contextmanager
from pathlib import Path

from github_issue_worker.adapters.manager_lock import (
    AlreadyRunning,
    ManagerLockError,
    manager_lock,
    manager_pid,
)
from github_issue_worker.adapters.service import Service, ServiceError
from github_issue_worker.application.update import UpdateError


class DrainInterrupted(Exception):
    """The user no longer waits for the manager to finish."""


class ManagerProcess:
    def __init__(
        self,
        configuration: Path,
        control: Path,
        drain: Callable[[], int],
        command: Sequence[str],
        service: Service | None,
        say: Callable[[str], None],
        *,
        locks: Path | None = None,
        up_within: float = 120,
        up_for: float = 30,
        gone_within: float = 150,
        poll: float = 0.5,
    ) -> None:
        self._configuration = configuration
        self._descriptor = control / "control.json"
        self._drain = drain
        self._command = list(command)
        self._service = service
        """The installed service; without one the manager runs as a child, in this terminal."""
        self._say = say
        self._locks = locks
        self._up_within = up_within
        self._up_for = up_for
        self._gone_within = gone_within
        self._poll = poll
        self._child: subprocess.Popen[bytes] | None = None
        self._interrupted = False

    def running(self) -> bool:
        return self._pid() is not None

    @contextmanager
    def held_down(self) -> Iterator[None]:
        """Owns the lock meanwhile: the Windows task starts a manager again within five minutes."""
        with ExitStack() as held:
            while True:
                if self.running() and self._drain() != 0:
                    raise DrainInterrupted
                try:
                    held.enter_context(manager_lock(self._configuration, self._locks))
                    break
                except AlreadyRunning:
                    continue  # started in between
            yield

    def start(self) -> bool:
        before = self._published()
        try:
            if self._service is not None:
                self._service.start()
            else:
                self._start_child()
        except (ServiceError, OSError) as error:
            self._say(f"not started: {error}")
            return False

        deadline = time.monotonic() + self._up_within
        while time.monotonic() < deadline and not self._interrupted:
            pid = self._pid()
            if pid is not None and self._published() not in (None, before):
                return self._stays(pid)
            if pid is None and self._child is not None and self._child.poll() is not None:
                return self._interrupted
            time.sleep(self._poll)
        return self._interrupted

    def stop(self) -> None:
        if self._service is not None:
            try:
                self._service.stop()
            except (ServiceError, OSError) as error:
                self._say(str(error))
        elif self._child is not None:
            if self._child.poll() is None:
                self._child.terminate()
            try:
                self._child.wait(self._gone_within)
            except subprocess.TimeoutExpired:
                self._child.kill()
                self._child.wait()
        deadline = time.monotonic() + self._gone_within
        while self.running():
            if time.monotonic() >= deadline:
                raise UpdateError("the manager that did not come up cannot be stopped")
            time.sleep(self._poll)

    def wait(self) -> int:
        """Until the manager started in this terminal ends; at once when the service runs it."""
        if self._child is None:
            return 0
        while True:
            try:
                code = self._child.wait(1)
            except subprocess.TimeoutExpired:
                continue
            return code if code >= 0 else 128 - code

    def _start_child(self) -> None:
        # Ctrl+C reaches the child by itself, so this process only has to outlive it. A handler,
        # not SIG_IGN, which the child would inherit.
        signal.signal(signal.SIGINT, self._interrupt)
        signal.signal(signal.SIGTERM, self._interrupt)
        self._child = subprocess.Popen(self._command)

    def _interrupt(self, number: int, frame: object) -> None:
        self._interrupted = True  # ending it now is no failure of the version
        if number == signal.SIGTERM and self._child is not None and self._child.poll() is None:
            self._child.terminate()

    def _stays(self, pid: int) -> bool:
        deadline = time.monotonic() + self._up_for
        while time.monotonic() < deadline and not self._interrupted:
            if self._pid() != pid:
                return self._interrupted
            time.sleep(self._poll)
        return True

    def _pid(self) -> int | None:
        try:
            return manager_pid(self._configuration, self._locks)
        except ManagerLockError as error:
            self._say(str(error))
            return None

    def _published(self) -> bytes | None:
        try:
            return self._descriptor.read_bytes()
        except OSError:
            return None
