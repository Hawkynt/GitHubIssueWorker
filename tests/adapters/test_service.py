"""The manager as a service: golden definitions, and the steps that install them (F10.7)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from github_issue_worker.adapters.service import (
    CommandResult,
    ScheduledTask,
    ServiceDefinition,
    ServiceError,
    SystemdService,
    host_service,
    memory_limit,
    scheduled_task,
    systemd_unit,
    windows_user,
)

GOLDEN = Path(__file__).parent.parent / "fixtures" / "service"
NAME = "github-issue-worker"
UNIT = f"{NAME}.service"
LINUX = ServiceDefinition(
    name=NAME,
    command=(
        "/home/me/my venv/bin/python",
        "-P",
        "-m",
        "github_issue_worker",
        "--config",
        "/home/me/100% $x/config.json",
        "watch",
    ),
    configuration="/home/me/.config/GitHubIssueWorker/config.json",
    home="/home/me",
    path="/home/me/.local/bin:/usr/bin",
)
WINDOWS = ServiceDefinition(
    name=NAME,
    command=(
        r"C:\my venv\python.exe",
        "-P",
        "-m",
        "github_issue_worker",
        "--config",
        r"C:\R&D x\config.json",
        "watch",
    ),
    configuration=r"C:\Users\me\config.json",
    home=r"C:\Users\me",
    user=r"PC\me",
)


class Commands:
    """The service manager: every command recorded, answered by the first fragment it contains."""

    def __init__(self) -> None:
        self.answers: dict[str, CommandResult] = {}
        self.ran: list[str] = []

    def __call__(self, argv: list[str]) -> CommandResult:
        line = " ".join(argv)
        self.ran.append(line)
        for fragment, answer in self.answers.items():
            if fragment in line:
                return answer
        return CommandResult(0)


def test_given_a_definition_when_the_unit_is_written_then_it_is_the_golden_one() -> None:
    assert systemd_unit(LINUX) == (GOLDEN / UNIT).read_text(encoding="utf-8")


def test_given_a_definition_when_the_task_is_written_then_it_is_the_golden_one() -> None:
    assert scheduled_task(WINDOWS) == (GOLDEN / f"{NAME}.xml").read_text(encoding="utf-8")


def test_given_a_line_break_in_an_argument_then_no_unit_is_written() -> None:
    with pytest.raises(ValueError, match="control character"):
        systemd_unit(ServiceDefinition(NAME, ("python", "a\nExecStartPre=x"), "c", "/home/me"))


@pytest.mark.parametrize("text", ["80%", "100%", "12G", "infinity", "1073741824"])
def test_given_a_systemd_memory_size_then_it_is_accepted(text: str) -> None:
    assert memory_limit(text) == text


@pytest.mark.parametrize("text", ["", "101%", "12 GB", "-1", "80%\nExecStart=x"])
def test_given_anything_else_as_memory_size_then_it_is_refused(text: str) -> None:
    with pytest.raises(ValueError, match="memory limit"):
        memory_limit(text)


def test_given_no_service_when_installed_then_the_unit_is_enabled_started_and_lingers(
    tmp_path: Path,
) -> None:
    run = Commands()

    SystemdService(NAME, tmp_path, run).install(LINUX)

    file = tmp_path / ".config" / "systemd" / "user" / UNIT
    assert file.read_bytes() == systemd_unit(LINUX).encode()
    assert run.ran == [
        "systemctl --user daemon-reload",
        f"systemctl --user enable --now {UNIT}",
        "loginctl enable-linger",
    ]


def test_given_a_running_service_when_a_changed_one_is_installed_then_the_run_is_not_interrupted(
    tmp_path: Path,
) -> None:
    run = Commands()
    run.answers = {"--user show": CommandResult(0, "ActiveState=active\n")}
    service = SystemdService(NAME, tmp_path, run)
    service.install(LINUX)

    notes = service.install(ServiceDefinition(NAME, ("/other/python",), "c", "/home/me"))

    assert any(f"systemctl --user restart {UNIT}" in note for note in notes)
    assert not any(" restart " in line for line in run.ran)


def test_given_a_step_that_fails_when_installing_then_the_error_names_the_command_and_reason(
    tmp_path: Path,
) -> None:
    run = Commands()
    run.answers = {"enable-linger": CommandResult(1, error="Access denied\n")}

    with pytest.raises(ServiceError, match="loginctl enable-linger: Access denied"):
        SystemdService(NAME, tmp_path, run).install(LINUX)


def test_given_an_installed_unit_when_removed_then_it_is_stopped_and_its_file_deleted(
    tmp_path: Path,
) -> None:
    run = Commands()
    service = SystemdService(NAME, tmp_path, run)
    service.install(LINUX)
    run.ran.clear()

    assert service.remove() is True

    assert not (tmp_path / ".config" / "systemd" / "user" / UNIT).exists()
    assert run.ran == [
        f"systemctl --user disable --now {UNIT}",
        "systemctl --user daemon-reload",
    ]
    assert service.remove() is False


@pytest.mark.parametrize(("linger", "at_boot"), [("yes", "yes"), ("no", "no")])
def test_given_an_installed_unit_when_asked_then_state_restarts_and_boot_start_are_shown(
    tmp_path: Path, linger: str, at_boot: str
) -> None:
    run = Commands()
    service = SystemdService(NAME, tmp_path, run)
    assert service.status().installed is False
    service.install(LINUX)
    run.answers = {
        "--user show": CommandResult(
            0, "ActiveState=active\nSubState=running\nUnitFileState=enabled\nNRestarts=2\n"
        ),
        "show-user": CommandResult(0, f"Linger={linger}\n"),
    }

    status = service.status()

    assert status.installed and status.running
    assert status.details == (
        "state: active (running)",
        "restarts: 2",
        f"starts at boot: {at_boot}",
    )


def test_given_a_dry_run_when_a_unit_is_installed_then_nothing_is_written_or_run(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    run = Commands()

    with caplog.at_level("INFO"):
        SystemdService(NAME, tmp_path, run, dry_run=True).install(LINUX)

    assert run.ran == [] and list(tmp_path.iterdir()) == []
    assert f"dry run, not written: systemctl --user enable --now {UNIT}" in caplog.text


def test_given_no_task_when_installed_then_it_is_registered_from_utf16_xml_and_started() -> None:
    written: list[str] = []

    def run(argv: list[str]) -> CommandResult:
        if "/XML" in argv:
            written.append(Path(argv[argv.index("/XML") + 1]).read_text(encoding="utf-16"))
        lines.append(" ".join(argv[:4]))
        return CommandResult(0)

    lines: list[str] = []
    ScheduledTask(NAME, run).install(WINDOWS)

    assert written == [scheduled_task(WINDOWS)]
    assert lines == [f"schtasks /Create /TN {NAME}", f"schtasks /Run /TN {NAME}"]


def test_given_a_task_that_is_not_running_when_removed_then_it_is_still_deleted() -> None:
    run = Commands()
    run.answers = {"/End": CommandResult(1, error="not running")}

    assert ScheduledTask(NAME, run).remove() is True

    assert run.ran[-1] == f"schtasks /Delete /TN {NAME} /F"


def test_given_no_task_then_status_and_remove_say_so() -> None:
    run = Commands()
    run.answers = {"/Query": CommandResult(1)}
    task = ScheduledTask(NAME, run)

    assert task.status().installed is False
    assert task.remove() is False


@pytest.mark.parametrize(("state", "running"), [("Running", True), ("Ready", False)])
def test_given_a_task_when_asked_then_its_state_is_shown(state: str, running: bool) -> None:
    run = Commands()
    run.answers = {"powershell": CommandResult(0, f"{state}\r\n")}

    status = ScheduledTask(NAME, run).status()

    assert (status.installed, status.running) == (True, running)
    assert status.details == (f"state: {state}",)


def test_given_a_platform_without_support_then_it_is_named(tmp_path: Path) -> None:
    with pytest.raises(ServiceError, match="darwin"):
        host_service(NAME, tmp_path, platform="darwin")


@pytest.mark.os_integration
@pytest.mark.skipif(shutil.which("systemd-analyze") is None, reason="needs systemd")
def test_given_the_unit_when_systemd_verifies_it_then_it_reports_nothing(tmp_path: Path) -> None:
    file = tmp_path / UNIT
    file.write_text(
        systemd_unit(
            ServiceDefinition(
                NAME,
                (sys.executable, "-P", "-m", "github_issue_worker", "--config", "100% $x", "watch"),
                "100% config",
                str(tmp_path),
                os.environ["PATH"],
            )
        ),
        encoding="utf-8",
    )

    done = subprocess.run(
        ["systemd-analyze", "verify", "--man=no", str(file)], capture_output=True, text=True
    )

    # Other units of the host may have findings of their own.
    assert [line for line in done.stderr.splitlines() if NAME in line] == []
    assert done.returncode == 0


@pytest.mark.os_integration
@pytest.mark.skipif(sys.platform != "win32", reason="needs the Windows Task Scheduler")
def test_given_the_task_when_windows_registers_it_then_it_runs_and_can_be_removed(
    tmp_path: Path,
) -> None:
    name = f"ghiw-test-{uuid.uuid4().hex[:8]}"
    task = ScheduledTask(name)
    definition = ServiceDefinition(
        name,
        (sys.executable, "-P", "-c", "import time; time.sleep(60)"),
        "R&D",
        str(tmp_path),
        user=windows_user(os.environ),
    )
    try:
        task.install(definition)
        assert task.status().installed
    finally:
        assert task.remove() is True
    assert task.status().installed is False


def test_given_an_installed_service_when_started_or_stopped_then_its_definition_stays(
    tmp_path: Path,
) -> None:
    commands = Commands()
    unit = SystemdService(NAME, tmp_path, commands)
    unit.start()
    unit.stop()
    assert commands.ran == [f"systemctl --user start {UNIT}", f"systemctl --user stop {UNIT}"]

    commands = Commands()
    commands.answers["/End"] = CommandResult(1)  # not running
    task = ScheduledTask(NAME, commands)
    task.start()
    task.stop()
    assert commands.ran == [f"schtasks /Run /TN {NAME}", f"schtasks /End /TN {NAME}"]
