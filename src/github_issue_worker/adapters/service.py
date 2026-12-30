"""The manager as a service of the account: a systemd user unit or a Windows scheduled task (F10.7).

Sources: systemd.service(5), systemd.kill(5), systemd.resource-control(5), systemd.syntax(7), and
Microsoft's Task Scheduler schema.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from xml.sax.saxutils import escape

from github_issue_worker.application.dry_run import would
from github_issue_worker.product import NAME

SERVICE = "github-issue-worker"
DEFAULT_MEMORY_HIGH = "70%"
DEFAULT_MEMORY_MAX = "80%"
_MEMORY = re.compile(r"(?:100|[1-9]?[0-9])%|[1-9][0-9]*[KMGT]?|infinity")


class ServiceError(Exception):
    """The operating system's service manager refused a step."""


@dataclass(frozen=True, slots=True)
class ServiceDefinition:
    name: str
    command: tuple[str, ...]
    configuration: str
    home: str
    path: str = ""
    """The PATH agents, git and gh are found on; a systemd user manager's own is minimal."""
    user: str = ""
    """``DOMAIN\\user``; only the scheduled task names it."""
    memory_high: str = DEFAULT_MEMORY_HIGH
    memory_max: str = DEFAULT_MEMORY_MAX


@dataclass(frozen=True, slots=True)
class CommandResult:
    exit_code: int
    output: str = ""
    error: str = ""


Run = Callable[[list[str]], CommandResult]


@dataclass(frozen=True, slots=True)
class ServiceStatus:
    installed: bool
    running: bool = False
    details: tuple[str, ...] = ()


class Service(Protocol):
    def install(self, definition: ServiceDefinition) -> tuple[str, ...]:
        """Install, enable and start; returns what the user should know."""
        ...

    def remove(self) -> bool:
        """Stop and remove; False when it was not installed."""
        ...

    def status(self) -> ServiceStatus: ...

    def start(self) -> None: ...

    def stop(self) -> None:
        """Stop it, installed as it is; returns once its processes are gone."""
        ...


def memory_limit(text: str) -> str:
    """A systemd memory size: ``80%``, ``12G``, bytes or ``infinity``."""
    if not _MEMORY.fullmatch(text):
        raise ValueError(f"not a memory limit such as 80%, 12G or infinity: {text!r}")
    return text


# --- definitions ---------------------------------------------------------------------------------


def _quoted(text: str) -> str:
    if any(ord(character) < 32 for character in text):
        raise ValueError(f"a control character cannot be written into a unit file: {text!r}")
    text = text.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return f'"{text}"'


def systemd_unit(definition: ServiceDefinition) -> str:
    """The unit file.

    SIGTERM goes to the manager alone (``KillMode=mixed``), which then claims nothing new; an agent
    killed for its memory does not stop the manager (``OOMPolicy=continue``).
    """
    executable, *arguments = definition.command
    # `$` starts a variable only in the arguments of a command line.
    command = [_quoted(executable), *(_quoted(a).replace("$", "$$") for a in arguments)]
    return f"""\
[Unit]
Description={NAME} ({definition.configuration.replace("%", "%%")})
StartLimitIntervalSec=0

[Service]
ExecStart={" ".join(command)}
WorkingDirectory={definition.home.replace("%", "%%")}
Environment={_quoted(f"PATH={definition.path}")}
Environment="PYTHONUNBUFFERED=1"
Restart=on-failure
RestartSec=30
KillMode=mixed
TimeoutStopSec=120
MemoryHigh={definition.memory_high}
MemoryMax={definition.memory_max}
OOMPolicy=continue

[Install]
WantedBy=default.target
"""


def scheduled_task(definition: ServiceDefinition) -> str:
    """The task's XML.

    It runs in the user's own session: gh's login lies in the user's credential store, which a task
    running without a sign-in cannot open. The repeated trigger starts it again after a crash; while
    it runs, ``IgnoreNew`` drops that trigger.
    """
    executable, *arguments = definition.command
    user = escape(definition.user)
    return f"""\
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>{NAME} ({escape(definition.configuration)})</Description>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>{user}</UserId>
    </LogonTrigger>
    <TimeTrigger>
      <Enabled>true</Enabled>
      <StartBoundary>2026-01-01T00:00:00</StartBoundary>
      <Repetition>
        <Interval>PT5M</Interval>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
    </TimeTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{user}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(executable)}</Command>
      <Arguments>{escape(subprocess.list2cmdline(arguments))}</Arguments>
      <WorkingDirectory>{escape(definition.home)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


# --- installing ----------------------------------------------------------------------------------


def run_command(argv: list[str]) -> CommandResult:
    environment = dict(os.environ)
    if sys.platform != "win32":
        # Not set in a cron job or after `su`, and systemctl --user finds its manager through it.
        environment.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    done = subprocess.run(
        argv,
        capture_output=True,
        text=True,
        errors="replace",
        stdin=subprocess.DEVNULL,
        env=environment,
    )
    return CommandResult(done.returncode, done.stdout, done.stderr)


class _Steps:
    """Runs the service manager's commands; a dry run logs the changing ones instead."""

    def __init__(self, run: Run, dry_run: bool) -> None:
        self._run = run
        self.dry_run = dry_run

    def ask(self, *argv: str) -> CommandResult:
        return self._run(list(argv))

    def attempt(self, *argv: str) -> CommandResult:
        if self.dry_run:
            would(" ".join(argv))
            return CommandResult(0)
        return self._run(list(argv))

    def do(self, *argv: str) -> None:
        result = self.attempt(*argv)
        if result.exit_code != 0:
            reason = (result.error or result.output).strip() or f"exit code {result.exit_code}"
            raise ServiceError(f"{' '.join(argv)}: {reason}")


