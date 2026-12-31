"""Puts the real adapters together into a running manager."""

from __future__ import annotations

import json
import logging
import socket
import threading
import time
from collections.abc import Callable, Iterator, MutableMapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

from github_issue_worker.adapters.agent_version import version_of
from github_issue_worker.adapters.agents.antigravity import AntigravityAdapter
from github_issue_worker.adapters.agents.claude import ClaudeAdapter, ClaudeLocalAdapter
from github_issue_worker.adapters.agents.codex import CodexAdapter
from github_issue_worker.adapters.agents.command import CommandAdapter
from github_issue_worker.adapters.agents.copilot import CopilotAdapter
from github_issue_worker.adapters.disk import free_disk_gb
from github_issue_worker.adapters.gh_api import GhApi
from github_issue_worker.adapters.git_claims import GitClaimStore
from github_issue_worker.adapters.git_presence import GitPresenceStore
from github_issue_worker.adapters.history_evidence import HistoryEvidence
from github_issue_worker.adapters.home import account_home
from github_issue_worker.adapters.installations import EXECUTABLES, Unavailable, resolve
from github_issue_worker.adapters.memory import available_memory_gb
from github_issue_worker.adapters.process import run_invocation, terminate
from github_issue_worker.adapters.state_store import JsonStateStore
from github_issue_worker.adapters.verifier import Verifier
from github_issue_worker.adapters.workspace import Workspace, WorkspaceError
from github_issue_worker.application.account_sharing import AccountSharing
from github_issue_worker.application.coordinator import ClaimHandle, Coordinator
from github_issue_worker.application.disk_space import shortage
from github_issue_worker.application.dry_run import DryRunClaims, DryRunPresence
from github_issue_worker.application.github_host import GitHubHost
from github_issue_worker.application.history import HistoryStore, RunRecord
from github_issue_worker.application.housekeeping import Housekeeping
from github_issue_worker.application.issue_run import IssueRun, RunSettings, RunStopped, Verdict
from github_issue_worker.application.manager import (
    Manager,
    RepositoryWatch,
    WorkerSlot,
    first_line,
)
from github_issue_worker.application.pacing import Pacer
from github_issue_worker.application.poller import Poller, PollState
from github_issue_worker.application.repository_removal import release_repository
from github_issue_worker.application.repository_suggestions import writable_repositories
from github_issue_worker.application.status import when
from github_issue_worker.configuration import (
    Configuration,
    RepositorySettings,
    WorkerSettings,
    load,
    save,
)
from github_issue_worker.domain.area import Area
from github_issue_worker.domain.backlog import BacklogFilter
from github_issue_worker.domain.claim import ClaimPolicy, RunEntry
from github_issue_worker.domain.commit_message import DEFAULT_FORBIDDEN_WORDS, CommitGate
from github_issue_worker.domain.issue import Actor, Comment, Issue
from github_issue_worker.domain.login import ends_soon
from github_issue_worker.domain.model_name import display_model
from github_issue_worker.domain.presence import AccountPresence
from github_issue_worker.domain.quota import Pace, QuotaReading
from github_issue_worker.domain.run_limit import RunCutOff, duration_text
from github_issue_worker.domain.trust import is_trusted
from github_issue_worker.domain.work import RunKind
from github_issue_worker.ports.agents import (
    AgentAdapter,
    AgentRun,
    AuthenticatedAgent,
    AuthenticationStatus,
    Invocation,
    MeteredAgent,
    ObservableAgent,
    RunObservation,
    RunReport,
    TokenUsage,
)
from github_issue_worker.ports.claims import ClaimStore
from github_issue_worker.ports.github import GhUnavailable, GitHubError
from github_issue_worker.ports.presence import PresenceStore
from github_issue_worker.ports.repository import RepositoryHost
from github_issue_worker.watch_list import settings_for, watch_list, without

log = logging.getLogger(__name__)

OWNED_EVERY = timedelta(minutes=10)
"""How often the owners' repositories are listed (F1.7)."""
OWNED_RETRY = timedelta(minutes=1)
"""When they are listed again after GitHub could not be reached."""


def state_dir(home: Path) -> Path:
    return home / ".local" / "state" / "GitHubIssueWorker"


def log_dir(state: Path, repository: str, issue: int) -> Path:
    owner, name = repository.split("/", 1)
    return state / "logs" / owner / name / str(issue)


def cache_dir(home: Path) -> Path:
    return home / ".cache" / "GitHubIssueWorker"


def dry_run_dir(cache: Path) -> Path:
    """Where a dry run keeps what a real run keeps outside the cache (F10.4)."""
    return cache / "dry-run"


def remote_url(repository: str) -> str:
    """HTTPS, authenticated by gh's own login (see ``adapters.home``), so no SSH key is needed."""
    return f"https://github.com/{repository}.git"


