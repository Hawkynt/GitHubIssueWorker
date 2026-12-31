from __future__ import annotations

import json
import stat
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import github_issue_worker.wiring as wiring
from github_issue_worker.adapters.state_store import JsonStateStore
from github_issue_worker.application.coordinator import Coordinator
from github_issue_worker.application.github_host import GitHubHost
from github_issue_worker.application.manager import RepositoryWatch, WorkerSlot
from github_issue_worker.configuration import (
    Configuration,
    RepositorySettings,
    WorkerSettings,
    parse,
)
from github_issue_worker.domain.claim import ClaimPolicy, Holder
from github_issue_worker.domain.commit_message import DEFAULT_FORBIDDEN_WORDS, CommitGate, Rule
from github_issue_worker.domain.issue import Actor, Issue
from github_issue_worker.domain.outcome import Outcome
from github_issue_worker.domain.quota import QuotaReading
from github_issue_worker.domain.work import RunKind
from github_issue_worker.ports.agents import AgentRun, Invocation, RunReport
from github_issue_worker.wiring import Runtime, make_adapter, merge_method, repository_run
from tests.application.run_fakes import FakeHost, FakeWorkspace
from tests.fakes import FakeClock, InMemoryClaimStore, InMemoryPresence


def executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def claude_worker(installation: dict[str, str], budget: float | None) -> WorkerSettings:
    body: dict[str, object] = {
        "name": "w",
        "agent": "claude",
        "account": "a",
        "installation": installation,
    }
    if budget is not None:
        body["maxBudgetUsdPerRun"] = budget
    return parse(json.dumps({"accounts": {"a": {}}, "workers": [body]})).workers[0]


def argv(worker: WorkerSettings, tmp_path: Path) -> list[str]:
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    run = AgentRun(worktree=worktree, prompt="Fix issue 5.")
    return make_adapter(worker, tmp_path).invocation(run).argv


def test_a_claude_worker_s_budget_reaches_its_runs(tmp_path: Path) -> None:
    claude = executable(tmp_path / "bin" / "claude")
    worker = claude_worker({"type": "executable", "path": str(claude)}, 2.5)
    args = argv(worker, tmp_path)
    assert args[args.index("--max-budget-usd") + 1] == "2.5"


def test_a_claude_worker_without_a_budget_runs_without_one(tmp_path: Path) -> None:
    claude = executable(tmp_path / "bin" / "claude")
    worker = claude_worker({"type": "executable", "path": str(claude)}, None)
    assert "--max-budget-usd" not in argv(worker, tmp_path)


def test_a_claudelocal_worker_gets_no_budget_flag(tmp_path: Path) -> None:
    executable(tmp_path / "ClaudeLocal" / "claude.sh")
    executable(tmp_path / "ClaudeLocal" / "Claude.bat")
    worker = claude_worker({"type": "claudelocal", "root": str(tmp_path / "ClaudeLocal")}, 2.5)
    assert "--max-budget-usd" not in argv(worker, tmp_path)


def effort_worker(agent: str, installation: dict[str, str], effort: str) -> WorkerSettings:
    body = {"name": "w", "agent": agent, "account": "a", "installation": installation}
    body["effort"] = effort
    return parse(json.dumps({"accounts": {"a": {}}, "workers": [body]})).workers[0]


def test_given_a_claude_worker_with_an_effort_when_it_runs_then_claude_gets_it(
    tmp_path: Path,
) -> None:
    claude = executable(tmp_path / "bin" / "claude")
    worker = effort_worker("claude", {"type": "executable", "path": str(claude)}, "xhigh")
    args = argv(worker, tmp_path)
    assert args[args.index("--effort") + 1] == "xhigh"


def test_given_a_codex_worker_with_an_effort_when_it_runs_then_codex_gets_it(
    tmp_path: Path,
) -> None:
    codex = executable(tmp_path / "bin" / "codex")
    worker = effort_worker("codex", {"type": "executable", "path": str(codex)}, "minimal")
    assert "model_reasoning_effort=minimal" in argv(worker, tmp_path)


def test_given_a_claudelocal_worker_with_an_effort_when_it_runs_then_it_is_ignored(
    tmp_path: Path,
) -> None:
    executable(tmp_path / "ClaudeLocal" / "claude.sh")
    executable(tmp_path / "ClaudeLocal" / "Claude.bat")
    worker = effort_worker(
        "claude", {"type": "claudelocal", "root": str(tmp_path / "ClaudeLocal")}, "high"
    )
    assert "--effort" not in argv(worker, tmp_path)


def test_given_an_antigravity_worker_with_an_effort_when_it_runs_then_it_is_ignored(
    tmp_path: Path,
) -> None:
    agy = executable(tmp_path / "bin" / "agy")
    worker = effort_worker("antigravity", {"type": "executable", "path": str(agy)}, "high")
    args = argv(worker, tmp_path)
    assert "--effort" not in args and not any("effort" in arg for arg in args)


def copilot_worker(tmp_path: Path, **extra: object) -> WorkerSettings:
    copilot = executable(tmp_path / "bin" / "copilot")
    body: dict[str, object] = {
        "name": "w",
        "agent": "copilot",
        "account": "a",
        "installation": {"type": "executable", "path": str(copilot)},
        **extra,
    }
    return parse(json.dumps({"accounts": {"a": {}}, "workers": [body]})).workers[0]


def test_given_a_copilot_worker_with_effort_when_wired_then_its_runs_carry_the_effort(
    tmp_path: Path,
) -> None:
    worker = copilot_worker(tmp_path, effort="xhigh")
    assert make_adapter(worker, tmp_path).kind == "copilot"
    args = argv(worker, tmp_path)
    assert args[0] == str(tmp_path / "bin" / "copilot")
    assert args[args.index("--reasoning-effort") + 1] == "xhigh"


def test_given_a_copilot_worker_without_effort_when_wired_then_its_runs_carry_none(
    tmp_path: Path,
) -> None:
    assert "--reasoning-effort" not in argv(copilot_worker(tmp_path), tmp_path)


def command_worker(
    installation: dict[str, object] | None = None, **extra: object
) -> WorkerSettings:
    body: dict[str, object] = {
        "name": "w",
        "agent": "command",
        "account": "a",
        "command": ["mycli", "--message", "{prompt}"],
        **extra,
    }
    if installation:
        body["installation"] = installation
    return parse(json.dumps({"accounts": {"a": {}}, "workers": [body]})).workers[0]


