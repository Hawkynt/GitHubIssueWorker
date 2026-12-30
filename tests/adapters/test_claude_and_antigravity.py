from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from github_issue_worker.adapters.agents.antigravity import AntigravityAdapter
from github_issue_worker.adapters.agents.claude import ClaudeAdapter, ClaudeLocalAdapter
from github_issue_worker.ports.agents import PROMPT_FILE, AgentRun

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def run(tmp_path: Path, session: str | None = None) -> AgentRun:
    return AgentRun(worktree=tmp_path, prompt="Fix issue 42.", session=session, model="opus")


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


# --- Claude Code ---------------------------------------------------------------------------------


def test_claude_runs_headless_without_prompts_and_with_a_known_session(tmp_path: Path) -> None:
    invocation = ClaudeAdapter("claude", env={"CLAUDE_CONFIG_DIR": "/p"}).invocation(run(tmp_path))
    argv = invocation.argv
    assert argv[:2] == ["claude", "-p"]
    assert {"--verbose", "--dangerously-skip-permissions"} <= set(argv)
    assert argv[argv.index("--output-format") + 1] == "stream-json"
    assert argv[argv.index("--model") + 1] == "opus"
    assert "--session-id" in argv  # chosen up front, so a crash still leaves a resumable id
    settings = json.loads(argv[argv.index("--settings") + 1])
    assert settings["includeCoAuthoredBy"] is False
    assert {"Bash(git push:*)", "Bash(gh:*)"} <= set(settings["permissions"]["deny"])
    assert json.loads(argv[argv.index("--json-schema") + 1])["required"]
    assert invocation.stdin == "Fix issue 42."
    assert invocation.env == {"CLAUDE_CONFIG_DIR": "/p"}
    assert (tmp_path / PROMPT_FILE).read_text(encoding="utf-8") == "Fix issue 42."


def test_claude_resumes_a_session(tmp_path: Path) -> None:
    argv = ClaudeAdapter("claude").invocation(run(tmp_path, session="abc")).argv
    assert argv[argv.index("--resume") + 1] == "abc"
    assert "--session-id" not in argv


def test_claude_runs_within_a_budget_when_one_is_set(tmp_path: Path) -> None:
    argv = ClaudeAdapter("claude", budget_usd=2.5).invocation(run(tmp_path)).argv
    assert argv[argv.index("--max-budget-usd") + 1] == "2.5"


def test_claude_runs_without_a_budget_flag_when_none_is_set(tmp_path: Path) -> None:
    assert "--max-budget-usd" not in ClaudeAdapter("claude").invocation(run(tmp_path)).argv


@pytest.mark.parametrize("effort", ["low", "max"])
def test_claude_runs_at_the_configured_effort(tmp_path: Path, effort: str) -> None:
    argv = ClaudeAdapter("claude", effort=effort).invocation(run(tmp_path)).argv
    assert argv[argv.index("--effort") + 1] == effort


def test_claude_runs_at_its_own_default_effort_when_none_is_set(tmp_path: Path) -> None:
    assert "--effort" not in ClaudeAdapter("claude").invocation(run(tmp_path)).argv


def test_claude_structured_output_becomes_the_outcome(tmp_path: Path) -> None:
    adapter = ClaudeAdapter("claude")
    adapter.invocation(run(tmp_path))
    report = adapter.report(run(tmp_path), 0, fixture("claude/first-run.ndjson"), "")
    assert report.error is None
    assert report.session == "1d8cbbe2-b4ca-4003-b49f-7ea099f2c425"
    assert report.outcome is not None and report.outcome.kind == "done"
    assert report.usage is not None and report.usage.cost_usd is not None
    assert report.utilization == 0.37  # the captured run carried an allowed_warning at 37 %
    assert report.limit is None


def test_claude_usage_limit_carries_the_reset(tmp_path: Path) -> None:
    report = ClaudeAdapter("claude").report(
        run(tmp_path), 1, fixture("claude/usage-limit.ndjson"), ""
    )
    assert report.limit is not None
    assert report.limit.reset_at == datetime.fromtimestamp(1793948400, tz=UTC)


def test_claude_exiting_with_no_output_is_an_error(tmp_path: Path) -> None:
    report = ClaudeAdapter("claude").report(run(tmp_path), 1, "", "No messages returned")
    assert report.outcome is None and report.limit is None
    assert report.error is not None and "No messages returned" in report.error


def test_claudelocal_goes_through_its_launcher(tmp_path: Path) -> None:
    launcher = Path("/opt/ClaudeLocal/claude.sh")
    adapter = ClaudeLocalAdapter(launcher)
    argv = adapter.invocation(run(tmp_path)).argv
    assert argv[:5] == [str(launcher), "--dir", str(tmp_path), "--prompt", "-"]
    assert argv[argv.index("--output-format") + 1] == "json"
    assert argv[argv.index("--model") + 1] == "opus"
    assert "--stop" not in argv and "--tune" not in argv


