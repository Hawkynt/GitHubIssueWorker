"""The agent adapter contract (F12.1): how to start an agent, and what its output means.

An adapter is split in two pure halves so it can be tested against captured vendor output without
running anything: `invocation` says what to start, `report` reads what came back.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Protocol, runtime_checkable

from github_issue_worker.domain.outcome import Outcome
from github_issue_worker.domain.quota import QuotaReading
from github_issue_worker.domain.run_limit import RunCutOff

OUTCOME_FILE = Path(".ghiw") / "outcome.json"
PROMPT_FILE = Path(".ghiw") / "prompt.md"
JOURNAL_FILE = Path(".ghiw") / "journal.md"


@dataclass(frozen=True, slots=True)
class AgentRun:
    worktree: Path
    prompt: str
    session: str | None = None
    model: str | None = None


@dataclass(frozen=True, slots=True)
class Invocation:
    argv: list[str]
    cwd: Path
    stdin: str = ""
    env: Mapping[str, str] = field(default_factory=dict)
    """Variables to set on top of the scrubbed environment."""
    shell: bool = False
    """``argv[0]`` is one command line for the platform's shell, passed to it verbatim."""


@dataclass(frozen=True, slots=True)
class UsageLimit:
    message: str
    reset_at: datetime | None


@dataclass(frozen=True, slots=True)
class TokenUsage:
    input_tokens: int
    output_tokens: int
    cost_usd: float | None = None


@dataclass(frozen=True, slots=True)
class RunReport:
    session: str | None
    outcome: Outcome | None
    limit: UsageLimit | None = None
    usage: TokenUsage | None = None
    error: str | None = None
    utilization: float | None = None
    """The share of the account's current usage window that is used up, when the agent says."""
    model: str | None = None
    """The model the run actually used, as far as the agent reveals it."""
    cut_off: RunCutOff | None = None
    """The run was stopped by `runTimeout` or its budget (F6.7): park the issue, do not retry."""
    worked: bool | None = None
    """Actual response/tool activity; None means the adapter cannot distinguish a quota probe."""
    models: tuple[str, ...] = ()
    """Distinct models observed during this invocation, in first-observed order."""
    authentication: str | None = None
    """Sign-in or credential failure, distinct from an issue failure or exhausted quota."""

    @property
    def did_work(self) -> bool:
        return (
            self.worked
            if self.worked is not None
            else self.limit is None and self.authentication is None
        )


@dataclass(frozen=True, slots=True)
class AuthenticationStatus:
    authenticated: bool | None
    detail: str = ""
    """What to do when signed out, or before the login ends."""
    ends_at: datetime | None = None
    """When the present login ends; None when the agent does not say."""


@runtime_checkable
class AuthenticatedAgent(Protocol):
    def authentication(self) -> AuthenticationStatus:
        """Read the installation's sign-in status without submitting a model prompt."""
        ...


@runtime_checkable
class MeteredAgent(Protocol):
    def weekly_quota(self, now: datetime) -> QuotaReading | None:
        """How much of the account's week is used, without a model prompt; None if unknown."""
        ...


@dataclass(frozen=True, slots=True)
class RunObservation:
    session: str | None = None
    models: tuple[str, ...] = ()
    worked: bool = False


@runtime_checkable
class ObservableAgent(Protocol):
    def observe(self, run: AgentRun, stdout: str) -> RunObservation:
        """Read complete new output lines and the session's native model metadata."""
        ...


class AgentAdapter(Protocol):
    kind: str

    def invocation(self, run: AgentRun) -> Invocation:
        """What to start for ``run``. May prepare files under the worktree's ``.ghiw``."""
        ...

    def report(self, run: AgentRun, exit_code: int, stdout: str, stderr: str) -> RunReport:
        """What the finished process means."""
        ...
