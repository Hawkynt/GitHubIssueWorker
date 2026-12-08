"""A detected ClaudeCodePortable profile's account comes from the login inside it (F15.3, #137)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from github_issue_worker.adapters.detection import detect_workers, preview_portable
from github_issue_worker.adapters.installations import portable_tool

EMAIL = "someone@example.com"


def _profile(root: Path, name: str, kind: str = "claude", login: str | None = None) -> Path:
    """A profile of ``kind`` with its CLI in place and, when given, ``login`` as its Claude login
    file's content."""
    profile = root / "profiles" / name
    cli = portable_tool(profile, kind)
    cli.parent.mkdir(parents=True, exist_ok=True)
    cli.write_text("", encoding="utf-8")
    if kind != "claude":
        (profile / ".tool").write_text(kind, encoding="utf-8")
    if login is not None:
        (profile / "claude-config").mkdir()
        (profile / "claude-config" / ".claude.json").write_text(login, encoding="utf-8")
    return profile


def _logged_in(email: object) -> str:
    return json.dumps({"oauthAccount": {"emailAddress": email, "accountUuid": "u-1"}})


def _answers(proposal: dict[str, Any], home: Path) -> str:
    return "2.1.331 (Claude Code)"


def _detected(home: Path, root: Path) -> dict[str, dict[str, Any]]:
    return {
        w["installation"]["profile"]: w
        for w in detect_workers(home, [str(root)], _answers)
        if w["installation"]["type"] == "claudecodeportable"
    }


@pytest.fixture(autouse=True)
def _no_agents_on_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)


def test_given_a_claude_profile_logged_in_when_detected_then_its_account_is_the_login(
    tmp_path: Path,
) -> None:
    root = tmp_path / "Portable"
    _profile(root, "work", login=_logged_in(EMAIL))

    assert _detected(tmp_path, root)["work"]["account"] == f"claude-{EMAIL}"


def test_given_two_claude_profiles_on_one_login_when_detected_then_they_share_the_account(
    tmp_path: Path,
) -> None:
    root = tmp_path / "Portable"
    _profile(root, "a", login=_logged_in(EMAIL))
    _profile(root, "b", login=_logged_in(EMAIL))

    found = _detected(tmp_path, root)

    assert found["a"]["account"] == found["b"]["account"] == f"claude-{EMAIL}"
    assert found["a"]["name"] != found["b"]["name"]


def test_given_a_claude_profile_without_a_login_file_when_detected_then_its_account_is_the_profile(
    tmp_path: Path,
) -> None:
    root = tmp_path / "Portable"
    _profile(root, "work")

    assert _detected(tmp_path, root)["work"]["account"] == "claude-work"


@pytest.mark.parametrize(
    "login",
    [
        "{not json",
        "",
        "[]",
        "{}",
        json.dumps({"oauthAccount": None}),
        json.dumps({"oauthAccount": {}}),
        _logged_in(""),
        _logged_in("   "),
        _logged_in(None),
        _logged_in(42),
    ],
    ids=[
        "invalid json",
        "empty file",
        "not an object",
        "no oauthAccount",
        "oauthAccount null",
        "no emailAddress",
        "empty emailAddress",
        "blank emailAddress",
        "null emailAddress",
        "non-string emailAddress",
    ],
)
def test_given_a_claude_profile_with_an_unreadable_login_when_detected_then_the_profile_names_it(
    tmp_path: Path, login: str
) -> None:
    root = tmp_path / "Portable"
    _profile(root, "work", login=login)

    assert _detected(tmp_path, root)["work"]["account"] == "claude-work"


def test_given_a_login_file_that_is_a_folder_when_detected_then_its_account_is_the_profile(
    tmp_path: Path,
) -> None:
    root = tmp_path / "Portable"
    profile = _profile(root, "work")
    (profile / "claude-config" / ".claude.json").mkdir(parents=True)

    assert _detected(tmp_path, root)["work"]["account"] == "claude-work"


def test_given_a_codex_profile_with_a_claude_login_when_detected_then_its_account_is_the_profile(
    tmp_path: Path,
) -> None:
    root = tmp_path / "Portable"
    _profile(root, "cx", kind="codex", login=_logged_in(EMAIL))

    assert _detected(tmp_path, root)["cx"]["account"] == "codex-cx"


def test_given_a_portable_folder_when_previewed_then_a_logged_in_claude_profile_has_its_login(
    tmp_path: Path,
) -> None:
    root = tmp_path / "Portable"
    _profile(root, "work", login=_logged_in(EMAIL))
    _profile(root, "spare")

    found = {
        p["installation"]["profile"]: p for p in preview_portable(str(root), tmp_path, _answers)
    }

    assert found["work"]["account"] == f"claude-{EMAIL}"
    assert found["work"]["version"] == "2.1.331 (Claude Code)"
    assert found["spare"]["account"] == "claude-spare"
