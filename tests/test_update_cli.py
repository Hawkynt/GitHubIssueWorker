"""`watch --update` on the command line, with a faked installer (F10.12)."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import github_issue_worker.cli as cli
from github_issue_worker.adapters import gh_api, manager_process, package_install
from github_issue_worker.adapters.service import ServiceStatus
from github_issue_worker.application.update import UpdateError
from github_issue_worker.domain.nightly import Nightly

ASSET = {"name": "new.whl", "state": "uploaded", "digest": "sha256:1"}


class World:
    def __init__(self) -> None:
        self.releases: list[dict[str, Any]] = [
            {"tag_name": "nightly-20261230", "draft": False, "assets": [ASSET]}
        ]
        self.service = SimpleNamespace(status=lambda: ServiceStatus(False))
        self.installed, self.broken = "old", False
        self.refusal: Exception | None = None
        self.child_code = 0
        self.directory = Path()
        self.commands: list[tuple[list[str], object]] = []


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    world = World()

    class Installer:
        def __init__(self, directory: Path, home: Path) -> None:
            world.directory = directory

        def check(self) -> None:
            if world.refusal:
                raise world.refusal

        def fetch(self, nightly: Nightly) -> Path:
            return Path(nightly.wheel)

        def is_installed(self, wheel: Path) -> bool:
            return world.installed == wheel.stem

        def keep(self) -> None: ...

        def install(self, wheel: Path) -> None:
            world.installed = wheel.stem

        def restore(self) -> None:
            world.installed = "old"

    class Manager:
        def __init__(
            self, path: Path, control: Path, drain: Any, command: list[str], service: Any, say: Any
        ) -> None:
            world.commands.append((command, service))
            self.drain = drain

        def running(self) -> bool:
            return True

        @contextmanager
        def held_down(self) -> Iterator[None]:
            assert self.drain() == 0
            yield

        def start(self) -> bool:
            return world.installed == "old" or not world.broken

        def stop(self) -> None: ...

        def wait(self) -> int:
            return world.child_code

    class Api:
        def __init__(self, home: Path) -> None: ...

        def request(self, method: str, path: str) -> SimpleNamespace:
            assert (method, path) == ("GET", "repos/Hawkynt/GitHubIssueWorker/releases")
            return SimpleNamespace(body=world.releases)

    monkeypatch.setattr(package_install, "PackageInstaller", Installer)
    monkeypatch.setattr(manager_process, "ManagerProcess", Manager)
    monkeypatch.setattr(gh_api, "GhApi", Api)
    monkeypatch.setattr(cli, "host_service", lambda name, home, dry_run: world.service)
    return world


def update(tmp_path: Path, *options: str) -> int:
    config = ["--config", str(tmp_path / "config.json"), "--state-dir", str(tmp_path / "state")]
    return cli.main([*config, "watch", "--update", *options], home=tmp_path)


def test_given_a_nightly_when_updating_then_the_manager_runs_on_here_with_the_same_options(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert update(tmp_path, "--no-ui") == 0
    assert world.installed == "new"
    assert "nightly-20261230 is installed" in capsys.readouterr().out
    ((command, service),) = world.commands
    config, state = str(tmp_path / "config.json"), str(tmp_path / "state")
    expected = ["--config", config, "--state-dir", state, "watch", "--no-ui"]
    assert command[-len(expected) :] == expected
    assert service is None


def test_given_an_installed_service_then_the_manager_is_started_as_it(
    world: World, tmp_path: Path
) -> None:
    world.service.status = lambda: ServiceStatus(True)
    assert update(tmp_path) == 0
    assert world.commands[0][1] is world.service


def test_given_a_nightly_that_does_not_come_up_then_the_old_one_is_back_and_the_code_is_one(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world.broken = True
    assert update(tmp_path) == 1
    assert world.installed == "old"
    assert "the version before runs again" in capsys.readouterr().err


def test_given_the_manager_here_ends_with_a_failure_then_its_code_is_passed_on(
    world: World, tmp_path: Path
) -> None:
    world.child_code = 130
    assert update(tmp_path) == 130


def test_given_no_nightly_or_a_refusal_or_a_broken_configuration_then_the_code_is_two(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world.refusal = UpdateError("update it with git pull")
    assert update(tmp_path) == 2
    assert "git pull" in capsys.readouterr().err
    world.releases = []
    assert update(tmp_path) == 2
    assert "no nightly" in capsys.readouterr().err
    (tmp_path / "config.json").write_text("{", encoding="utf-8")
    assert update(tmp_path) == 2
    assert world.installed == "old"


def test_given_a_dry_run_then_nothing_is_drained_or_installed(
    world: World, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO):
        assert update(tmp_path, "--dry-run") == 0
    assert "install nightly-20261230" in caplog.text
    assert world.installed == "old" and not world.commands
    assert "dry-run" in world.directory.parts


@pytest.mark.parametrize("other", ["--once", "--paused", "--drain"])
def test_given_another_option_of_watch_then_it_is_refused(tmp_path: Path, other: str) -> None:
    with pytest.raises(SystemExit) as refused:
        update(tmp_path, other)
    assert refused.value.code == 2