def test_claudelocal_reads_the_outcome_file_and_the_json_result(tmp_path: Path) -> None:
    adapter = ClaudeLocalAdapter(Path("claude.sh"))
    adapter.invocation(run(tmp_path))
    (tmp_path / ".ghiw" / "outcome.json").write_text(
        '{"outcome": "done", "summary": "ok"}', encoding="utf-8"
    )
    stdout = json.dumps({"type": "result", "is_error": False, "session_id": "s1", "result": "ok"})
    report = adapter.report(run(tmp_path), 0, stdout, "")
    assert report.session == "s1" and report.outcome is not None and report.error is None


# --- Antigravity ---------------------------------------------------------------------------------


def test_antigravity_gets_a_pointer_to_the_prompt_file(tmp_path: Path) -> None:
    adapter = AntigravityAdapter("agy", env={"HOME": "/profile"})
    invocation = adapter.invocation(run(tmp_path, session="conv-1"))
    argv = invocation.argv
    assert argv[:2] == ["agy", "-p"]
    assert ".ghiw/prompt.md" in argv[2]
    assert "--dangerously-skip-permissions" in argv
    assert argv[argv.index("--output-format") + 1] == "stream-json"
    assert argv[argv.index("--conversation") + 1] == "conv-1"
    assert invocation.stdin == ""
    assert (tmp_path / PROMPT_FILE).read_text(encoding="utf-8") == "Fix issue 42."


def test_antigravity_captured_run_reports_its_conversation(tmp_path: Path) -> None:
    adapter = AntigravityAdapter("agy")
    adapter.invocation(run(tmp_path))
    (tmp_path / ".ghiw" / "outcome.json").write_text(
        '{"outcome": "done", "summary": "ok"}', encoding="utf-8"
    )
    report = adapter.report(run(tmp_path), 0, fixture("antigravity/first-run.ndjson"), "")
    assert report.session == "5e8a6cfe-a43d-442e-a71f-b2ebc5cd5cce"
    assert report.error is None and report.outcome is not None
    assert report.usage is not None and report.usage.output_tokens == 409


def test_antigravity_failure_status_is_an_error(tmp_path: Path) -> None:
    stdout = json.dumps({"event": "result", "result": {"status": "ERROR", "response": "boom"}})
    report = AntigravityAdapter("agy").report(run(tmp_path), 1, stdout, "")
    assert report.error is not None and "boom" in report.error


def test_antigravity_quota_messages_are_usage_limits(tmp_path: Path) -> None:
    stdout = json.dumps(
        {"event": "result", "result": {"status": "ERROR", "response": "Quota exceeded (429)."}}
    )
    report = AntigravityAdapter("agy").report(run(tmp_path), 1, stdout, "")
    assert report.limit is not None and report.limit.reset_at is None


def test_antigravity_captured_quota_error_carries_its_actual_reset(tmp_path: Path) -> None:
    now = datetime(2026, 11, 1, 7, 56, 38, tzinfo=UTC)
    adapter = AntigravityAdapter("agy", now=lambda: now)
    report = adapter.report(run(tmp_path), 1, fixture("antigravity/usage-limit.ndjson"), "")
    assert report.session == "7bf231d4-7811-4eb7-978d-a1c1ff0b3286"
    assert report.limit is not None
    assert report.limit.message.endswith("Resets in 126h12m53s.")
    assert report.limit.reset_at == now + timedelta(hours=126, minutes=12, seconds=53)


@pytest.mark.parametrize(
    ("countdown", "delay"),
    [("2h3m4s", 7384), ("3m4s", 184), ("4s", 4), ("0s", 0), ("2h", 7200)],
)
def test_antigravity_reset_countdown(tmp_path: Path, countdown: str, delay: int) -> None:
    now = datetime(2026, 11, 1, tzinfo=UTC)
    stdout = json.dumps(
        {
            "event": "result",
            "result": {"status": "ERROR", "error": f"Quota reached. Resets in {countdown}."},
        }
    )
    report = AntigravityAdapter("agy", now=lambda: now).report(run(tmp_path), 1, stdout, "")
    assert report.limit is not None
    assert report.limit.reset_at == now + timedelta(seconds=delay)


@pytest.mark.parametrize("countdown", ["soon", "", "2hours", "-3s", "2h30x", "999999999999999999h"])
def test_antigravity_unknown_reset_still_detects_the_limit(tmp_path: Path, countdown: str) -> None:
    stdout = json.dumps(
        {
            "event": "result",
            "result": {"status": "ERROR", "error": f"Quota reached. Resets in {countdown}."},
        }
    )
    report = AntigravityAdapter("agy").report(run(tmp_path), 1, stdout, "")
    assert report.limit is not None and report.limit.reset_at is None


# --- which model ran (seen live: each agent reports it somewhere else) --------------------------

