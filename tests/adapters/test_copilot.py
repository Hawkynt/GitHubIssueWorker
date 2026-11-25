from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from github_issue_worker.adapters.agents.copilot import USAGE_FILE, CopilotAdapter
from github_issue_worker.ports.agents import AgentRun

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "copilot"
FIRST_SESSION = "56ebacb8-5462-42d0-8dbe-3fb6c0ee9213"


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def run(tmp_path: Path, session: str | None = None, model: str | None = None) -> AgentRun:
    return AgentRun(worktree=tmp_path, prompt="Fix issue 42.", session=session, model=model)


def write_outcome(tmp_path: Path) -> None:
    (tmp_path / ".ghiw").mkdir(exist_ok=True)
    (tmp_path / ".ghiw" / "outcome.json").write_text(
        '{"outcome":"done","summary":"Created hello.txt containing hi."}', encoding="utf-8"
    )


def option(argv: list[str], name: str) -> str:
    return argv[argv.index(name) + 1]


def test_given_model_and_effort_when_a_fresh_run_is_prepared_then_both_are_passed(
    tmp_path: Path,
) -> None:
    invocation = CopilotAdapter("copilot", effort="high").invocation(run(tmp_path, model="gpt-5"))
    argv = invocation.argv
    assert argv[0] == "copilot"
    assert option(argv, "--output-format") == "json"
    assert {"--allow-all-tools", "--allow-all-paths", "--no-ask-user"} <= set(argv)
    assert option(argv, "--model") == "gpt-5"
    assert option(argv, "--reasoning-effort") == "high"
    assert not any(arg.startswith("--resume") for arg in argv)
    assert invocation.cwd == tmp_path
    assert invocation.stdin == ""


def test_given_neither_model_nor_effort_when_a_run_is_prepared_then_neither_flag_is_passed(
    tmp_path: Path,
) -> None:
    argv = CopilotAdapter("copilot").invocation(run(tmp_path)).argv
    assert "--model" not in argv
    assert "--reasoning-effort" not in argv


def test_given_a_run_when_prepared_then_the_prompt_is_a_pointer_to_the_prompt_file(
    tmp_path: Path,
) -> None:
    argv = CopilotAdapter("copilot").invocation(run(tmp_path)).argv
    assert ".ghiw/prompt.md" in option(argv, "-p")
    assert (tmp_path / ".ghiw" / "prompt.md").read_text(encoding="utf-8") == "Fix issue 42."


def test_given_a_run_when_prepared_then_it_cannot_reach_github(tmp_path: Path) -> None:
    argv = CopilotAdapter("copilot").invocation(run(tmp_path)).argv
    assert "--disable-builtin-mcps" in argv
    denied = [argv[i + 1] for i, arg in enumerate(argv) if arg == "--deny-tool"]
    assert "shell(git push)" in denied
    assert "shell(gh:*)" in denied


def test_given_a_run_when_prepared_then_usage_goes_to_a_fresh_file_in_ghiw(
    tmp_path: Path,
) -> None:
    (tmp_path / USAGE_FILE).parent.mkdir(parents=True)
    (tmp_path / USAGE_FILE).write_text("{}", encoding="utf-8")
    argv = CopilotAdapter("copilot").invocation(run(tmp_path)).argv
    assert option(argv, "--usage-output-file") == str(tmp_path / USAGE_FILE)
    assert not (tmp_path / USAGE_FILE).exists()


def test_given_a_stored_session_when_a_continuation_is_prepared_then_it_resumes_it(
    tmp_path: Path,
) -> None:
    argv = CopilotAdapter("copilot").invocation(run(tmp_path, session="abc")).argv
    assert "--resume=abc" in argv


def test_given_a_captured_successful_run_when_reported_then_session_model_and_outcome_are_read(
    tmp_path: Path,
) -> None:
    write_outcome(tmp_path)
    report = CopilotAdapter("copilot").report(
        run(tmp_path), exit_code=0, stdout=fixture("first-run.ndjson"), stderr=""
    )
    assert report.session == FIRST_SESSION
    assert report.model == "gpt-6-luna"
    assert report.models == ("gpt-6-luna",)
    assert report.outcome is not None and report.outcome.kind == "done"
    assert report.limit is None and report.error is None
    assert report.worked is True


def test_given_the_usage_file_when_a_fresh_run_is_reported_then_its_tokens_are_the_usage(
    tmp_path: Path,
) -> None:
    write_outcome(tmp_path)
    shutil.copy(FIXTURES / "usage-output.json", tmp_path / USAGE_FILE)
    report = CopilotAdapter("copilot").report(
        run(tmp_path), exit_code=0, stdout=fixture("first-run.ndjson"), stderr=""
    )
    assert report.usage is not None
    assert (report.usage.input_tokens, report.usage.output_tokens) == (54770, 108)