def test_a_command_worker_runs_its_template_with_the_program_found_on_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Windows finds a program on PATH only by a PATHEXT extension.
    mycli = executable(tmp_path / "bin" / ("mycli.cmd" if sys.platform == "win32" else "mycli"))
    monkeypatch.setenv("PATH", str(mycli.parent))
    worker = command_worker(limitExitCodes=[75], limitPatterns=["quota"])
    adapter = make_adapter(worker, tmp_path)
    assert adapter.kind == "command"
    program, *arguments = argv(worker, tmp_path)
    assert Path(program).name.lower() == mycli.name.lower()
    assert arguments == ["--message", "Fix issue 5."]
    run = AgentRun(worktree=tmp_path, prompt="x")
    assert adapter.report(run, 75, "", "").limit is not None
    assert adapter.report(run, 1, "", "quota gone").limit is not None


def test_a_command_worker_with_an_executable_installation_gets_its_path_and_env(
    tmp_path: Path,
) -> None:
    tool = executable(tmp_path / "opt" / "mycli-1.2")
    worker = command_worker({"type": "executable", "path": str(tool), "env": {"MYCLI_HOME": "/p"}})
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    invocation = make_adapter(worker, tmp_path).invocation(AgentRun(worktree, "Fix issue 5."))
    assert invocation.argv == [str(tool), "--message", "Fix issue 5."]
    assert invocation.env == {"MYCLI_HOME": "/p"}


def test_a_command_worker_whose_program_is_missing_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(wiring.Unavailable, match="mycli"):
        make_adapter(command_worker(), tmp_path)


class _DummyAdapter:
    def invocation(self, run: AgentRun) -> Invocation:
        return Invocation(argv=("true",), cwd=run.worktree)

    def report(self, run: AgentRun, exit_code: int, stdout: str, stderr: str) -> RunReport:
        return RunReport(session="s1", outcome=Outcome("done", "Done."))


def _run_commit_through_wired_issue_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    config_data: dict[str, object],
    repository: str,
    commit_message: str,
) -> tuple[str, list[str]]:
    config = parse(json.dumps(config_data))
    repo_settings = next(
        (r for r in config.repositories if r.repository == repository),
        RepositorySettings(repository=repository),
    )
    clock = FakeClock(datetime(2026, 10, 30, 12, 0, tzinfo=UTC))
    store = InMemoryClaimStore()
    coordinator = Coordinator(store, clock, ClaimPolicy(timedelta(days=7), timedelta(days=1)))
    issue = Issue(
        9,
        "Configurable commit gate",
        "Allow per-repository forbiddenWords.",
        "open",
        Actor("Hawkynt"),
        frozenset(),
        False,
        clock.now(),
        clock.now(),
    )
    host = FakeHost(repository=repository, issues={9: issue})
    workspace = FakeWorkspace(tmp_path)
    workspace.head_listener = lambda branch, sha: host.head_of.__setitem__(branch, sha)
    host.link_listener = workspace.remote.__setitem__
    watch = RepositoryWatch(
        name=repository,
        host=host,
        coordinator=coordinator,
        store=store,
        settings=repository_run(config, repo_settings),
    )
    slot = WorkerSlot(name="w", agent="codex", account="a")
    handle = coordinator.claim(9, Holder("office-pc", "w"), branch="issue/9-gate")
    assert handle is not None

    prompts: list[str] = []

    def fake_execute(adapter: object, run: AgentRun, timeout: float, **_: object) -> RunReport:
        if "## This run: understand the issue" in run.prompt:
            # The understanding run comes first and changes nothing (F4.5).
            return RunReport(
                session="s1", outcome=Outcome("done", "Understood.", restatement="Restated.")
            )
        prompts.append(run.prompt)
        workspace.trees[9] = []
        if len(prompts) == 1:
            workspace.add_commit(9, commit_message)
        else:
            workspace.add_commit(9, "+ clean subject\n\nClean body without forbidden terms.")
        return RunReport(
            session="s1",
            outcome=Outcome(
                "done",
                "Done.",
                scenarios=("Given a commit When checked Then gated",),
                labels=("enhancement",),
            ),
        )

    monkeypatch.setattr(wiring, "execute", fake_execute)
    runtime = Runtime(
        config=config,
        home=tmp_path,
        api=None,  # type: ignore[arg-type]
        state=JsonStateStore(tmp_path / "state.json"),
        manager_id="office-pc",
        workspace=workspace,  # type: ignore[arg-type]
        watches={repository: watch},
        adapters={"w": _DummyAdapter()},
        slots=[slot],
    )
    object.__setattr__(runtime, "api", type("_Api", (), {"clock": clock})())
    verdict = runtime.run_issue(watch, slot, handle, issue, (), RunKind.FIRST)
    return verdict.kind, prompts


