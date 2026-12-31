from __future__ import annotations

import json
from pathlib import Path

from github_issue_worker.adapters.transcript import transcript

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def read(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_claude_turns_into_messages_tool_calls_and_results() -> None:
    entries = transcript(read("claude/first-run.ndjson"))
    kinds = [entry.kind for entry in entries]
    assert "tool" in kinds and "output" in kinds and "done" in kinds
    tool = next(entry for entry in entries if entry.kind == "tool")
    assert tool.title  # the tool's name
    assert entries[-1].kind == "done"


def test_codex_turns_into_messages_commands_and_their_output() -> None:
    entries = transcript(read("codex/first-run.ndjson"))
    messages = [entry.text for entry in entries if entry.kind == "message"]
    assert any("hello.txt" in text for text in messages)
    command = next(entry for entry in entries if entry.kind == "tool")
    assert "bash" in command.text
    assert any(entry.kind == "output" for entry in entries)


def test_antigravity_turns_into_tool_steps_and_its_answer() -> None:
    entries = transcript(read("antigravity/first-run.ndjson"))
    assert [entry.title for entry in entries if entry.kind == "tool"] == [
        "read_file",
        "read_file",
        "write_file",
    ]
    assert entries[-1].kind == "done" and "done" in entries[-1].text


def test_errors_are_called_out() -> None:
    line = json.dumps({"type": "error", "message": "You've hit your usage limit."})
    (entry,) = transcript(line)
    assert entry.kind == "error" and "usage limit" in entry.text


def test_anything_unrecognised_is_shown_as_it_is() -> None:
    entries = transcript("plain text from a launcher\n" + json.dumps({"odd": 1}))
    assert [entry.kind for entry in entries] == ["raw", "raw"]
    assert entries[0].text == "plain text from a launcher"


def test_given_a_copilot_run_when_rendered_then_it_shows_its_tool_steps_and_answer() -> None:
    entries = transcript(read("copilot/first-run.ndjson"))
    assert [entry.title for entry in entries if entry.kind == "tool"] == ["apply_patch"]
    assert any(entry.kind == "output" and "hello.txt" in entry.text for entry in entries)
    assert [entry.text for entry in entries if entry.kind == "message"] == ["done"]
    assert entries[-1].kind == "done"
    assert not any(entry.kind == "raw" for entry in entries)


def test_given_a_resumed_copilot_run_when_rendered_then_its_reasoning_is_shown() -> None:
    entries = transcript(read("copilot/resume.ndjson"))
    assert any(entry.kind == "thinking" for entry in entries)


def test_given_a_failed_copilot_run_when_rendered_then_the_error_is_called_out() -> None:
    entries = transcript(read("copilot/model-error.ndjson"))
    assert [entry.kind for entry in entries] == ["error", "error"]
    assert "is not available" in entries[0].text
    assert entries[1].text == "exit 1"