@dataclass(frozen=True, slots=True)
class RepositoryRun:
    """The merged defaults and overrides one repository's runs use."""

    merge_method: str
    base_branch: str | None
    ci_repair_attempts: int
    run_timeout: float
    checks_timeout: float
    build: str | None
    test: str | None
    forbidden_words: tuple[str, ...] = DEFAULT_FORBIDDEN_WORDS
    max_prose_lines: int = 2
    split_issues: bool = True
    create_missing_labels: bool = False
    areas: tuple[Area, ...] = ()
    max_bundle: int = 1

    @property
    def merge_train(self) -> bool:
        return self.merge_method in ("train", "auto")

    @property
    def gate(self) -> CommitGate:
        return CommitGate(
            forbidden_words=self.forbidden_words, max_prose_lines=self.max_prose_lines
        )


def repository_run(config: Configuration, repository: RepositorySettings) -> RepositoryRun:
    defaults = config.defaults

    def pick(name: str) -> object:
        value = getattr(repository, name)
        return getattr(defaults, name) if value is None else value

    return RepositoryRun(
        merge_method=str(pick("merge_method")),
        base_branch=pick("base_branch"),  # type: ignore[arg-type]
        ci_repair_attempts=int(pick("ci_repair_attempts")),  # type: ignore[call-overload]
        run_timeout=pick("run_timeout").total_seconds(),  # type: ignore[attr-defined]
        checks_timeout=pick("checks_timeout").total_seconds(),  # type: ignore[attr-defined]
        build=pick("build"),  # type: ignore[arg-type]
        test=pick("test"),  # type: ignore[arg-type]
        forbidden_words=tuple(pick("forbidden_words")),  # type: ignore[arg-type]
        max_prose_lines=int(pick("max_prose_lines")),  # type: ignore[call-overload]
        split_issues=bool(pick("split_issues")),
        create_missing_labels=bool(pick("create_missing_labels")),
        areas=tuple(
            Area(
                area.label,
                paths=tuple(area.paths),
                worker=area.worker,
                instructions=(area.instructions or "").strip(),
                max_active_issues=area.max_active_issues,
            )
            for area in repository.areas
        ),
        max_bundle=repository.bundle.max or defaults.bundle.max,
    )


def backlog_filter(config: Configuration, repository: RepositorySettings) -> BacklogFilter:
    """The backlog limit and labels of a repository, each its own or the default (F2.9)."""
    defaults = config.defaults
    own, excluded = repository.backlog_labels, repository.backlog_exclude_labels
    return BacklogFilter.of(
        defaults.backlog_labels if own is None else own,
        defaults.backlog_exclude_labels if excluded is None else excluded,
        limit=repository.backlog_limit or defaults.backlog_limit,
    )


def merge_method(wanted: str, allowed: tuple[str, ...], host: RepositoryHost) -> str:
    """How a repository's pull requests are merged: ``train`` by its merge train, else the method
    the repository allows (F7.6, F7.9)."""
    if wanted == "auto":
        wanted = "train" if host.has_merge_train() else "squash"
    return wanted if wanted == "train" or wanted in allowed else allowed[0]


def make_adapter(
    worker: WorkerSettings, home: Path, now: Callable[[], datetime] | None = None
) -> AgentAdapter:
    resolved = resolve(worker, home)
    executable = str(resolved.executable)
    if resolved.local:
        return ClaudeLocalAdapter(resolved.executable, env=resolved.env)
    if worker.agent == "claude":
        return ClaudeAdapter(
            executable,
            env=resolved.env,
            budget_usd=worker.max_budget_usd_per_run,
            effort=worker.effort,
        )
    if worker.agent == "codex":
        return CodexAdapter(executable, env=resolved.env, effort=worker.effort)
    if worker.agent == "antigravity":
        return AntigravityAdapter(executable, env=resolved.env, now=now)
    if worker.agent == "copilot":
        return CopilotAdapter(executable, env=resolved.env, effort=worker.effort)
    if worker.agent == "command" and worker.command:
        return CommandAdapter(
            worker.command,
            executable=executable,
            env=resolved.env,
            limit_patterns=worker.limit_patterns,
            limit_exit_codes=worker.limit_exit_codes,
        )
    raise Unavailable(f"{worker.name}: the {worker.agent} adapter is not implemented yet")