def test_leaving_forbidden_words_out_builds_the_commit_gate_with_default_forbidden_words(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = parse('{"repositories": [{"repository": "Hawkynt/ShiftDiff"}]}')
    run = repository_run(config, config.repositories[0])
    assert run.forbidden_words == DEFAULT_FORBIDDEN_WORDS
    assert run.gate == CommitGate(forbidden_words=DEFAULT_FORBIDDEN_WORDS)

    verdict, prompts = _run_commit_through_wired_issue_run(
        tmp_path,
        monkeypatch,
        {"repositories": [{"repository": "Hawkynt/ShiftDiff"}]},
        "Hawkynt/ShiftDiff",
        "+ add claude adapter\n\nWire the claude command line.",
    )
    assert verdict == "merged"
    assert len(prompts) == 2
    assert "ai-trace" in prompts[1]


def test_defaults_forbidden_words_builds_the_commit_gate_for_repositories_without_an_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw: dict[str, object] = {
        "defaults": {"forbiddenWords": ["customtrace"]},
        "repositories": [{"repository": "Hawkynt/ShiftDiff"}],
    }
    config = parse(json.dumps(raw))
    run = repository_run(config, config.repositories[0])
    assert run.forbidden_words == ("customtrace",)
    assert run.gate == CommitGate(forbidden_words=("customtrace",))

    verdict, prompts = _run_commit_through_wired_issue_run(
        tmp_path,
        monkeypatch,
        raw,
        "Hawkynt/ShiftDiff",
        "+ add claude adapter\n\nWire the claude command line.",
    )
    assert verdict == "merged"
    assert len(prompts) == 1

    verdict_blocked, prompts_blocked = _run_commit_through_wired_issue_run(
        tmp_path / "blocked",
        monkeypatch,
        raw,
        "Hawkynt/ShiftDiff",
        "+ add customtrace support\n\nMention customtrace in the body.",
    )
    assert verdict_blocked == "merged"
    assert len(prompts_blocked) == 2
    assert "customtrace" in prompts_blocked[1]


def test_per_repository_forbidden_words_overrides_defaults_when_building_the_commit_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw: dict[str, object] = {
        "defaults": {"forbiddenWords": ["claude", "agents?"]},
        "repositories": [
            {"repository": "Hawkynt/ShiftDiff"},
            {"repository": "Hawkynt/GitHubIssueWorker", "forbiddenWords": []},
        ],
    }
    config = parse(json.dumps(raw))
    default_repo_run = repository_run(config, config.repositories[0])
    override_repo_run = repository_run(config, config.repositories[1])
    assert default_repo_run.forbidden_words == ("claude", "agents?")
    assert override_repo_run.forbidden_words == ()
    assert override_repo_run.gate == CommitGate(forbidden_words=())

    verdict, prompts = _run_commit_through_wired_issue_run(
        tmp_path,
        monkeypatch,
        raw,
        "Hawkynt/GitHubIssueWorker",
        "+ add claude agent adapter\n\nWire the claude and codex agents.",
    )
    assert verdict == "merged"
    assert len(prompts) == 1


def test_create_missing_labels_defaults_off_and_a_repository_override_turns_it_on() -> None:
    raw: dict[str, object] = {
        "repositories": [
            {"repository": "Hawkynt/ShiftDiff"},
            {"repository": "Hawkynt/GitHubIssueWorker", "createMissingLabels": True},
        ]
    }
    config = parse(json.dumps(raw))
    assert repository_run(config, config.repositories[0]).create_missing_labels is False
    assert repository_run(config, config.repositories[1]).create_missing_labels is True


def test_create_missing_labels_on_by_default_is_overridden_off_by_a_repository() -> None:
    raw: dict[str, object] = {
        "defaults": {"createMissingLabels": True},
        "repositories": [{"repository": "Hawkynt/ShiftDiff", "createMissingLabels": False}],
    }
    config = parse(json.dumps(raw))
    assert repository_run(config, config.repositories[0]).create_missing_labels is False


@pytest.mark.parametrize(
    "trace_line",
    [
        "An AI wrote this.",
        "Generated with a tool.",
        "🤖 automated commit.",
    ],
)
def test_always_forbidden_traces_stay_forbidden_in_a_wired_repository_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, trace_line: str
) -> None:
    raw: dict[str, object] = {
        "defaults": {"forbiddenWords": []},
        "repositories": [{"repository": "Hawkynt/GitHubIssueWorker", "forbiddenWords": []}],
    }
    config = parse(json.dumps(raw))
    run = repository_run(config, config.repositories[0])
    assert {v.rule for v in run.gate.check(f"+ add feature\n\n{trace_line}")} == {Rule.AI_TRACE}

    verdict, prompts = _run_commit_through_wired_issue_run(
        tmp_path,
        monkeypatch,
        raw,
        "Hawkynt/GitHubIssueWorker",
        f"+ add feature\n\n{trace_line}",
    )
    assert verdict == "merged"
    assert len(prompts) == 2
    assert "ai-trace" in prompts[1]


def test_a_changed_configuration_is_applied_without_a_restart(tmp_path: Path) -> None:
    # F0.7: workers and repositories added, changed and removed while the manager runs.
    claude = executable(tmp_path / "bin" / "claude")
    before = parse(
        json.dumps(
            {
                "accounts": {"a": {}},
                "workers": [
                    {
                        "name": "idle",
                        "agent": "claude",
                        "account": "a",
                        "installation": {"type": "executable", "path": str(claude)},
                    },
                    {
                        "name": "busy",
                        "agent": "claude",
                        "account": "a",
                        "installation": {"type": "executable", "path": str(claude)},
                    },
                    {
                        "name": "kept",
                        "agent": "claude",
                        "account": "a",
                        "priority": 5,
                        "installation": {"type": "executable", "path": str(claude)},
                    },
                ],
                "repositories": [{"repository": "o/gone"}, {"repository": "o/stays"}],
            }
        )
    )
    clock = FakeClock(datetime(2026, 10, 30, tzinfo=UTC))
    host = FakeHost()
    watches = {
        name: RepositoryWatch(
            name=name,
            host=host,
            coordinator=Coordinator(
                InMemoryClaimStore(), clock, ClaimPolicy(timedelta(days=7), timedelta(days=1))
            ),
            store=InMemoryClaimStore(),
        )
        for name in ("o/gone", "o/stays")
    }
    slots = [
        WorkerSlot(name=w.name, agent=w.agent, account=w.account, priority=w.priority)
        for w in before.workers
    ]
    slots[1].busy = True
    runtime = Runtime(
        config=before,
        home=tmp_path,
        api=None,  # type: ignore[arg-type]
        state=JsonStateStore(tmp_path / "state.json"),
        manager_id="m",
        workspace=FakeWorkspace(tmp_path),  # type: ignore[arg-type]
        watches=dict(watches),
        slots=list(slots),
    )
    from github_issue_worker.application.manager import Manager

    manager = Manager(
        manager_id="m",
        manager_tags=frozenset(),
        repositories=list(watches.values()),
        workers=runtime.slots,
        poll=lambda *a: (None, None),  # type: ignore[arg-type,return-value]
        poll_states={},
        limits=runtime.state,
        clock=clock,
        trusted_users=(),
        run_issue=lambda *a: None,  # type: ignore[arg-type,return-value]
        spawn=lambda job: job(),
    )

    after = parse(
        json.dumps(
            {
                "trustedUsers": ["helper"],
                "accounts": {"a": {}},
                "workers": [
                    {
                        "name": "kept",
                        "agent": "claude",
                        "account": "a",
                        "priority": 1,
                        "model": "opus",
                        "installation": {"type": "executable", "path": str(claude)},
                    },
                    {
                        "name": "new",
                        "agent": "codex",
                        "account": "a",
                        "installation": {"type": "executable", "path": str(tmp_path / "missing")},
                    },
                ],
                "repositories": [{"repository": "o/stays", "mode": "labeled"}],
            }
        )
    )
    runtime.apply(after, manager)

    assert runtime.config is after
    assert manager.trusted_users == ("helper",)
    assert [w.name for w in manager.repositories] == ["o/stays"]
    assert manager.repositories[0].mode == "labeled"
    names = {slot.name: slot for slot in manager.workers}
    assert "idle" not in names  # removed at once
    assert not names["busy"].enabled  # finishes its run, then takes nothing new
    assert (names["kept"].priority, names["kept"].model) == (1, "opus")
    assert not names["new"].available and "does not exist" in names["new"].reason