@pytest.mark.parametrize(
    "content",
    [
        "",
        "not json",
        "[]",
        '{"modelMetrics": 3}',
        '{"modelMetrics": {"m": {"usage": {"inputTokens": "x"}}}}',
    ],
)
def test_given_an_unreadable_usage_file_when_reported_then_there_is_no_usage(
    tmp_path: Path, content: str
) -> None:
    write_outcome(tmp_path)
    (tmp_path / USAGE_FILE).write_text(content, encoding="utf-8")
    report = CopilotAdapter("copilot").report(
        run(tmp_path), exit_code=0, stdout=fixture("first-run.ndjson"), stderr=""
    )
    assert report.usage is None
    assert report.error is None


def test_given_a_resumed_run_when_reported_then_the_session_comes_from_the_result(
    tmp_path: Path,
) -> None:
    write_outcome(tmp_path)
    shutil.copy(FIXTURES / "usage-output.json", tmp_path / USAGE_FILE)
    report = CopilotAdapter("copilot").report(
        run(tmp_path, session="old"), exit_code=0, stdout=fixture("resume.ndjson"), stderr=""
    )
    assert report.session == FIRST_SESSION
    assert report.model == "gpt-6-luna"
    assert report.usage is None  # the file covers the whole session, not this run


def test_given_no_outcome_file_when_reported_then_it_is_an_error(tmp_path: Path) -> None:
    report = CopilotAdapter("copilot").report(
        run(tmp_path), exit_code=0, stdout=fixture("first-run.ndjson"), stderr=""
    )
    assert report.outcome is None
    assert report.error is not None and "outcome" in report.error


def test_given_a_rate_limit_when_reported_then_it_is_a_usage_limit(tmp_path: Path) -> None:
    report = CopilotAdapter("copilot").report(
        run(tmp_path), exit_code=1, stdout=fixture("usage-limit.ndjson"), stderr=""
    )
    assert report.limit is not None
    assert "weekly rate limit" in report.limit.message
    assert report.limit.reset_at is None
    assert report.outcome is None and report.error is None
    assert report.worked is False


@pytest.mark.parametrize(
    "message",
    [
        "Error: You've hit the rate limit for this model.",
        "Error: You've hit your session rate limit.",
        "Error: You've hit your rate limit.",
        "Error: You have exceeded your premium request quota.",
        "Error: Plan: 100% used, resets Dec 1",
    ],
)
def test_given_limit_text_only_on_stderr_when_reported_then_it_is_a_usage_limit(
    tmp_path: Path, message: str
) -> None:
    report = CopilotAdapter("copilot").report(run(tmp_path), exit_code=1, stdout="", stderr=message)
    assert report.limit is not None and report.limit.message == message


def test_given_a_session_error_when_reported_then_it_is_an_error_not_a_limit(
    tmp_path: Path,
) -> None:
    report = CopilotAdapter("copilot").report(
        run(tmp_path), exit_code=1, stdout=fixture("model-error.ndjson"), stderr=""
    )
    assert report.limit is None
    assert report.error is not None and "is not available" in report.error
    assert report.session == "297a20af-10a0-4284-8cd5-9fc824f4b2b3"


def test_given_a_startup_failure_on_stderr_when_reported_then_it_is_that_error(
    tmp_path: Path,
) -> None:
    report = CopilotAdapter("copilot").report(
        run(tmp_path),
        exit_code=1,
        stdout=fixture("model-unavailable.ndjson"),
        stderr=fixture("model-unavailable.stderr"),
    )
    assert report.limit is None
    assert report.error == 'Error: Model "no-such-model" is not available.'


def test_given_a_non_zero_exit_without_any_message_when_reported_then_the_exit_code_is_the_error(
    tmp_path: Path,
) -> None:
    report = CopilotAdapter("copilot").report(run(tmp_path), exit_code=3, stdout="", stderr="")
    assert report.limit is None and report.error == "exit 3"


def test_given_unparsable_lines_when_observed_then_they_are_skipped(tmp_path: Path) -> None:
    stdout = "garbage\n[1]\n{broken\n" + fixture("first-run.ndjson")
    observed = CopilotAdapter("copilot").observe(run(tmp_path), stdout)
    assert observed.session == FIRST_SESSION
    assert observed.models == ("gpt-6-luna",)
    assert observed.worked is True


def test_given_only_the_session_start_when_observed_then_nothing_has_worked_yet(
    tmp_path: Path,
) -> None:
    first_line = fixture("first-run.ndjson").splitlines()[0]
    observed = CopilotAdapter("copilot").observe(run(tmp_path), first_line)
    assert observed.session == FIRST_SESSION
    assert observed.worked is False and observed.models == ()


def test_given_a_limit_warning_on_a_successful_run_when_reported_then_it_is_no_limit(
    tmp_path: Path,
) -> None:
    write_outcome(tmp_path)
    warning = "You've used over 75% of your weekly rate limit. Your limit resets in 2 days."
    report = CopilotAdapter("copilot").report(
        run(tmp_path), exit_code=0, stdout=fixture("first-run.ndjson"), stderr=warning
    )
    assert report.limit is None and report.error is None
    assert report.outcome is not None and report.outcome.kind == "done"