def execute(
    adapter: AgentAdapter,
    run: AgentRun,
    timeout: float,
    log: Path | None = None,
    name: str | None = None,
    on_observation: Callable[[RunObservation], None] | None = None,
    on_usage: Callable[[TokenUsage], None] | None = None,
) -> RunReport:
    """One agent run. Its output streams to ``log``; ``name`` lets the UI stop it (F14.4).
    ``on_usage`` is told what the run used, also when it was stopped."""
    report: RunReport | None = None
    stderr = ""
    observed_run = run
    models: list[str] = []
    worked = False
    observation_failed = False

    def observe(stdout: str) -> None:
        nonlocal observed_run, worked, observation_failed
        if not isinstance(adapter, ObservableAgent):
            return
        try:
            signal = adapter.observe(observed_run, stdout)
            if signal.session:
                observed_run = replace(observed_run, session=signal.session)
            worked = worked or signal.worked
            if signal.worked:
                models.extend(model for model in signal.models if model not in models)
            if on_observation is not None:
                on_observation(signal)
        except (OSError, ValueError, KeyError, TypeError):
            if not observation_failed:
                logging.getLogger(__name__).warning(
                    "could not read live run observations", exc_info=True
                )
                observation_failed = True

    if log is not None:
        log.parent.mkdir(parents=True, exist_ok=True)
        log.touch(exist_ok=False)
        _write_log_metadata(log, name, report, stderr)
    try:
        invocation = adapter.invocation(run)
        invocation = Invocation(
            invocation.argv,
            invocation.cwd,
            invocation.stdin,
            dict(invocation.env),
            invocation.shell,
        )
        if on_observation is not None and isinstance(adapter, ObservableAgent):
            result = run_invocation(invocation, timeout, log=log, name=name, on_output=observe)
        else:
            result = run_invocation(invocation, timeout, log=log, name=name)
        stderr = result.stderr
        # Read reported usage even on timeout or stop, before deciding the workflow's outcome.
        report = adapter.report(run, result.exit_code, result.stdout, result.stderr)
        if on_usage is not None and report.usage is not None:
            on_usage(report.usage)
        models.extend(model for model in report.models if model not in models)
        report = replace(report, models=tuple(models), worked=worked or report.did_work)
        if result.killed:
            raise RunStopped("stopped by the maintainer")
        if result.timed_out:
            return replace(
                report,
                session=report.session or run.session,
                outcome=None,
                limit=None,
                usage=report.usage,
                error=f"timed out after {timeout:.0f} s",
                cut_off=RunCutOff("time", duration_text(timeout)),
            )
        return report
    finally:
        if log is not None:
            _write_log_metadata(log, name, report, stderr)


def _write_log_metadata(
    transcript: Path, worker: str | None, report: RunReport | None, stderr: str
) -> None:
    """Keep invocation metadata beside its transcript, outside the disposable worktree (F6.8)."""
    metadata = {
        "transcript": transcript.name,
        "worker": worker,
        "cost_usd": report.usage.cost_usd if report is not None and report.usage else None,
        "stderr": stderr,
    }
    path = transcript.with_suffix(".json")
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


class _PollStates(MutableMapping[str, PollState]):
    def __init__(self, state: JsonStateStore) -> None:
        self._state = state

    def __getitem__(self, key: str) -> PollState:
        return self._state.poll_state(key)

    def __setitem__(self, key: str, value: PollState) -> None:
        self._state.set_poll_state(key, value)

    def __delitem__(self, key: str) -> None:
        self._state.set_poll_state(key, PollState())

    def __iter__(self) -> Iterator[str]:
        return iter(())

    def __len__(self) -> int:
        return 0


def worker_version(worker: WorkerSettings, home: Path) -> str:
    """The version a worker's installation answers with (F15.9). A ``command`` or ``remote``
    worker is no agent CLI and is not asked; `Unavailable` says why an installation did not answer.
    """
    if worker.agent not in EXECUTABLES:
        return ""
    return version_of(resolve(worker, home))


def _switch(override: bool | None, default: bool) -> bool:
    """A repository's own setting, else the default's (F16.1)."""
    return default if override is None else override