def test_the_prose_limit_reaches_the_commit_gate() -> None:
    config = parse(
        json.dumps(
            {
                "defaults": {"maxProseLines": 0},
                "repositories": [{"repository": "o/a"}, {"repository": "o/b", "maxProseLines": 5}],
            }
        )
    )
    assert repository_run(config, config.repositories[0]).gate.max_prose_lines == 0
    assert repository_run(config, config.repositories[1]).gate.max_prose_lines == 5


def _instances_config(claude: Path, runs: int) -> Configuration:
    """``runs`` workers of one claude installation on one account: claude, claude-2, ..."""
    return parse(
        json.dumps(
            {
                "accounts": {"a": {}},
                "workers": [
                    {
                        "name": "claude" if number == 1 else f"claude-{number}",
                        "agent": "claude",
                        "account": "a",
                        "installation": {"type": "executable", "path": str(claude)},
                    }
                    for number in range(1, runs + 1)
                ],
            }
        )
    )


def test_each_worker_is_one_slot_and_a_removed_busy_one_finishes_its_run(tmp_path: Path) -> None:
    # F12.11: claude added three times gives three slots, one issue each.
    claude = executable(tmp_path / "bin" / "claude")
    runtime = Runtime(
        config=_instances_config(claude, 3),
        home=tmp_path,
        api=None,  # type: ignore[arg-type]
        state=JsonStateStore(tmp_path / "state.json"),
        manager_id="m",
        workspace=FakeWorkspace(tmp_path),  # type: ignore[arg-type]
    )
    runtime.sync_slots()
    assert [(s.name, s.group) for s in runtime.slots] == [
        ("claude", "claude"),
        ("claude-2", "claude-2"),
        ("claude-3", "claude-3"),
    ]

    runtime.slots[1].busy = True
    runtime.config = _instances_config(claude, 1)
    runtime.sync_slots()
    names = {slot.name: slot for slot in runtime.slots}
    assert set(names) == {"claude", "claude-2"}  # claude-3 went at once
    assert not names["claude-2"].enabled  # finishes its run, then takes nothing new


def test_splitting_is_on_by_default_and_can_be_switched_off_per_repository() -> None:
    config = parse(
        json.dumps(
            {"repositories": [{"repository": "o/a"}, {"repository": "o/b", "splitIssues": False}]}
        )
    )
    assert repository_run(config, config.repositories[0]).split_issues is True
    assert repository_run(config, config.repositories[1]).split_issues is False
    off = parse(
        json.dumps({"defaults": {"splitIssues": False}, "repositories": [{"repository": "o/a"}]})
    )
    assert repository_run(off, off.repositories[0]).split_issues is False


class _Named:
    kind = "claude"

    def default_model(self) -> str | None:
        return "Qwen3.8-Flash-Next IQ3_S"


def test_a_worker_whose_runs_never_reported_a_model_uses_its_agents_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A local run that crashed before reporting was recorded as "unknown model".
    import github_issue_worker.wiring as wiring

    monkeypatch.setattr(wiring, "make_adapter", lambda worker, home, **kwargs: _Named())
    runtime = Runtime(
        config=_instances_config(executable(tmp_path / "bin" / "claude"), 2),
        home=tmp_path,
        api=None,  # type: ignore[arg-type]
        state=JsonStateStore(tmp_path / "state.json"),
        manager_id="m",
        workspace=FakeWorkspace(tmp_path),  # type: ignore[arg-type]
        probe=lambda worker, home: "2.1.331 (Claude Code)",
    )
    runtime.sync_slots()
    assert [slot.observed_model for slot in runtime.slots] == ["Qwen3.8-Flash-Next IQ3_S"] * 2


def test_local_runs_are_published_into_their_claims_once(tmp_path: Path) -> None:
    # Runs from before the history was shared exist only locally; other managers need them too.
    from github_issue_worker.application.history import RunRecord

    clock = FakeClock(datetime(2026, 10, 30, tzinfo=UTC))
    store = InMemoryClaimStore()
    coordinator = Coordinator(store, clock, ClaimPolicy(timedelta(days=7), timedelta(days=1)))
    handle = coordinator.claim(3, Holder("m", "claude"), "issue/3-x")
    assert handle is not None
    coordinator.complete(handle)
    watch = RepositoryWatch(name="o/a", host=FakeHost(), coordinator=coordinator, store=store)
    runtime = Runtime(
        config=parse("{}"),
        home=tmp_path,
        api=None,  # type: ignore[arg-type]
        state=JsonStateStore(tmp_path / "state.json"),
        manager_id="m",
        workspace=FakeWorkspace(tmp_path),  # type: ignore[arg-type]
        state_path=tmp_path / "state.json",
    )
    started = datetime(2026, 10, 30, 9, 0, 0, 123456, tzinfo=UTC)
    finished = started + timedelta(minutes=12)
    for issue, repository in ((3, "o/a"), (4, "o/a"), (3, "o/b")):
        runtime.history.append(
            RunRecord(
                repository,
                issue,
                "claude",
                "claude",
                "Claude Opus 5.5",
                "first",
                "merged",
                started,
                finished,
                started,
            )
        )
    runtime.publish_history(watch)
    runtime.publish_history(watch)  # hourly: nothing twice
    claim = store.current(3)
    assert claim is not None
    assert [(run.manager, run.model, run.verdict) for run in claim.runs] == [
        ("m", "Claude Opus 5.5", "merged")
    ]  # issue 4 has no claim to carry it, o/b is another repository


