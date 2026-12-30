"""`service install|remove|status` on the command line (F10.7)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

import github_issue_worker.cli as cli
from github_issue_worker.adapters.service import ServiceDefinition, ServiceError, ServiceStatus
from github_issue_worker.cli import main
from github_issue_worker.configuration import default_path


class Service:
    def __init__(self) -> None:
        self.names: list[str] = []
        self.installed: list[ServiceDefinition] = []
        self.current = ServiceStatus(False)
        self.failure: Exception | None = None

    def install(self, definition: ServiceDefinition) -> tuple[str, ...]:
        if self.failure:
            raise self.failure
        self.installed.append(definition)
        return ("log: here",)

    def remove(self) -> bool:
        return self.current.installed

    def status(self) -> ServiceStatus:
        return self.current


@pytest.fixture
def service(monkeypatch: pytest.MonkeyPatch) -> Service:
    fake = Service()

    def host_service(name: str, home: Path, dry_run: bool) -> Service:
        fake.names.append(name)
        return fake

    monkeypatch.setattr(cli, "host_service", host_service)
    return fake


def test_given_the_default_configuration_when_installed_then_the_service_watches_it(
    service: Service, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", "/agents")

    assert main(["service", "install", "--memory-max", "12G"], home=tmp_path) == 0

    (definition,) = service.installed
    assert definition.name == "github-issue-worker"
    assert definition.command == (
        sys.executable,
        "-P",
        "-m",
        "github_issue_worker",
        "--config",
        str(default_path(home=tmp_path)),
        "watch",
    )
    assert (definition.path, definition.memory_high, definition.memory_max) == (
        "/agents",
        "70%",
        "12G",
    )


def test_given_relative_paths_when_installed_then_the_service_gets_absolute_ones_and_its_own_name(
    service: Service, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    argv = ["--config", "other.json", "--state-dir", "s", "--cache-dir", "c", "-v"]
    assert main([*argv, "service", "install"], home=tmp_path) == 0

    (definition,) = service.installed
    assert definition.command[4:] == (
        "--config",
        str(tmp_path / "other.json"),
        "--state-dir",
        str(tmp_path / "s"),
        "--cache-dir",
        str(tmp_path / "c"),
        "--verbose",
        "watch",
    )
    assert definition.name.startswith("github-issue-worker-")


def test_given_a_broken_configuration_then_install_refuses_but_remove_and_status_work(
    service: Service, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "config.json"
    config.write_text("{", encoding="utf-8")
    service.current = ServiceStatus(True, True, ("state: active (running)",))

    assert main(["--config", str(config), "service", "install"], home=tmp_path) == 2
    assert service.installed == []
    assert main(["--config", str(config), "service", "status"], home=tmp_path) == 0
    assert "state: active (running)" in capsys.readouterr().out
    assert main(["--config", str(config), "service", "remove"], home=tmp_path) == 0


def test_given_no_service_then_status_says_so_and_is_not_zero(
    service: Service, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["service", "status"], home=tmp_path) == 1
    assert "not installed" in capsys.readouterr().out
    assert main(["service", "remove"], home=tmp_path) == 0
    assert "not installed" in capsys.readouterr().out


def test_given_a_refusal_or_a_bad_limit_when_installing_then_it_is_reported(
    service: Service, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["service", "install", "--memory-max", "lots"], home=tmp_path) == 2
    assert "lots" in capsys.readouterr().err
    service.failure = ServiceError("loginctl enable-linger: Access denied")
    assert main(["service", "install"], home=tmp_path) == 2
    assert "Access denied" in capsys.readouterr().err
