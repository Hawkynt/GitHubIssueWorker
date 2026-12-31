"""The free space of the disk a directory is on, or will be on (F10.13)."""

from __future__ import annotations

import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from github_issue_worker.adapters.disk import free_disk_gb


def test_a_directory_that_does_not_exist_yet_is_measured_at_its_nearest_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[Path] = []

    def usage(path: Path) -> SimpleNamespace:
        asked.append(path)
        return SimpleNamespace(free=3 * 2**30)

    monkeypatch.setattr(shutil, "disk_usage", usage)
    assert free_disk_gb(tmp_path / "cache" / "deep") == 3
    assert asked == [tmp_path]


def test_a_disk_that_cannot_be_measured_stops_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def usage(path: Path) -> SimpleNamespace:
        raise OSError("not supported")

    monkeypatch.setattr(shutil, "disk_usage", usage)
    assert free_disk_gb(tmp_path) == float("inf")