def test_given_a_suspended_repository_when_starting_runtime_then_no_clone_or_write_is_attempted(
    tmp_path: Path,
) -> None:
    from types import SimpleNamespace
    from unittest.mock import Mock

    from github_issue_worker.ports.github import Response
    from github_issue_worker.ports.repository import RepositorySuspended

    clock = FakeClock(datetime(2026, 10, 31, tzinfo=UTC))
    requests: list[tuple[str, str]] = []

    def request(method: str, path: str, **kwargs: object) -> Response:
        requests.append((method, path))
        assert method == "GET" and path == "repos/o/private"
        return Response(200, {}, {"default_branch": "main", "permissions": {"push": False}})

    config = parse('{"repositories": [{"repository": "o/private"}]}')
    workspace = Mock()
    workspace.clone.side_effect = AssertionError("cannot clone a repository we cannot access")
    runtime = Runtime(
        config,
        tmp_path,
        SimpleNamespace(clock=clock, request=request),  # type: ignore[arg-type]
        JsonStateStore(tmp_path / "state.json"),
        "manager",
        workspace,
    )
    manager = runtime.manager()
    manager.start()
    manager.tick()
    watch = manager.repositories[0]
    assert watch.suspension_reason == "lost push access"
    workspace.clone.assert_not_called()
    with pytest.raises(RepositorySuspended):
        watch.host.comment(1, "blocked")
    with pytest.raises(RepositorySuspended):
        watch.coordinator.claim(1, Holder("manager", "w"), "issue/1")
    assert requests == [("GET", "repos/o/private")]


class _SleepingAgent:
    """An agent that is still working when its run reaches ``runTimeout``."""

    kind = "fake"

    def invocation(self, run: AgentRun) -> Invocation:
        import sys

        return Invocation(
            argv=[sys.executable, "-c", "import time; time.sleep(30)"], cwd=run.worktree
        )

    def report(self, run: AgentRun, exit_code: int, stdout: str, stderr: str) -> RunReport:
        return RunReport(session=None, outcome=None, error=f"exit {exit_code}")


def test_a_run_past_runtimeout_is_killed_and_reported_as_stopped_by_the_time_limit(
    tmp_path: Path,
) -> None:
    report = wiring.execute(_SleepingAgent(), AgentRun(tmp_path, "work", session="s9"), 0.2)
    assert report.cut_off is not None
    assert report.cut_off.kind == "time" and report.cut_off.limit == "0.2 s"
    assert report.outcome is None and report.limit is None
    assert report.session == "s9"


