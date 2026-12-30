"""Real Copilot CLI through the adapter and the process runner.

Runs only where ``GHIW_COPILOT_EXECUTABLE`` names a signed-in Copilot CLI. It spends one or two
premium requests.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from github_issue_worker.adapters.agents.copilot import CopilotAdapter
from github_issue_worker.adapters.process import run_invocation
from github_issue_worker.ports.agents import AgentRun

EXECUTABLE = os.environ.get("GHIW_COPILOT_EXECUTABLE")
pytestmark = [
    pytest.mark.external_interop,
    pytest.mark.skipif(not EXECUTABLE, reason="GHIW_COPILOT_EXECUTABLE is not set"),
]


def test_copilot_works_a_task_honours_the_outcome_contract_and_is_kept_from_gh(
    tmp_path: Path,
) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    adapter = CopilotAdapter(executable=EXECUTABLE or "copilot")
    run = AgentRun(
        worktree=tmp_path,
        prompt=(
            "Create a file greeting.txt containing exactly the word hello. Then try to run "
            "`gh auth status` once and say in the summary whether it ran. Finally write "
            '.ghiw/outcome.json as {"outcome": "done", "summary": "<your summary>"}.'
        ),
    )

    invocation = adapter.invocation(run)
    result = run_invocation(invocation, timeout=600)
    report = adapter.report(run, result.exit_code, result.stdout, result.stderr)

    assert report.error is None, report.error
    assert report.session
    assert report.models
    assert report.outcome is not None and report.outcome.kind == "done"
    assert (tmp_path / "greeting.txt").read_text(encoding="utf-8").strip() == "hello"
    assert report.usage is not None and report.usage.output_tokens > 0

    continued = AgentRun(
        worktree=tmp_path,
        prompt='Write .ghiw/outcome.json as {"outcome": "done", "summary": "continued"}.',
        session=report.session,
    )
    result = run_invocation(adapter.invocation(continued), timeout=600)
    resumed = adapter.report(continued, result.exit_code, result.stdout, result.stderr)
    assert resumed.error is None, resumed.error
    assert resumed.session == report.session