class SystemdService:
    def __init__(
        self, name: str, home: Path, run: Run = run_command, dry_run: bool = False
    ) -> None:
        self._unit = f"{name}.service"
        self._file = home / ".config" / "systemd" / "user" / self._unit
        self._steps = _Steps(run, dry_run)

    def install(self, definition: ServiceDefinition) -> tuple[str, ...]:
        text = systemd_unit(definition)
        changed = not self._file.exists() or self._file.read_text(encoding="utf-8") != text
        running = self.status().running
        if self._steps.dry_run:
            would(str(self._file))
        elif changed:
            self._file.parent.mkdir(parents=True, exist_ok=True)
            self._file.write_text(text, encoding="utf-8", newline="\n")
        self._steps.do("systemctl", "--user", "daemon-reload")
        self._steps.do("systemctl", "--user", "enable", "--now", self._unit)
        notes = [f"log: journalctl --user -u {self._unit}"]
        if running and changed:
            notes.append(f"already running; to apply: systemctl --user restart {self._unit}")
        # Last: without it the service still runs, only not before the account signs in.
        self._steps.do("loginctl", "enable-linger")
        return tuple(notes)

    def remove(self) -> bool:
        if not self._file.exists():
            return False
        self._steps.do("systemctl", "--user", "disable", "--now", self._unit)
        if self._steps.dry_run:
            would(f"delete {self._file}")
        else:
            self._file.unlink()
        self._steps.do("systemctl", "--user", "daemon-reload")
        return True

    def status(self) -> ServiceStatus:
        if not self._file.exists():
            return ServiceStatus(False)
        properties = "ActiveState,SubState,UnitFileState,NRestarts,ActiveEnterTimestamp"
        shown = self._steps.ask(
            "systemctl", "--user", "show", self._unit, f"--property={properties}"
        )
        if shown.exit_code != 0:
            raise ServiceError(f"systemctl --user show {self._unit}: {shown.error.strip()}")
        values = _properties(shown.output)
        # Fails for an account that neither lingers nor is signed in.
        linger = _properties(
            self._steps.ask("loginctl", "show-user", str(_uid()), "--property=Linger").output
        )
        at_boot = values.get("UnitFileState") == "enabled" and linger.get("Linger") == "yes"
        state = f"{values.get('ActiveState', 'unknown')} ({values.get('SubState', 'unknown')})"
        details = [f"state: {state}"]
        if since := values.get("ActiveEnterTimestamp"):
            details.append(f"since: {since}")
        details += [
            f"restarts: {values.get('NRestarts', '0')}",
            f"starts at boot: {'yes' if at_boot else 'no'}",
        ]
        return ServiceStatus(True, values.get("ActiveState") == "active", tuple(details))

    def start(self) -> None:
        self._steps.do("systemctl", "--user", "start", self._unit)

    def stop(self) -> None:
        self._steps.do("systemctl", "--user", "stop", self._unit)


class ScheduledTask:
    def __init__(self, name: str, run: Run = run_command, dry_run: bool = False) -> None:
        self._name = name
        self._steps = _Steps(run, dry_run)

    def install(self, definition: ServiceDefinition) -> tuple[str, ...]:
        with tempfile.TemporaryDirectory(prefix="ghiw-task-") as scratch:
            file = Path(scratch) / f"{self._name}.xml"
            file.write_text(scheduled_task(definition), encoding="utf-16")
            self._steps.do("schtasks", "/Create", "/TN", self._name, "/XML", str(file), "/F")
        self._steps.do("schtasks", "/Run", "/TN", self._name)
        return ("starts when you sign in, and within five minutes after a crash",)

    def remove(self) -> bool:
        if not self._installed():
            return False
        self._steps.attempt("schtasks", "/End", "/TN", self._name)  # fails when it is not running
        self._steps.do("schtasks", "/Delete", "/TN", self._name, "/F")
        return True

    def status(self) -> ServiceStatus:
        if not self._installed():
            return ServiceStatus(False)
        # schtasks prints the state in the display language; this enumeration is never translated.
        state = self._steps.ask(
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            f"(Get-ScheduledTask -TaskName '{self._name}').State.ToString()",
        ).output.strip()
        return ServiceStatus(True, state == "Running", (f"state: {state or 'unknown'}",))

    def start(self) -> None:
        self._steps.do("schtasks", "/Run", "/TN", self._name)

    def stop(self) -> None:
        self._steps.attempt("schtasks", "/End", "/TN", self._name)  # fails when it is not running

    def _installed(self) -> bool:
        return self._steps.ask("schtasks", "/Query", "/TN", self._name).exit_code == 0


def _uid() -> int:
    return os.getuid() if sys.platform != "win32" else 0


def _properties(output: str) -> dict[str, str]:
    return dict(line.split("=", 1) for line in output.splitlines() if "=" in line)


def windows_user(environment: Mapping[str, str]) -> str:
    return f"{environment.get('USERDOMAIN', '.')}\\{environment.get('USERNAME', '')}"


def host_service(
    name: str, home: Path, dry_run: bool = False, platform: str = sys.platform
) -> Service:
    if platform == "win32":
        return ScheduledTask(name, dry_run=dry_run)
    if platform.startswith("linux"):
        return SystemdService(name, home, dry_run=dry_run)
    raise ServiceError(f"no service support on {platform}: only Linux (systemd) and Windows")