@dataclass
class Runtime:
    config: Configuration
    home: Path
    api: GhApi
    state: JsonStateStore
    manager_id: str
    workspace: Workspace
    watches: dict[str, RepositoryWatch] = field(default_factory=dict)
    state_path: Path = Path("state.json")
    adapters: dict[str, AgentAdapter] = field(default_factory=dict)
    slots: list[WorkerSlot] = field(default_factory=list)
    configuration_lock: threading.RLock = field(default_factory=threading.RLock)
    _history_evidence: HistoryEvidence | None = field(default=None, init=False, repr=False)
    _sharing: AccountSharing | None = field(default=None, init=False, repr=False)
    _auth_checked: dict[str, float] = field(default_factory=dict, init=False, repr=False)
    _login_warned: dict[str, tuple[datetime, int]] = field(
        default_factory=dict, init=False, repr=False
    )
    """Per worker, the login end and the days left it was last logged with (F12.14)."""
    _version_checked: dict[str, float] = field(default_factory=dict, init=False, repr=False)
    probe: Callable[[WorkerSettings, Path], str] = worker_version
    """Proves a worker's installation exists and says its version; replaceable in tests."""
    dry_run: bool = False
    """Write nothing outside the cache and log each write left out (F10.4)."""
    owned: tuple[str, ...] = ()
    """What the account can write to, as last read for the owners' entries (F1.7)."""
    _owned_due: datetime | None = field(default=None, init=False, repr=False)
    """When that is read again; None until it was read."""
    free_disk: Callable[[], float] = lambda: float("inf")
    """The free space, in GB, where the clones and worktrees are."""
    available_memory: Callable[[], float] = available_memory_gb
    """This machine's available memory in GB; replaceable in tests."""
    _memory_low: bool = field(default=False, init=False, repr=False)
    log_root: Path | None = None
    """Where run transcripts go, when not beside the state (a dry run keeps them in the cache)."""

    def owned_repositories(self) -> tuple[str, ...]:
        """What the account can write to, read now when it never was."""
        if self._owned_due is None:
            self.owned = writable_repositories(self.api)
            self._owned_due = self.api.clock.now() + OWNED_EVERY
        return self.owned

    def _watch_list(self, config: Configuration) -> list[RepositorySettings]:
        return watch_list(config, self.owned_repositories() if config.owners else ())

    def refresh_repositories(self, manager: Manager) -> None:
        """Watch the owners' new repositories and leave those archived, gone or no longer writable.

        Nothing is written to one that left: its claims run out. It stays while a worker is on it.
        """
        now = self.api.clock.now()
        if not self.config.owners or (self._owned_due is not None and now < self._owned_due):
            return
        try:
            listed = writable_repositories(self.api)
        except (GitHubError, GhUnavailable) as error:
            log.warning("the owners' repositories could not be read: %s", first_line(error))
            self._owned_due = now + OWNED_RETRY
            return
        self._owned_due = now + OWNED_EVERY
        worked = {slot.current[0] for slot in self.slots if slot.busy and slot.current}
        self.owned = listed + tuple(n for n in self.owned if n in worked and n not in listed)
        wanted = {settings.repository: settings for settings in self._watch_list(self.config)}
        for name, watch in list(self.watches.items()):
            if name not in wanted:
                log.info("%s: archived, gone or no longer writable; not watched any more", name)
                manager.forget_repository(watch)
                self.watches.pop(name)
        for name, settings in wanted.items():
            if name not in self.watches:
                log.info("%s: found; watched from now on", name)
                manager.repositories.append(self.watch(settings))

    def watch(self, settings: RepositorySettings) -> RepositoryWatch:
        name = settings.repository
        if name not in self.watches:
            store: ClaimStore = GitClaimStore(
                lambda: self.workspace.clone(name), home=self.home, push_url=remote_url(name)
            )
            presence: PresenceStore = GitPresenceStore(
                lambda: self.workspace.clone(name), home=self.home, push_url=remote_url(name)
            )
            if self.dry_run:
                store, presence = DryRunClaims(store), DryRunPresence(presence)
            fleet = self.config.fleet
            coordinator = Coordinator(
                store,
                self.api.clock,
                ClaimPolicy(fleet.claim_validity, fleet.claim_grace, fleet.max_takeovers),
            )
            host = GitHubHost(self.api, name, dry_run=self.dry_run)
            run = repository_run(self.config, settings)
            watch = RepositoryWatch(
                name=name,
                host=host,
                coordinator=coordinator,
                store=store,
                presence=presence,
                mode=settings.mode or self.config.defaults.mode,
                issues=_switch(settings.issues, self.config.defaults.issues),
                pull_requests=_switch(settings.pull_requests, self.config.defaults.pull_requests),
                process_backlog=bool(
                    settings.process_backlog
                    if settings.process_backlog is not None
                    else self.config.defaults.process_backlog
                ),
                backlog=backlog_filter(self.config, settings),
                settings=run,
                merge_train=run.merge_train,
                max_bundle=run.max_bundle,
                base_branch=run.base_branch,
                areas=run.areas,
                max_active_issues_per_repository=(
                    settings.max_active_issues_per_repository
                    if settings.max_active_issues_per_repository is not None
                    else self.config.defaults.max_active_issues_per_repository
                ),
                priority=settings.priority or self.config.defaults.priority,
            )
            watch.coordinator = replace(coordinator, before_write=watch.require_access)
            host.before_write = watch.require_access
            self.watches[name] = watch
        return self.watches[name]

    def run_issue(
        self,
        watch: RepositoryWatch,
        slot: WorkerSlot,
        handle: ClaimHandle,
        issue: Issue,
        comments: tuple[Comment, ...],
        kind: RunKind,
    ) -> Verdict:
        watch.require_access()
        run = watch.settings
        assert isinstance(run, RepositoryRun)
        adapter = self.adapters[slot.group]
        if isinstance(adapter, ObservableAgent) and slot.worked is None:
            slot.worked = False
        info = watch.host.info()
        method = merge_method(run.merge_method, info.merge_methods, watch.host)

        def wait(seconds: float) -> None:
            watch.stopping.wait(seconds)

        def trusted(login: str) -> bool:
            return is_trusted(Actor(login), watch.host.role(login), self.config.trusted_users)

        return IssueRun(
            trusted=trusted,
            host=watch.host,
            workspace=self.workspace,
            coordinator=watch.coordinator,
            agent=lambda agent_run: self._observe(
                slot,
                execute(
                    adapter,
                    agent_run,
                    run.run_timeout,
                    log=self._new_log(slot, watch.name, issue.number),
                    name=slot.name,
                    on_observation=lambda observation: self._observe_signal(slot, observation),
                    on_usage=lambda usage: self._add_cost(slot, usage),
                ),
            ),
            verify=Verifier(
                build=run.build, test=run.test, timeout=run.run_timeout, name=slot.name
            ).verify,
            sessions=self.state.sessions(watch.name),
            clock=self.api.clock,
            sleep=wait,
            settings=RunSettings(
                worker=slot.name,
                model=slot.model,
                merge_method=method,
                base_branch=run.base_branch,
                ci_repair_attempts=run.ci_repair_attempts,
                checks_timeout=timedelta(seconds=run.checks_timeout),
                gate=run.gate,
                split_issues=run.split_issues,
                create_missing_labels=run.create_missing_labels,
                areas=run.areas,
            ),
            progress=lambda step: setattr(slot, "step", step),
            conflict_changed=lambda conflict: setattr(slot, "merge_conflict", conflict),
            blocked=lambda blocker: setattr(slot, "blocker", blocker),
            cancelled=watch.stopping.is_set,
            disk_shortage=self.disk_shortage,
        ).run(handle, issue, comments, kind)

    def disk_shortage(self) -> str:
        """Why the disk has no room for a run right now (F10.13); empty while it has."""
        needed = self.config.manager.min_free_disk_gb
        return shortage(self.free_disk(), needed) if needed else ""

    def _new_log(self, slot: WorkerSlot, repository: str, issue: int) -> Path:
        """Each agent run's output gets its own file, kept for the issue's log page."""
        stamp = self.api.clock.now().strftime("%Y%m%dT%H%M%S")
        path = (
            log_dir(self.log_root or self.state_path.parent, repository, issue)
            / f"{stamp}-{slot.name}-{uuid4().hex}.ndjson"
        )
        slot.log_path = path
        return path

    def _observe(self, slot: WorkerSlot, report: RunReport) -> RunReport:
        """Remember which model the run reported, for status, the log and the UI."""
        if report.authentication:
            self._set_auth(slot.group, report.authentication)
            self._auth_checked[slot.group] = time.monotonic()
        if report.did_work:
            slot.models.extend(model for model in report.models if model not in slot.models)
        self._observe_signal(
            slot,
            RunObservation(
                report.session,
                (report.model,) if report.model else (),
                report.did_work,
            ),
        )
        return report

    def _add_cost(self, slot: WorkerSlot, usage: TokenUsage) -> None:
        """An issue's run is several agent runs, each with a cost of its own."""
        if usage.cost_usd is not None:
            slot.cost_usd = (slot.cost_usd or 0.0) + usage.cost_usd

    def _observe_signal(self, slot: WorkerSlot, observation: RunObservation) -> None:
        slot.worked = slot.worked is True or observation.worked
        if observation.worked:
            slot.models.extend(model for model in observation.models if model not in slot.models)
        model = observation.models[-1] if observation.models else None
        if model and model != slot.observed_model:
            slot.observed_model = model
            self.state.set_model(slot.group, model)
            log.info("worker %s runs on %s", slot.name, display_model(model))

    def _set_auth(self, worker: str, detail: str | None) -> None:
        for slot in self.slots:
            if slot.group == worker:
                if slot.auth_error != detail:
                    log.info(
                        "worker %s: %s", slot.name, detail or "login restored; processing resumed"
                    )
                slot.auth_error = detail
                if detail:
                    slot.login_ends = None

    def _set_login_end(self, worker: str, status: AuthenticationStatus) -> None:
        """Show a login that ends within a week, and log it once for each day left (F12.14)."""
        now = self.api.clock.now()
        ends = status.ends_at if status.ends_at and ends_soon(status.ends_at, now) else None
        for slot in self.slots:
            if slot.group == worker:
                slot.login_ends = ends
        if ends is None:
            return
        warned = (ends, (ends - now).days)
        if self._login_warned.get(worker) != warned:
            self._login_warned[worker] = warned
            log.warning("worker %s: login ends %s. %s", worker, when(ends, now), status.detail)

    def refresh_auth(self) -> None:
        """Probe local sign-in state at most once a minute; never send a model prompt."""
        now = time.monotonic()
        self._refresh_versions(now)
        for worker, adapter in list(self.adapters.items()):
            if not isinstance(adapter, AuthenticatedAgent):
                continue
            last = self._auth_checked.get(worker)
            if last is not None and now - last < 60:
                continue
            self._auth_checked[worker] = now
            status = adapter.authentication()
            if status.authenticated is False:
                self._set_auth(worker, status.detail or "Sign-in required")
            elif status.authenticated is True:
                self._set_auth(worker, None)
                self._set_login_end(worker, status)

    def refresh_workers(self) -> None:
        """Before each pass: who is signed in, and on which version."""
        self.refresh_auth()

    def refresh_accounts(self, watches: list[RepositoryWatch]) -> None:
        """How many workers each account runs, after hearing what the other managers run."""
        self.sharing.refresh({w.name: w.presence for w in watches if w.presence is not None})
        self.pacer.refresh()

    @property
    def sharing(self) -> AccountSharing:
        if self._sharing is None:
            self._sharing = AccountSharing(self.manager_id, self._account_presence, self.api.clock)
        return self._sharing

    def _account_presence(self) -> dict[str, AccountPresence]:
        slots, paces = list(self.slots), self._paces()
        accounts = {}
        for account in dict.fromkeys([*paces, *(slot.account for slot in slots)]):
            running = sum(1 for slot in slots if slot.busy and slot.account == account)
            state = self.state.pace(account) if account in paces else None
            accounts[account] = AccountPresence(
                running=running,
                maximum=paces[account].maximum if account in paces else None,
                workers=state.workers if state else None,
                reading=state.readings[-1] if state and state.readings else None,
            )
        return accounts

    def worker_limit(self, account: str) -> int | None:
        """How many workers of the account may run here: what the other managers leave."""
        total = self.pacer.limit(account)
        return None if total is None else self.sharing.room(account, total)

    def reserve_worker(self, account: str) -> bool:
        """Whether a paced account has a worker left when the other managers are asked now."""
        return self.pacer.limit(account) is None or self.sharing.reserve(
            account, lambda: self.pacer.limit(account) or 0
        )

    @property
    def pacer(self) -> Pacer:
        return Pacer(
            self._paces, self._weekly_quota, self.state, self.api.clock, self.sharing.others
        )

    def _paces(self) -> dict[str, Pace]:
        return {
            name: Pace(
                account.workers.min,
                account.workers.max,
                account.use_up_before.earliest,
                account.use_up_before.latest,
            )
            for name, account in self.config.accounts.items()
            if account.workers.max is not None
        }

    def _weekly_quota(self, account: str, now: datetime) -> QuotaReading | None:
        """The first answer of a signed-in worker on the account whose agent can tell (F13.9)."""
        groups = dict.fromkeys(
            slot.group
            for slot in self.slots
            if slot.account == account and slot.available and not slot.auth_error
        )
        for group in groups:
            adapter = self.adapters.get(group)
            if isinstance(adapter, MeteredAgent) and (reading := adapter.weekly_quota(now)):
                return reading
        return None

    def memory_low(self) -> bool:
        """Whether too little memory is available for another run (F13.10); logged on change."""
        needed = self.config.manager.min_available_memory_gb
        available = self.available_memory() if needed else 0.0
        low = available < needed
        if low != self._memory_low:
            self._memory_low = low
            if low:
                log.warning(
                    "no new runs: %.1f GB memory available, %g GB needed", available, needed
                )
            else:
                log.info("enough memory available again; new runs start")
        return low

    def _refresh_versions(self, now: float) -> None:
        """At most once a minute per worker, so an agent that updated itself shows its new
        version; an unchanged executable costs one stat (F15.9)."""
        for worker in self.config.workers:
            last = self._version_checked.get(worker.name)
            if last is not None and now - last < 60:
                continue
            self._version_checked[worker.name] = now
            try:
                version = self.probe(worker, self.home)
            except Unavailable:
                continue  # unavailable is reported by the slot sync, not guessed here
            for slot in self.slots:
                if slot.group == worker.name and slot.version != version:
                    if slot.version:
                        log.info("worker %s: %s is now %s", slot.name, slot.version, version)
                    slot.version = version

    def _release_repository(self, watch: RepositoryWatch, manager: Manager | None) -> None:
        if manager is not None:
            pending = manager.stop_repository(watch)
            deadline = time.monotonic() + 60
            for name, finished in pending:
                while not finished.is_set():
                    # Confirm the named process still belongs to the repository being removed.
                    if any(
                        s.name == name and s.current and s.current[0] == watch.name
                        for s in manager.workers
                    ):
                        terminate(name)
                    if time.monotonic() >= deadline:
                        raise WorkspaceError(
                            f"{watch.name}: runs did not stop; removal can be retried"
                        )
                    finished.wait(0.05)
        if not self.workspace.has_clone(watch.name):
            # Claims are made through the local clone: without one this machine holds none here.
            return
        settings = watch.settings
        base = settings.base_branch if isinstance(settings, RepositoryRun) else None
        base = base or watch.host.info().default_branch
        release_repository(watch, self.manager_id, self.workspace, base)

    def remove_repository(
        self, repository: str, path: Path, manager: Manager | None = None
    ) -> None:
        """Acknowledge removal only after work is safe and claims are released (F1.4)."""
        with self.configuration_lock:
            current = load(path)
            watch = self.watches.get(repository)
            if watch is None and without(current, repository) is current:
                return
            watch = watch or self.watch(settings_for(current, repository))
            self._release_repository(watch, manager)
            # Re-read after draining work, preserving unrelated settings saved in the meantime.
            current = without(load(path), repository)
            save(current, path, dry_run=self.dry_run)
            if manager is not None:
                manager.forget_repository(watch)
            self.watches.pop(repository, None)
            self.config = current

    def apply(self, config: Configuration, manager: Manager) -> None:
        with self.configuration_lock:
            self._apply(config, manager)

    def _apply(self, config: Configuration, manager: Manager) -> None:
        """Apply a changed configuration without a restart (F0.7).

        Repositories and workers are added and removed, existing ones updated. A worker that is
        busy when it is removed finishes its current run first and then takes nothing new.
        """
        wanted = {settings.repository: settings for settings in self._watch_list(config)}
        for name, watch in list(self.watches.items()):
            if name not in wanted:
                self._release_repository(watch, manager)
                manager.forget_repository(watch)
                self.watches.pop(name, None)
        self.config = config
        manager.trusted_users = tuple(config.trusted_users)
        manager.order = config.fleet.order
        manager.manager_tags = frozenset(config.manager.tags)

        for name, settings in wanted.items():
            if name in self.watches:
                watch = self.watches[name]
                run = repository_run(config, settings)
                watch.settings = run
                watch.merge_train, watch.base_branch = run.merge_train, run.base_branch
                watch.areas = run.areas
                watch.max_bundle = run.max_bundle
                watch.mode = settings.mode or config.defaults.mode
                watch.issues = _switch(settings.issues, config.defaults.issues)
                watch.process_backlog = _switch(
                    settings.process_backlog, config.defaults.process_backlog
                )
                watch.backlog = backlog_filter(config, settings)
                watch.pull_requests = _switch(settings.pull_requests, config.defaults.pull_requests)
                policy = replace(watch.coordinator.policy, max_takeovers=config.fleet.max_takeovers)
                watch.coordinator = replace(watch.coordinator, policy=policy)
                watch.max_active_issues_per_repository = (
                    settings.max_active_issues_per_repository
                    if settings.max_active_issues_per_repository is not None
                    else config.defaults.max_active_issues_per_repository
                )
                watch.priority = settings.priority or config.defaults.priority
            else:
                watch = self.watch(settings)
                manager.repositories.append(watch)
                manager.prepare(watch)

        self.sync_slots()
        manager.workers = self.slots

    def sync_slots(self) -> None:
        """One slot per configured worker, each running one issue at a time (F12.11).

        Slots no longer wanted are dropped, or, while busy, finish their run and take nothing new.
        """
        wanted = {worker.name: worker for worker in self.config.workers}
        for slot in list(self.slots):
            if slot.name not in wanted:
                if slot.busy:
                    slot.enabled = False
                    slot.reason = "removed; finishing its current run"
                else:
                    self.slots.remove(slot)
        for worker in self.config.workers:
            try:
                self.adapters[worker.name] = make_adapter(
                    worker, self.home, now=lambda: self.api.clock.now()
                )
                version = self.probe(worker, self.home)
                available, reason = True, ""
                if worker.model is None and self.state.model(worker.name) is None:
                    default = getattr(self.adapters[worker.name], "default_model", None)
                    known = default() if callable(default) else None
                    if known:
                        self.state.set_model(worker.name, known)
            except Unavailable as unavailable:
                self.adapters.pop(worker.name, None)
                available, reason, version = False, str(unavailable), ""
                log.warning("worker %s is unavailable: %s", worker.name, unavailable)
            for name in (n for n, w in wanted.items() if w is worker):
                instance = next((s for s in self.slots if s.name == name), None)
                if instance is None:
                    instance = WorkerSlot(
                        name=name,
                        agent=worker.agent,
                        account=worker.account,
                        worker=worker.name,
                        observed_model=self.state.model(worker.name),
                    )
                    self.slots.append(instance)
                instance.agent, instance.account, instance.priority = (
                    worker.agent,
                    worker.account,
                    worker.priority,
                )
                instance.tags, instance.model, instance.worker = (
                    frozenset(worker.tags),
                    worker.model,
                    worker.name,
                )
                instance.available, instance.reason = available, reason
                instance.enabled = worker.enabled
                if version and instance.version and version != instance.version:
                    log.info("worker %s: %s is now %s", name, instance.version, version)
                instance.version = version
        configured = {worker.name for worker in self.config.workers}
        for name in list(self.adapters):
            if name not in configured and not any(s.group == name for s in self.slots):
                self.adapters.pop(name)

    def _sweep(self, watch: RepositoryWatch, mine: set[int], claimed: set[int]) -> None:
        Housekeeping(watch.host, self.workspace).sweep(mine, claimed)
        self.publish_history(watch)

    def publish_history(self, watch: RepositoryWatch) -> None:
        """Put this manager's runs the claims do not carry yet into them (F14.13).

        Runs that finished before the history was shared exist only in the local file; once in
        the claims, a manager on any machine counts them too.
        """
        known = set(watch.store.issues())
        busy = {
            slot.current[1]
            for slot in self.slots
            if slot.busy and slot.current and slot.current[0] == watch.name
        }
        entries: dict[int, list[RunEntry]] = {}
        for record in self.history.load():
            if record.repository != watch.name or record.issue not in known or record.issue in busy:
                continue
            if record.manager not in ("", self.manager_id):
                continue
            entries.setdefault(record.issue, []).append(
                RunEntry(
                    self.manager_id,
                    record.worker,
                    record.agent,
                    record.model,
                    record.kind,
                    record.verdict,
                    record.started,
                    record.finished,
                    active=record.active,
                    models=record.models,
                    issues=record.issues,
                    cost_usd=record.cost_usd,
                ),
            )
        for issue, runs in entries.items():
            stored = watch.store.read(issue) if busy else None
            if stored is not None and stored.claim.leader in busy:
                continue  # a write would take the claim from the run that works the bundle
            watch.coordinator.record_runs(issue, tuple(runs))

    @property
    def history(self) -> HistoryStore:
        if self._history_evidence is None:
            self._history_evidence = HistoryEvidence(
                self.state_path.parent / "logs", self.manager_id
            )
        return HistoryStore(
            self.state_path.parent / "history.jsonl",
            enrich=self._history_evidence.restore,
            dry_run=self.dry_run,
        )

    def record(self, run: RunRecord) -> None:
        """Keep a finished run, dated from the issue's first run since its last merge."""
        history = self.history
        started = history.issue_started(run.repository, run.issue, run.started)
        history.append(replace(run, issue_started=started))

    def manager(self) -> Manager:
        try:
            watched = self._watch_list(self.config)
        except (GitHubError, GhUnavailable) as error:
            log.warning("the owners' repositories could not be read: %s", first_line(error))
            watched = self.config.named
        for settings in watched:
            self.watch(settings)
        manager = Manager(
            manager_id=self.manager_id,
            manager_tags=frozenset(self.config.manager.tags),
            repositories=list(self.watches.values()),
            workers=self.slots,
            poll=Poller(self.api, self.api.clock).poll,
            poll_states=_PollStates(self.state),
            limits=self.state,
            clock=self.api.clock,
            trusted_users=tuple(self.config.trusted_users),
            run_issue=self.run_issue,
            spawn=lambda job: threading.Thread(target=job, daemon=True).start(),
            on_finished=self.record,
            sweep=self._sweep,
            clean=lambda watch, issue, branch: self.workspace.remove(watch.name, issue, branch),
            refresh_workers=self.refresh_workers,
            refresh_accounts=self.refresh_accounts,
            worker_limit=self.worker_limit,
            reserve=self.reserve_worker,
            memory_low=self.memory_low,
            disk_shortage=self.disk_shortage,
            order=self.config.fleet.order,
            paused=self.state.paused,
        )
        manager.refresh_repositories = lambda: self.refresh_repositories(manager)
        return manager


def build_runtime(
    config: Configuration,
    home: Path | None = None,
    state_path: Path | None = None,
    cache: Path | None = None,
    *,
    dry_run: bool = False,
) -> Runtime:
    home = home or account_home(config.manager.home)
    state_path = state_path or state_dir(home) / "state.json"
    state = JsonStateStore(state_path, dry_run=dry_run)
    cache = cache or cache_dir(home)
    runtime = Runtime(
        config=config,
        home=home,
        api=GhApi(home=home),
        state=state,
        manager_id=state.manager_id(config.manager.name or socket.gethostname()),
        workspace=Workspace(cache, remote_url, home, dry_run=dry_run),
        state_path=state_path,
        dry_run=dry_run,
        free_disk=lambda: free_disk_gb(cache),
        log_root=dry_run_dir(cache) if dry_run else None,
    )
    runtime.sync_slots()
    return runtime
