"""F10.4: a dry run writes no state, history or configuration file, and logs each one."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from github_issue_worker.adapters.state_store import JsonStateStore
from github_issue_worker.application.history import HistoryStore, RunRecord
from github_issue_worker.application.poller import PollState
from github_issue_worker.configuration import Configuration, RepositorySettings, load, save

NOW = datetime(2026, 11, 25, 12, tzinfo=UTC)


def test_given_dry_run_when_the_state_changes_then_state_json_is_not_created_and_it_is_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "state" / "state.json"
    state = JsonStateStore(path, dry_run=True)

    with caplog.at_level("INFO"):
        manager_id = state.manager_id("host")
        state.set_poll_state("o/r", PollState(last_polled_at=NOW))
        state.set_paused(True)
        state.sessions("o/r")[(1, "w")] = "session"

    assert not path.parent.exists()
    assert caplog.text.count(f"dry run, not written: {path}") == 4
    # Kept in memory for the rest of the command.
    assert state.manager_id("host") == manager_id
    assert state.poll_state("o/r").last_polled_at == NOW and state.paused()


def test_given_dry_run_and_an_existing_state_when_it_changes_then_the_file_is_unchanged(
    tmp_path: Path,
) -> None:
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"managerId": "host-0001", "paused": False}), encoding="utf-8")
    before = path.read_bytes()
    state = JsonStateStore(path, dry_run=True)

    state.set_paused(True)

    assert state.manager_id("other") == "host-0001"
    assert path.read_bytes() == before


def _record() -> RunRecord:
    return RunRecord(
        repository="o/r",
        issue=1,
        worker="w",
        agent="claude",
        model="m",
        kind="first",
        verdict="merged",
        started=NOW,
        finished=NOW,
        issue_started=NOW,
    )


def test_given_dry_run_when_a_run_is_recorded_then_history_jsonl_is_not_written_and_it_is_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "history.jsonl"

    with caplog.at_level("INFO"):
        HistoryStore(path, dry_run=True).append(_record())

    assert not path.exists()
    assert f"dry run, not written: {path}" in caplog.text


def test_given_dry_run_when_the_configuration_is_saved_then_config_json_is_untouched_and_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "config.json"
    config = Configuration()
    config.repositories = [RepositorySettings(repository="o/r")]

    with caplog.at_level("INFO"):
        save(config, path, dry_run=True)

    assert not path.exists()
    assert f"dry run, not written: {path}" in caplog.text


def test_given_no_dry_run_when_the_configuration_is_saved_then_it_is_written(
    tmp_path: Path,
) -> None:
    path = tmp_path / "config.json"
    config = Configuration()
    config.repositories = [RepositorySettings(repository="o/r")]

    save(config, path)

    assert [r.repository for r in load(path).repositories] == ["o/r"]
