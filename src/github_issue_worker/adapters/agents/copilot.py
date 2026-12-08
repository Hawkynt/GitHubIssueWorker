"""The GitHub Copilot CLI (``copilot``) as an agent (F12.13).

Verified against Copilot CLI 1.0.115 (``tests/fixtures/copilot``):

- ``-p <prompt> --output-format json`` emits JSONL. ``session.start`` carries ``data.sessionId``,
  ``assistant.message`` and the ``tool.execution_*`` events name ``data.model``, a failure during
  the session is a ``session.error`` with ``data.message``, and the last line is a ``result`` with
  ``sessionId`` and ``exitCode``. A continued session (``--resume=<id>``) has no ``session.start``.
- A failure before the session starts (an unknown model, an effort the model does not take) is
  only ``Error: …`` on stderr, with exit code 1.
- The stream carries no token counts; ``--usage-output-file`` writes them when the session ends,
  for the whole session, so only a fresh session's file is this run's usage.
- ``--reasoning-effort`` takes none, minimal, low, medium, high, xhigh and max.
- The built-in GitHub MCP server acts as the signed-in account, so it is switched off, and deny
  rules (which win over ``--allow-all-tools``) keep ``git push`` and ``gh`` out.
- Rate limits are reported as text ("You've hit your rate limit.", "You've reached your weekly
  rate limit.", per ``copilot help limits``); none has been captured yet.
"""

from __future__ import annotations

import json
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

from github_issue_worker.adapters.agents import prepare, read_outcome
from github_issue_worker.ports.agents import (
    PROMPT_FILE,
    AgentRun,
    Invocation,
    RunObservation,
    RunReport,
    TokenUsage,
    UsageLimit,
)

USAGE_FILE = Path(".ghiw") / "copilot-usage.json"
"""Where ``--usage-output-file`` writes the session's token counts."""

_LIMIT = re.compile(
    r"rate.?limit|quota|premium requests?\b.*\b(?:limit|exhausted|exceeded|used up)|\b100% used\b",
    re.IGNORECASE,
)
_POINTER = (
    f"Read the file {PROMPT_FILE.as_posix()} in the current directory and carry out every "
    "instruction in it."
)
_DENIED = ("shell(git push)", "shell(gh:*)")
_WORK = frozenset(
    {
        "assistant.message",
        "assistant.message_delta",
        "assistant.reasoning",
        "tool.execution_start",
        "tool.execution_complete",
    }
)


class CopilotAdapter:
    kind = "copilot"

    def __init__(
        self,
        executable: str = "copilot",
        env: dict[str, str] | None = None,
        effort: str | None = None,
    ) -> None:
        self._executable = executable
        self._env = env or {}
        self._effort = effort

    def invocation(self, run: AgentRun) -> Invocation:
        prepare(run)
        usage = run.worktree / USAGE_FILE
        usage.unlink(missing_ok=True)
        argv = [
            self._executable,
            "-p",
            _POINTER,
            "--output-format",
            "json",
            "--allow-all-tools",
            "--allow-all-paths",
            "--no-ask-user",
            "--no-auto-update",
            "--disable-builtin-mcps",
        ]
        for rule in _DENIED:
            argv += ["--deny-tool", rule]
        argv += ["--usage-output-file", str(usage)]
        if run.session:
            argv.append(f"--resume={run.session}")
        if run.model:
            argv += ["--model", run.model]
        if self._effort:
            argv += ["--reasoning-effort", self._effort]
        return Invocation(argv=argv, cwd=run.worktree, env=self._env)

    def observe(self, run: AgentRun, stdout: str) -> RunObservation:
        session = run.session
        models: list[str] = []
        worked = False
        for event in _events(stdout):
            session = _session(event) or session
            kind = event.get("type")
            if kind in _WORK:
                worked = True
                model = (event.get("data") or {}).get("model")
                if isinstance(model, str) and model and model not in models:
                    models.append(model)
        return RunObservation(session, tuple(models), worked)

    def report(self, run: AgentRun, exit_code: int, stdout: str, stderr: str) -> RunReport:
        observed = self.observe(run, stdout)
        failures = [
            str((event.get("data") or {}).get("message") or "")
            for event in _events(stdout)
            if event.get("type") == "session.error"
        ]
        session = observed.session
        failed = exit_code != 0 or bool(failures)
        # Only a failed run can be limited: Copilot also warns at 50 to 95 % of a limit.
        messages = [m for m in failures if m] + [
            line.strip() for line in stderr.splitlines() if line.strip() and failed
        ]
        for message in messages:
            if _LIMIT.search(message):
                return RunReport(
                    session,
                    None,
                    limit=UsageLimit(message, None),
                    models=observed.models,
                    model=observed.models[-1] if observed.models else None,
                    worked=observed.worked,
                )

        usage = None if run.session else _usage(run.worktree / USAGE_FILE)
        outcome, problem = read_outcome(run.worktree)
        error = problem
        if failed:
            error = "; ".join(m for m in failures if m) or stderr.strip() or f"exit {exit_code}"
        report = RunReport(session, outcome, usage=usage, error=error)
        return replace(
            report,
            model=observed.models[-1] if observed.models else None,
            models=observed.models,
            worked=observed.worked or (error is None and outcome is not None),
        )


def _session(event: dict[str, Any]) -> str | None:
    if event.get("type") == "session.start":
        found = (event.get("data") or {}).get("sessionId")
    elif event.get("type") == "result":
        found = event.get("sessionId")
    else:
        return None
    return found if isinstance(found, str) and found else None


def _usage(path: Path) -> TokenUsage | None:
    """The token counts of ``--usage-output-file``, summed over its models; None if unreadable."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    metrics = data.get("modelMetrics") if isinstance(data, dict) else None
    if not isinstance(metrics, dict) or not metrics:
        return None
    input_tokens = output_tokens = 0
    for metric in metrics.values():
        counts = (metric.get("usage") if isinstance(metric, dict) else None) or {}
        if not isinstance(counts, dict):
            continue
        try:
            input_tokens += int(counts.get("inputTokens") or 0)
            output_tokens += int(counts.get("outputTokens") or 0)
        except (TypeError, ValueError):
            return None
    return TokenUsage(input_tokens, output_tokens)


def _events(stdout: str) -> list[dict[str, Any]]:
    events = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events
