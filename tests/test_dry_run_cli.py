"""F10.4 on the command line: `--dry-run` on every command, nothing written outside the cache."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest

import github_issue_worker.cli as cli
from github_issue_worker.adapters.control import ControlLease
from github_issue_worker.adapters.manager_lock import manager_lock
from github_issue_worker.cli import _parser, main
from github_issue_worker.ports.github import Response
from tests.test_cli import Api, Manager, Runtime

COMMANDS = [
    ["add", "o/r"],
    ["remove", "o/r"],
    ["list"],
    ["workers"],
    ["watch"],
    ["once"],
    ["ui"],
    ["work", "o/r#1"],
    ["release", "o/r#1"],
    ["status"],
    ["service", "install"],
]


@pytest.mark.parametrize("command", COMMANDS, ids=lambda c: c[0])
@pytest.mark.parametrize("where", ["before", "after"])
def test_given_any_command_when_dry_run_is_passed_before_or_after_its_name_then_it_is_accepted(
    command: list[str], where: str
) -> None:
    argv = ["--dry-run", *command] if where == "before" else [*command, "--dry-run"]

    assert _parser().parse_args(argv).dry_run is True


@pytest.mark.parametrize("command", COMMANDS, ids=lambda c: c[0])
def test_given_any_command_without_dry_run_then_it_writes_for_real(command: list[str]) -> None:
    assert _parser().parse_args(command).dry_run is False


@pytest.fixture
def dirs(tmp_path: Path) -> SimpleNamespace:
    """A configuration, a state and a cache directory, all apart."""
    return SimpleNamespace(
        config=tmp_path / "config" / "config.json",
        state=tmp_path / "state",
        cache=tmp_path / "cache",
        home=tmp_path / "home",
    )


def _main(dirs: SimpleNamespace, *argv: str, **kwargs: Any) -> int:
    return main(
        [
            "--config",
            str(dirs.config),
            "--state-dir",
            str(dirs.state),
            "--cache-dir",
            str(dirs.cache),
            *argv,
            "--dry-run",
        ],
        home=dirs.home,
        **kwargs,
    )


def _watched(dirs: SimpleNamespace) -> bytes:
    dirs.config.parent.mkdir(parents=True, exist_ok=True)
    dirs.config.write_text(json.dumps({"repositories": [{"repository": "o/r"}]}), encoding="utf-8")
    return dirs.config.read_bytes()


class _GitHub:
    """`gh api` for `add`: a repository the account can push to, with no labels yet."""

    requests: ClassVar[list[tuple[str, str]]] = []

    def __init__(self, **_: object) -> None:
        from tests.fakes import FakeClock

        self.clock = FakeClock(__import__("datetime").datetime.now())

    def request(self, method: str, path: str, **_: object) -> Response:
        _GitHub.requests.append((method, path))
        if path == "repos/o/r":
            return Response(200, {}, {"default_branch": "main", "permissions": {"push": True}})
        return Response(200, {}, [])


def test_given_add_with_dry_run_when_labels_and_the_configuration_would_be_written_then_neither_is(
    dirs: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import github_issue_worker.adapters.gh_api as gh_api

    _GitHub.requests = []
    monkeypatch.setattr(gh_api, "GhApi", _GitHub)

    with caplog.at_level("INFO"):
        assert _main(dirs, "add", "o/r") == 0

    assert _GitHub.requests and all(method == "GET" for method, _ in _GitHub.requests)
    assert not dirs.config.exists()
    assert "dry run, not written: POST repos/o/r/labels" in caplog.text
    assert f"dry run, not written: {dirs.config}" in caplog.text


def test_given_workers_detect_save_with_dry_run_when_workers_are_found_then_config_is_not_written(
    dirs: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    found = {"name": "claude", "agent": "claude", "account": "a", "installation": {"type": "path"}}
    monkeypatch.setattr(cli, "detect_workers", lambda *a: [found])

    with caplog.at_level("INFO"):
        assert _main(dirs, "workers", "--detect", "--save") == 0

    assert not dirs.config.exists()
    assert f"dry run, not written: {dirs.config}" in caplog.text


def test_given_a_first_run_watch_with_dry_run_when_it_would_write_the_config_then_it_does_not(
    dirs: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(cli, "detect_workers", lambda *a: [])

    with caplog.at_level("INFO"):
        code = _main(
            dirs, "watch", "--once", "--no-ui", runtime_factory=lambda *a: Runtime(Api(), Manager())
        )

    assert code == 0
    assert not dirs.config.exists() and not dirs.state.exists()
    assert f"dry run, not written: {dirs.config}" in caplog.text


def test_given_a_running_manager_when_a_dry_run_watch_starts_then_it_does_not_contend_for_its_lock(
    dirs: SimpleNamespace,
) -> None:
    _watched(dirs)

    with manager_lock(dirs.config):
        code = _main(
            dirs, "watch", "--once", "--no-ui", runtime_factory=lambda *a: Runtime(Api(), Manager())
        )

    assert code == 0
    assert not dirs.state.exists()
    assert (dirs.cache / "dry-run").is_dir()  # the dry run's own lock and control files


@pytest.mark.parametrize(
    "command",
    [["list"], ["status"], ["watch", "--once", "--no-ui"], ["once"], ["remove", "o/r"]],
    ids=lambda c: c[0],
)
def test_given_a_runtime_command_with_dry_run_when_the_runtime_is_built_then_it_is_a_dry_one(
    command: list[str], dirs: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    import github_issue_worker.wiring as wiring

    built: list[dict[str, Any]] = []

    def build_runtime(*args: object, **kwargs: Any) -> object:
        built.append(kwargs)
        raise ValueError("stop after wiring")

    monkeypatch.setattr(wiring, "build_runtime", build_runtime)
    before = _watched(dirs)

    assert _main(dirs, *command) == 2

    assert built == [{"dry_run": True}]
    assert not dirs.state.exists()
    assert dirs.config.read_bytes() == before


@pytest.mark.parametrize("command", [["work", "o/r#1"], ["release", "o/r#1"]], ids=lambda c: c[0])
def test_given_work_or_release_with_dry_run_when_the_runtime_is_built_then_claims_are_dry(
    command: list[str], dirs: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    import github_issue_worker.wiring as wiring

    built: list[dict[str, Any]] = []

    def build_runtime(*args: object, **kwargs: Any) -> object:
        built.append(kwargs)
        raise ValueError("stop after wiring")

    monkeypatch.setattr(wiring, "build_runtime", build_runtime)
    _watched(dirs)

    assert _main(dirs, *command) == 2

    assert built == [{"dry_run": True}]
    assert not dirs.state.exists()


def test_given_status_with_dry_run_then_no_file_is_written_outside_the_cache(
    dirs: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    dirs.config.parent.mkdir(parents=True)
    dirs.config.write_text("{}", encoding="utf-8")
    before = dirs.config.read_bytes()

    assert _main(dirs, "status") == 0

    assert "Manager" in capsys.readouterr().out
    assert not dirs.state.exists() and not dirs.home.exists()
    assert dirs.config.read_bytes() == before


def test_given_a_running_manager_when_remove_runs_dry_then_it_is_not_asked_to_remove_anything(
    dirs: SimpleNamespace,
) -> None:
    _watched(dirs)
    removed: list[str] = []
    runtime = SimpleNamespace(remove_repository=lambda repository, path: removed.append(repository))

    with ControlLease(dirs.state) as lease:  # the real manager's control lease
        assert lease is not None
        assert _main(dirs, "remove", "o/r", runtime_factory=lambda *a: runtime) == 0

    assert removed == ["o/r"]  # done offline, in the dry run's own runtime


def test_given_ui_screenshots_with_dry_run_then_none_is_taken_and_each_is_logged(
    dirs: SimpleNamespace, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    target = dirs.home / "shots"

    with caplog.at_level("INFO"):
        assert _main(dirs, "ui", "--demo", "--screenshots", str(target)) == 0

    assert not target.exists()
    assert caplog.text.count(f"dry run, not written: {target}") >= 1
    assert str(target) in capsys.readouterr().out