def test_max_takeovers_is_wired_into_the_claim_policy_and_updated_live(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from tests.application.test_manager import Fixture

    body: dict[str, object] = {
        "repositories": [{"repository": "o/r"}],
        "fleet": {"maxTakeovers": 2},
    }
    config = parse(json.dumps(body))
    runtime = Runtime(
        config=config,
        home=tmp_path,
        api=SimpleNamespace(clock=FakeClock(datetime(2026, 10, 30, tzinfo=UTC))),  # type: ignore[arg-type]
        state=JsonStateStore(tmp_path / "state.json"),
        manager_id="m",
        workspace=FakeWorkspace(tmp_path),  # type: ignore[arg-type]
    )
    watch = runtime.watch(config.repositories[0])
    assert watch.coordinator.policy.max_takeovers == 2

    body["fleet"] = {"maxTakeovers": 5}
    f = Fixture([])
    f.manager.repositories = [watch]
    runtime.apply(parse(json.dumps(body)), f.manager)
    assert runtime.watches["o/r"].coordinator.policy.max_takeovers == 5


def test_removal_releases_retained_claims_before_saving_only_the_selected_repository(
    tmp_path: Path,
) -> None:
    from github_issue_worker.configuration import load, save
    from tests.application.test_repository_removal import setup_watch

    watch, store = setup_watch(tmp_path)
    kept, kept_store = setup_watch(tmp_path)
    kept.name = "o/kept"
    kept_claims = {n: kept_store.read(n) for n in kept_store.issues()}
    config = Configuration(
        repositories=[RepositorySettings(repository="o/r"), RepositorySettings(repository="o/kept")]
    )
    path = tmp_path / "config.json"
    save(config, path)
    runtime = Runtime(
        config,
        tmp_path,
        None,
        JsonStateStore(tmp_path / "state.json"),
        "here",
        FakeWorkspace(tmp_path),
        watches={"o/r": watch, "o/kept": kept},
    )
    checkpoints = []

    def snapshot(repo: str, number: int, branch: str, base: str) -> str:
        assert any(r.repository == "o/r" for r in load(path).repositories)
        checkpoints.append(number)
        return "saved"

    runtime.workspace.checkpoint = snapshot
    runtime.remove_repository("o/r", path)
    assert checkpoints == [1, 2]
    assert {n: kept_store.read(n) for n in kept_store.issues()} == kept_claims
    assert [r.repository for r in load(path).repositories] == ["o/kept"]
    assert store.current(1).state.value == "released"
    runtime.remove_repository("o/r", path)
    assert checkpoints == [1, 2]


def test_removal_failure_retains_configuration_and_live_watch_for_retry(tmp_path: Path) -> None:
    from github_issue_worker.configuration import load, save
    from tests.application.test_repository_removal import setup_watch

    watch, store = setup_watch(tmp_path)
    config = Configuration(repositories=[RepositorySettings(repository="o/r")])
    path = tmp_path / "config.json"
    save(config, path)
    runtime = Runtime(
        config,
        tmp_path,
        None,
        JsonStateStore(tmp_path / "state.json"),
        "here",
        FakeWorkspace(tmp_path),
        watches={"o/r": watch},
    )

    def fail(*args: object) -> None:
        raise OSError("offline")

    runtime.workspace.checkpoint = fail
    with pytest.raises(OSError, match="offline"):
        runtime.remove_repository("o/r", path)
    assert load(path).repositories[0].repository == "o/r"
    assert "o/r" in runtime.watches and store.current(1).state.holds


def test_live_removal_waits_for_stopped_run_before_checkpointing_and_acknowledging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from github_issue_worker.application.issue_run import Verdict
    from github_issue_worker.application.manager import Manager
    from github_issue_worker.configuration import load, save
    from tests.application.test_repository_removal import setup_watch

    watch, store = setup_watch(tmp_path)
    config = Configuration(repositories=[RepositorySettings(repository="o/r")])
    path = tmp_path / "config.json"
    save(config, path)
    clock = FakeClock(datetime(2026, 10, 31, tzinfo=UTC))
    runtime = Runtime(
        config,
        tmp_path,
        None,
        JsonStateStore(tmp_path / "state.json"),
        "here",
        FakeWorkspace(tmp_path),
        watches={"o/r": watch},
    )
    worker = WorkerSlot("w1", "local", "a")
    started, finished = threading.Event(), threading.Event()

    def run(*args: object) -> Verdict:
        started.set()
        assert watch.stopping.wait(2)
        finished.set()
        return Verdict("stopped")

    manager = Manager(
        "here",
        frozenset(),
        [watch],
        [worker],
        lambda *a: None,
        {},
        runtime.state,
        clock,
        (),
        run,
        lambda job: threading.Thread(target=job).start(),
    )
    stored = store.read(1)
    item = Issue(
        1, "Work", "", "open", Actor("owner"), frozenset(), False, clock.now(), clock.now()
    )
    from github_issue_worker.application.coordinator import ClaimHandle

    manager._start(
        watch, worker, ClaimHandle(stored.version, stored.claim), item, (), RunKind.CONTINUATION
    )
    assert started.wait(2)

    def checkpoint(*args: object) -> str:
        assert finished.is_set()
        assert not worker.busy
        return "saved"

    runtime.workspace.checkpoint = checkpoint
    monkeypatch.setattr(wiring, "terminate", lambda name: False)
    runtime.remove_repository("o/r", path, manager)
    assert not manager.repositories and not runtime.watches
    assert not load(path).repositories
    assert store.current(1).state.value == "released"


def test_the_remote_is_github_over_https() -> None:
    from github_issue_worker.wiring import remote_url

    assert remote_url("Hawkynt/ShiftDiff") == "https://github.com/Hawkynt/ShiftDiff.git"


def test_given_no_local_clone_when_a_repository_is_removed_then_nothing_is_released(
    tmp_path: Path,
) -> None:
    from github_issue_worker.configuration import load, save

    class Unreachable:
        def issues(self) -> list[int]:
            raise AssertionError("the claims of a repository never cloned here are not read")

    config = Configuration(
        repositories=[RepositorySettings(repository="o/r"), RepositorySettings(repository="o/k")]
    )
    path = tmp_path / "config.json"
    save(config, path)
    workspace = FakeWorkspace(tmp_path)
    workspace.cloned = set()
    watch = SimpleNamespace(
        name="o/r",
        store=Unreachable(),
        settings=RepositorySettings(repository="o/r"),
        host=SimpleNamespace(info=lambda: SimpleNamespace(default_branch="main")),
    )
    runtime = Runtime(
        config,
        tmp_path,
        None,
        JsonStateStore(tmp_path / "state.json"),
        "here",
        workspace,  # type: ignore[arg-type]
        watches={"o/r": watch},  # type: ignore[dict-item]
    )

    runtime.remove_repository("o/r", path)

    assert [r.repository for r in load(path).repositories] == ["o/k"]
    assert "o/r" not in runtime.watches


def test_given_a_disabled_worker_when_slots_sync_then_it_takes_nothing_until_enabled(
    tmp_path: Path,
) -> None:
    claude = executable(tmp_path / "bin" / "claude")
    config = _instances_config(claude, 2)
    for worker in config.workers:
        worker.enabled = False
    runtime = Runtime(
        config=config,
        home=tmp_path,
        api=None,  # type: ignore[arg-type]
        state=JsonStateStore(tmp_path / "state.json"),
        manager_id="m",
        workspace=FakeWorkspace(tmp_path),  # type: ignore[arg-type]
    )
    runtime.sync_slots()
    assert [s.enabled for s in runtime.slots] == [False, False]

    enabled = _instances_config(claude, 2)
    runtime.config = enabled
    runtime.sync_slots()
    assert [s.enabled for s in runtime.slots] == [True, True]


def test_given_installations_when_slots_sync_then_each_shows_the_version_it_answered(
    tmp_path: Path,
) -> None:
    from github_issue_worker.adapters.installations import Unavailable

    answers = {"claude": "2.1.331 (Claude Code)"}

    def probe(worker: object, home: Path) -> str:
        name = worker.name  # type: ignore[attr-defined]
        if name not in answers:
            raise Unavailable(f"{name} --version failed: not signed in")
        return answers[name]

    claude = executable(tmp_path / "bin" / "claude")
    runtime = Runtime(
        config=_instances_config(claude, 2),
        home=tmp_path,
        api=None,  # type: ignore[arg-type]
        state=JsonStateStore(tmp_path / "state.json"),
        manager_id="m",
        workspace=FakeWorkspace(tmp_path),  # type: ignore[arg-type]
        probe=probe,
    )
    runtime.sync_slots()
    slots = {slot.name: slot for slot in runtime.slots}
    assert slots["claude"].available and slots["claude"].version == "2.1.331 (Claude Code)"
    assert not slots["claude-2"].available and slots["claude-2"].version == ""
    assert "not signed in" in slots["claude-2"].reason

    answers["claude"] = "2.1.332 (Claude Code)"  # it updated itself
    runtime.sync_slots()
    assert slots["claude"].version == "2.1.332 (Claude Code)"


def test_given_an_agent_that_updated_itself_when_workers_refresh_then_its_new_version_shows(
    tmp_path: Path,
) -> None:
    answer = ["2.1.331 (Claude Code)"]
    runtime = Runtime(
        config=_instances_config(executable(tmp_path / "bin" / "claude"), 1),
        home=tmp_path,
        api=None,  # type: ignore[arg-type]
        state=JsonStateStore(tmp_path / "state.json"),
        manager_id="m",
        workspace=FakeWorkspace(tmp_path),  # type: ignore[arg-type]
        probe=lambda worker, home: answer[0],
    )
    runtime.sync_slots()
    answer[0] = "2.1.332 (Claude Code)"
    runtime.refresh_auth()
    assert runtime.slots[0].version == "2.1.332 (Claude Code)"


@pytest.mark.parametrize(
    ("defaults", "override", "expected"),
    [({}, None, True), ({"issues": False}, None, False), ({"issues": False}, True, True)],
)
def test_given_the_issues_switch_when_watching_then_the_override_wins(
    tmp_path: Path, defaults: dict[str, bool], override: bool | None, expected: bool
) -> None:
    from tests.application.test_manager import Fixture

    repository: dict[str, object] = {"repository": "o/r"}
    if override is not None:
        repository["issues"] = override
    config = parse(json.dumps({"defaults": defaults, "repositories": [repository]}))
    runtime = Runtime(
        config=config,
        home=tmp_path,
        api=SimpleNamespace(clock=FakeClock(datetime(2026, 10, 30, tzinfo=UTC))),  # type: ignore[arg-type]
        state=JsonStateStore(tmp_path / "state.json"),
        manager_id="m",
        workspace=FakeWorkspace(tmp_path),  # type: ignore[arg-type]
    )
    assert runtime.watch(config.repositories[0]).issues is expected

    flipped = parse(
        json.dumps({"defaults": {"issues": not expected}, "repositories": [{"repository": "o/r"}]})
    )
    f = Fixture([])
    f.manager.repositories = [runtime.watches["o/r"]]
    runtime.apply(flipped, f.manager)
    assert runtime.watches["o/r"].issues is (not expected)


def test_given_process_backlog_changed_when_applied_then_the_watch_follows(tmp_path: Path) -> None:
    from tests.application.test_manager import Fixture

    config = parse(json.dumps({"repositories": [{"repository": "o/r"}]}))
    runtime = Runtime(
        config=config,
        home=tmp_path,
        api=SimpleNamespace(clock=FakeClock(datetime(2026, 10, 30, tzinfo=UTC))),  # type: ignore[arg-type]
        state=JsonStateStore(tmp_path / "state.json"),
        manager_id="m",
        workspace=FakeWorkspace(tmp_path),  # type: ignore[arg-type]
    )
    assert runtime.watch(config.repositories[0]).process_backlog is False
    f = Fixture([])
    f.manager.repositories = [runtime.watches["o/r"]]
    on = parse(json.dumps({"repositories": [{"repository": "o/r", "processBacklog": True}]}))
    runtime.apply(on, f.manager)
    assert runtime.watches["o/r"].process_backlog is True


def test_given_an_effort_edited_live_when_the_worker_runs_next_then_it_uses_the_new_one(
    tmp_path: Path,
) -> None:
    # F14.21: a saved change rebuilds the worker's adapter; a running run keeps its own process.
    claude = executable(tmp_path / "bin" / "claude")
    config = _instances_config(claude, 1)
    runtime = Runtime(
        config=config,
        home=tmp_path,
        api=None,  # type: ignore[arg-type]
        state=JsonStateStore(tmp_path / "state.json"),
        manager_id="m",
        workspace=FakeWorkspace(tmp_path),  # type: ignore[arg-type]
        probe=lambda worker, home: "2.1.332 (Claude Code)",
    )
    runtime.sync_slots()
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    run = AgentRun(worktree=worktree, prompt="Fix issue 5.")
    assert "--effort" not in runtime.adapters["claude"].invocation(run).argv

    edited = _instances_config(claude, 1)
    edited.workers[0].effort = "low"
    runtime.config = edited
    runtime.sync_slots()
    args = runtime.adapters["claude"].invocation(run).argv
    assert args[args.index("--effort") + 1] == "low"


def _dry_runtime(tmp_path: Path) -> Runtime:
    from github_issue_worker.wiring import build_runtime

    return build_runtime(
        Configuration(repositories=[RepositorySettings(repository="o/r")]),
        tmp_path / "home",
        tmp_path / "state" / "state.json",
        tmp_path / "cache",
        dry_run=True,
    )


def test_given_dry_run_when_the_runtime_is_built_then_every_writer_is_a_dry_one(
    tmp_path: Path,
) -> None:
    from github_issue_worker.application.dry_run import DryRunClaims

    runtime = _dry_runtime(tmp_path)
    watch = runtime.watch(RepositorySettings(repository="o/r"))

    assert isinstance(watch.store, DryRunClaims)
    assert isinstance(watch.coordinator.store, DryRunClaims)
    assert isinstance(watch.host, GitHubHost) and watch.host.dry_run
    assert runtime.workspace.dry_run
    assert not (tmp_path / "state").exists()  # not even the manager id is written


def test_given_dry_run_when_a_run_is_logged_and_recorded_then_nothing_lands_in_the_state_dir(
    tmp_path: Path,
) -> None:
    from github_issue_worker.application.history import RunRecord

    runtime = _dry_runtime(tmp_path)
    started = datetime(2026, 11, 25, tzinfo=UTC)

    log = runtime._new_log(WorkerSlot(name="w", agent="claude", account="a"), "o/r", 1)
    runtime.record(
        RunRecord("o/r", 1, "w", "claude", "m", "first", "merged", started, started, started)
    )

    assert log.is_relative_to(tmp_path / "cache" / "dry-run" / "logs")
    assert not (tmp_path / "state").exists()


def test_given_dry_run_when_a_repository_is_removed_then_the_configuration_file_is_unchanged(
    tmp_path: Path,
) -> None:
    from github_issue_worker.configuration import save

    path = tmp_path / "config.json"
    save(Configuration(repositories=[RepositorySettings(repository="o/r")]), path)
    before = path.read_bytes()

    _dry_runtime(tmp_path).remove_repository("o/r", path)

    assert path.read_bytes() == before


class _Metered:
    """An agent that tells its account's weekly quota."""

    kind = "claude"

    def __init__(self, used: float | None) -> None:
        self.used = used

    def weekly_quota(self, now: datetime) -> QuotaReading | None:
        return None if self.used is None else QuotaReading(now, self.used, now + timedelta(hours=9))


def _paced_runtime(tmp_path: Path, **manager: object) -> Runtime:
    names = ("silent", "local", "claude")
    config = parse(
        json.dumps(
            {
                "manager": manager,
                "accounts": {"a": {"workers": {"max": 3}}, "free": {}},
                "workers": [{"name": n, "agent": "claude", "account": "a"} for n in names],
            }
        )
    )
    return Runtime(
        config=config,
        home=tmp_path,
        api=SimpleNamespace(clock=FakeClock(datetime(2026, 11, 1, tzinfo=UTC))),  # type: ignore[arg-type]
        state=JsonStateStore(tmp_path / "state.json"),
        manager_id="m",
        workspace=FakeWorkspace(tmp_path),  # type: ignore[arg-type]
        slots=[WorkerSlot(n, "claude", "a") for n in names],
        adapters={"silent": _Metered(None), "local": object(), "claude": _Metered(0.5)},  # type: ignore[dict-item]
    )


def test_given_a_paced_account_when_workers_refresh_then_its_agent_sets_the_number(
    tmp_path: Path,
) -> None:
    runtime = _paced_runtime(tmp_path)
    runtime.pacer.refresh()
    # Nine hours before the reset with half the week left: all of them.
    view = runtime.pacer.view("a")
    assert view is not None and view.text == "50% of the week used, 3 of 3 workers"
    assert runtime.pacer.limit("free") is None
    manager = runtime.manager()
    assert manager.worker_limit("a") == 3 and manager.worker_limit("free") is None
    assert manager.refresh_workers == runtime.refresh_workers


def test_given_a_signed_out_worker_then_it_is_not_asked_for_the_quota(tmp_path: Path) -> None:
    runtime = _paced_runtime(tmp_path)
    runtime.slots[2].auth_error = "login required"
    runtime.pacer.refresh()
    view = runtime.pacer.view("a")
    assert view is not None and (view.workers, view.used) == (1, None)


@pytest.mark.parametrize(
    ("settings", "available", "low"),
    [({}, 5.9, True), ({}, 6.0, False), ({"minAvailableMemoryGb": 0}, 0.1, False)],
)
def test_no_run_starts_below_the_configured_memory(
    tmp_path: Path, settings: dict[str, object], available: float, low: bool
) -> None:
    runtime = _paced_runtime(tmp_path, **settings)
    runtime.available_memory = lambda: available
    assert runtime.manager().memory_low() is low


def test_the_machine_tells_its_available_memory() -> None:
    from github_issue_worker.adapters.memory import available_memory_gb

    assert 0 < available_memory_gb() < 100_000


def test_two_managers_on_one_account_share_its_workers(tmp_path: Path) -> None:
    repository = InMemoryPresence()
    clock = FakeClock(datetime(2026, 11, 1, tzinfo=UTC))
    runtimes = []
    for name in ("here", "there"):
        (tmp_path / name).mkdir()
        runtime = _paced_runtime(tmp_path / name)
        runtime.manager_id, runtime.api = name, SimpleNamespace(clock=clock)  # type: ignore[assignment]
        runtimes.append(runtime)
    here, there = runtimes
    watch = SimpleNamespace(name="o/r", presence=repository)
    for _ in range(20):
        for runtime in runtimes:
            runtime.refresh_accounts([watch])  # type: ignore[list-item]
        clock.advance(timedelta(minutes=1))
    here.slots[0].busy = here.slots[1].busy = True
    here.refresh_accounts([watch])  # type: ignore[list-item]
    there.refresh_accounts([watch])  # type: ignore[list-item]
    clock.advance(timedelta(minutes=15))
    there.refresh_accounts([watch])  # type: ignore[list-item]
    manager = there.manager()
    assert manager.worker_limit("a") == 1 and manager.worker_limit("free") is None
    assert manager.reserve("a") and manager.reserve("free")
    there.slots[0].busy = True
    assert not manager.reserve("a")
    assert not here.manager().reserve("a")


@pytest.mark.parametrize(
    ("wanted", "has_train", "expected"),
    [
        ("auto", True, "train"),
        ("auto", False, "squash"),
        ("train", False, "train"),
        ("rebase", True, "merge"),
    ],
)
def test_the_merge_train_is_chosen_by_name_or_by_its_workflow(
    wanted: str, has_train: bool, expected: str
) -> None:
    # F7.9; "rebase" is not allowed here, so the first allowed method is taken (F7.6).
    host = FakeHost(train=has_train)
    allowed = ("merge", "squash") if wanted == "rebase" else ("squash",)
    assert merge_method(wanted, allowed, host) == expected


def test_the_configured_minimum_of_free_space_decides_and_is_read_live(tmp_path: Path) -> None:
    runtime = Runtime(
        config=parse("{}"),
        home=tmp_path,
        api=SimpleNamespace(clock=FakeClock(datetime(2026, 10, 30, tzinfo=UTC))),  # type: ignore[arg-type]
        state=JsonStateStore(tmp_path / "state.json"),
        manager_id="m",
        workspace=FakeWorkspace(tmp_path),  # type: ignore[arg-type]
        free_disk=lambda: 4.0,
    )
    manager = runtime.manager()
    assert manager.disk_shortage() == "4.0 GB free, 5 GB needed"
    runtime.config = parse('{"manager": {"minFreeDiskGb": 2.5}}')
    assert manager.disk_shortage() == ""
    runtime.config = parse('{"manager": {"minFreeDiskGb": 0}}')
    runtime.free_disk = lambda: 0.0
    assert manager.disk_shortage() == ""


def test_bundles_are_off_by_default_and_a_repository_may_have_its_own_size() -> None:
    config = parse(
        json.dumps(
            {
                "defaults": {"bundle": {"max": 3}},
                "repositories": [
                    {"repository": "o/a"},
                    {"repository": "o/b", "bundle": {"max": 1}},
                    {"repository": "o/c", "bundle": {}},
                ],
            }
        )
    )
    assert [repository_run(config, r).max_bundle for r in config.repositories] == [3, 1, 3]
    plain = parse('{"repositories": [{"repository": "o/a"}]}')
    assert repository_run(plain, plain.repositories[0]).max_bundle == 1


def test_a_bundles_run_is_published_with_its_issues_but_not_while_the_bundle_is_worked(
    tmp_path: Path,
) -> None:
    from github_issue_worker.application.history import RunRecord

    clock = FakeClock(datetime(2026, 10, 30, tzinfo=UTC))
    store = InMemoryClaimStore()
    coordinator = Coordinator(store, clock, ClaimPolicy(timedelta(days=7), timedelta(days=1)))
    holder = Holder("m", "claude")
    assert coordinator.claim(1, holder, "issue/1-x") and coordinator.join(2, 1, holder, "issue/2")
    watch = RepositoryWatch(name="o/a", host=FakeHost(), coordinator=coordinator, store=store)
    runtime = Runtime(
        config=parse("{}"),
        home=tmp_path,
        api=None,  # type: ignore[arg-type]
        state=JsonStateStore(tmp_path / "state.json"),
        manager_id="m",
        workspace=FakeWorkspace(tmp_path),  # type: ignore[arg-type]
        state_path=tmp_path / "state.json",
    )
    began = clock.now()
    run = RunRecord("o/a", 2, "claude", "claude", "M", "first", "crashed", began, began, began)
    runtime.history.append(replace(run, manager="m", issues=(1, 2), cost_usd=0.5))
    slot = WorkerSlot("claude", "claude", "a", busy=True, current=("o/a", 1))
    runtime.slots = [slot]
    before = store.read(2)
    runtime.publish_history(watch)
    assert store.read(2) == before  # the run's handle on the claim stays good

    slot.busy = False
    runtime.publish_history(watch)
    claim = store.current(2)
    assert claim is not None
    assert [(entry.issues, entry.cost_usd) for entry in claim.runs] == [((1, 2), 0.5)]