LIST_OUTPUT = (
    "\x1b[36mno supported GPU (CPU only) | 125 GB RAM\x1b[0m\n\n"
    "  strata-q2_0            strata   66 GB  ctx 256k  \x1b[90mno fit   \x1b[0m  "
    "Qwen3.8-Flash-Next Q2_0 - 2-bit, fastest  (needs an NVIDIA or AMD GPU)\n"
    "  strata-iq3_s           strata   84 GB  ctx 256k  \x1b[32minstalled\x1b[0m  "
    "Qwen3.8-Flash-Next IQ3_S - 3.5-bit, best quality  (needs an NVIDIA or AMD GPU)\n"
    "  q38                    llama    18 GB  ctx 256k  \x1b[33mavailable\x1b[0m  "
    "Qwen3.8-27B Q4 - vision + thinking, dense (needs the GPU at full clock)\n"
)


def test_claude_reports_the_model_it_ran_on(tmp_path: Path) -> None:
    report = ClaudeAdapter("claude").report(
        run(tmp_path), 0, fixture("claude/first-run.ndjson"), ""
    )
    assert report.model == "claude-haiku-5-5"


def test_claudelocal_names_the_local_model_from_its_launcher(tmp_path: Path) -> None:
    adapter = ClaudeLocalAdapter(Path("claude.sh"), list_models=lambda: LIST_OUTPUT)
    adapter.invocation(run(tmp_path))
    stdout = "\n".join(
        [
            json.dumps({"type": "system", "subtype": "init", "model": "strata-iq3_s"}),
            json.dumps({"type": "result", "is_error": False, "session_id": "s1"}),
        ]
    )
    report = adapter.report(run(tmp_path), 0, stdout, "")
    assert report.model == "Qwen3.8-Flash-Next IQ3_S"


def test_claudelocal_keeps_an_unknown_model_id(tmp_path: Path) -> None:
    adapter = ClaudeLocalAdapter(Path("claude.sh"), list_models=lambda: "")
    stdout = json.dumps({"type": "system", "subtype": "init", "model": "mystery-7b"})
    assert adapter.report(run(tmp_path), 0, stdout, "").model == "mystery-7b"


def test_antigravity_reads_the_model_from_its_conversation_log(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    logs = profile / ".gemini" / "antigravity-cli" / "log"
    logs.mkdir(parents=True)
    (logs / "cli-20261030_100000.log").write_text('label="Old Model"\n', encoding="utf-8")
    newest = logs / "cli-20261030_155825.log"
    newest.write_text(
        "I1030 15:58:28 model_config_manager.go:363] Propagating selected model override to "
        'backend: label="Gemini 4 Argon (Medium)"\n'
        "Print mode: resuming conversation 5e8a6cfe-a43d-442e-a71f-b2ebc5cd5cce\n",
        encoding="utf-8",
    )
    import os

    os.utime(logs / "cli-20261030_100000.log", (1, 1))
    work = tmp_path / "work"
    work.mkdir()
    adapter = AntigravityAdapter("agy", env={"HOME": str(profile)})
    adapter.invocation(run(work))
    report = adapter.report(run(work), 0, fixture("antigravity/first-run.ndjson"), "")
    assert report.model == "Gemini 4 Argon (Medium)"


def test_claudelocal_matches_the_id_claude_code_reports_through_the_gateway(tmp_path: Path) -> None:
    # Seen live: ClaudeLocal's Claude Code reports "local-claude-strata-iq3_s", --list says
    # "strata-iq3_s".
    adapter = ClaudeLocalAdapter(Path("claude.sh"), list_models=lambda: LIST_OUTPUT)
    stdout = json.dumps({"type": "system", "subtype": "init", "model": "local-claude-strata-iq3_s"})
    assert adapter.report(run(tmp_path), 0, stdout, "").model == "Qwen3.8-Flash-Next IQ3_S"


def test_claudelocal_knows_its_model_before_any_run_reports_one() -> None:
    # The launcher serves the one installed model when no --model is given.
    adapter = ClaudeLocalAdapter(Path("claude.sh"), list_models=lambda: LIST_OUTPUT)
    assert adapter.default_model() == "Qwen3.8-Flash-Next IQ3_S"


def test_claudelocal_names_no_default_when_it_is_not_one_installed_model() -> None:
    two = LIST_OUTPUT.replace("\x1b[33mavailable\x1b[0m", "\x1b[32minstalled\x1b[0m")
    assert ClaudeLocalAdapter(Path("claude.sh"), list_models=lambda: two).default_model() is None
    assert ClaudeLocalAdapter(Path("claude.sh"), list_models=lambda: "").default_model() is None


def test_claude_stopped_by_its_budget_reports_the_budget_and_the_cost(tmp_path: Path) -> None:
    report = ClaudeAdapter("claude", budget_usd=0.001).report(
        run(tmp_path), 1, fixture("claude/budget-exhausted.ndjson"), ""
    )
    assert report.cut_off is not None
    assert report.cut_off.kind == "budget" and report.cut_off.limit == "$0.001"
    assert report.usage is not None and report.usage.cost_usd == 0.0064236
    assert report.limit is None and report.outcome is None
    assert report.session == "ea33890e-cf38-4af9-96d9-8716c564eb06"


def test_claude_failing_otherwise_is_not_a_budget_stop(tmp_path: Path) -> None:
    report = ClaudeAdapter("claude").report(run(tmp_path), 1, "", "No messages returned")
    assert report.cut_off is None
