from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from github_issue_worker.adapters.agents.antigravity import AntigravityAdapter
from github_issue_worker.application.coordinator import ClaimHandle, Coordinator
from github_issue_worker.application.issue_run import Verdict
from github_issue_worker.application.manager import Manager, RepositoryWatch, RunIssue, WorkerSlot
from github_issue_worker.application.poller import PollResult, PollState
from github_issue_worker.domain.claim import Claim, ClaimPolicy, ClaimState, Holder
from github_issue_worker.domain.issue import Actor, Comment, Issue
from github_issue_worker.domain.outcome import SubIssue
from github_issue_worker.domain.split import sub_issue_body
from github_issue_worker.domain.work import RunKind
from github_issue_worker.ports.agents import AgentRun
from github_issue_worker.ports.repository import Blocker
from github_issue_worker.product import MARKER_PREFIX
from tests.application.run_fakes import FakeHost
from tests.fakes import FakeClock, InMemoryClaimStore

T0 = datetime(2026, 10, 30, 12, 0, tzinfo=UTC)
POLICY = ClaimPolicy(timedelta(days=7), timedelta(days=1))
OWNER = Actor("Hawkynt")
ME = "office-pc-7f3a"


def issue(number: int, labels: frozenset[str] = frozenset(), minutes: int = 0) -> Issue:
    at = T0 + timedelta(minutes=minutes)
    return Issue(number, f"Issue {number}", "", "open", OWNER, labels, False, at, at)


@dataclass
class Limits:
    until: dict[str, datetime] = field(default_factory=dict)

    def limited_until(self, account: str) -> datetime | None:
        return self.until.get(account)

    def set_limited(self, account: str, until: datetime | None) -> None:
        if until is None:
            self.until.pop(account, None)
        else:
            self.until[account] = until


@dataclass
class Recorded:
    worker: str
    issue: int
    kind: RunKind


class Fixture:
    def __init__(self, workers: list[WorkerSlot], verdicts: list[Verdict] | None = None) -> None:
        self.clock = FakeClock(T0)
        self.store = InMemoryClaimStore()
        self.host = FakeHost()
        self.coordinator = Coordinator(self.store, self.clock, POLICY)
        self.limits = Limits()
        self.polls: list[PollResult] = []
        self.runs: list[Recorded] = []
        self.verdicts = list(verdicts or [])
        self.watch = RepositoryWatch(
            name="Hawkynt/ShiftDiff",
            host=self.host,
            coordinator=self.coordinator,
            store=self.store,
            mode="all",
            process_backlog=False,
        )
        self.manager = Manager(
            manager_id=ME,
            manager_tags=frozenset({"linux"}),
            repositories=[self.watch],
            workers=workers,
            poll=self.poll,
            poll_states={},
            limits=self.limits,
            clock=self.clock,
            trusted_users=(),
            run_issue=self.run_issue,
            spawn=lambda job: job(),
        )

    def poll(
        self, repository: str, state: PollState, backlog: bool
    ) -> tuple[PollResult, PollState]:
        result = self.polls.pop(0) if self.polls else PollResult()
        return result, replace(state, watched_since=state.watched_since or T0 - timedelta(hours=1))

    def run_issue(
        self,
        watch: RepositoryWatch,
        slot: WorkerSlot,
        handle: ClaimHandle,
        issue: Issue,
        comments: tuple[Comment, ...],
        kind: RunKind,
    ) -> Verdict:
        self.runs.append(Recorded(slot.name, issue.number, kind))
        verdict = self.verdicts.pop(0) if self.verdicts else Verdict("merged")
        if verdict.kind in ("paused", "blocked"):
            self.coordinator.pause(handle, until=verdict.until or T0)
        elif verdict.kind == "auth-blocked":
            self.coordinator.pause(handle, until=None, reason=verdict.detail)
        elif verdict.kind == "merged":
            self.coordinator.complete(handle)
        else:
            self.coordinator.release(handle, step=verdict.kind)
        return verdict

    def new_issues(self, *issues: Issue) -> None:
        for item in issues:
            self.host.issues[item.number] = item
        self.polls.append(PollResult(issues=issues))


def slot(
    name: str, agent: str = "claude", account: str = "a", priority: int = 100, **kw: object
) -> WorkerSlot:
    return WorkerSlot(name=name, agent=agent, account=account, priority=priority, **kw)  # type: ignore[arg-type]


def observed_run(f: Fixture, worked: bool, models: tuple[str, ...] = ()) -> RunIssue:
    def run(
        watch: RepositoryWatch,
        worker: WorkerSlot,
        handle: ClaimHandle,
        item: Issue,
        comments: tuple[Comment, ...],
        kind: RunKind,
    ) -> Verdict:
        worker.worked = worked
        worker.models[:] = models
        if models:
            worker.observed_model = models[-1]
        return f.run_issue(watch, worker, handle, item, comments, kind)

    return run


def test_a_new_issue_goes_to_the_preferred_idle_worker() -> None:
    f = Fixture([slot("codex", "codex", priority=2), slot("claude", priority=1)])
    f.new_issues(issue(1))
    f.manager.tick()
    assert f.runs == [Recorded("claude", 1, RunKind.FIRST)]
    claim = f.store.current(1)
    assert claim is not None and claim.holder == Holder(ME, "claude")


def test_shutdown_during_polling_does_not_start_or_claim_work() -> None:
    f = Fixture([slot("claude")])
    f.new_issues(issue(1))
    stopped = False

    def poll(repository: str, state: PollState, backlog: bool) -> tuple[PollResult, PollState]:
        nonlocal stopped
        result = f.poll(repository, state, backlog)
        stopped = True
        return result

    f.manager.stopping = lambda: stopped
    f.manager.poll = poll
    f.manager.tick()
    assert not f.runs
    assert f.store.current(1) is None


def test_each_worker_holds_one_issue_and_the_rest_queue() -> None:
    f = Fixture([slot("claude")], verdicts=[Verdict("paused", until=T0 + timedelta(hours=1))])
    f.new_issues(issue(1), issue(2, minutes=1))
    f.manager.tick()
    assert [run.issue for run in f.runs] == [1]
    assert f.host.worker_label[2] == "worker:queued"
    assert f.store.current(2) is None


def test_queued_issues_are_picked_up_when_a_worker_frees_up() -> None:
    f = Fixture([slot("claude")], verdicts=[Verdict("needs-input"), Verdict("merged")])
    f.new_issues(issue(1), issue(2, minutes=1))
    f.manager.tick()
    f.manager.tick()
    assert [run.issue for run in f.runs] == [1, 2]


def test_routing_labels_choose_the_agent_kind() -> None:
    f = Fixture([slot("claude", priority=1), slot("codex", "codex", priority=9)])
    f.new_issues(issue(1, frozenset({"agent:codex"})))
    f.manager.tick()
    assert f.runs == [Recorded("codex", 1, RunKind.FIRST)]


def test_needs_tags_match_worker_or_manager_tags() -> None:
    f = Fixture([slot("claude", tags=frozenset({"gpu"}))])
    f.new_issues(
        issue(1, frozenset({"needs:gpu", "needs:linux"})), issue(2, frozenset({"needs:windows"}))
    )
    f.manager.tick()
    assert [run.issue for run in f.runs] == [1]
    assert f.host.worker_label[2] == "worker:unserved"


def test_a_limited_account_takes_no_work() -> None:
    f = Fixture(
        [slot("claude", account="anthropic", priority=1), slot("codex", "codex", "openai", 2)]
    )
    f.limits.until["anthropic"] = T0 + timedelta(hours=2)
    f.new_issues(issue(1))
    f.manager.tick()
    assert f.runs == [Recorded("codex", 1, RunKind.FIRST)]


def test_a_paused_issue_resumes_by_itself_after_the_reset() -> None:
    reset = T0 + timedelta(hours=1)
    f = Fixture([slot("claude", account="anthropic")], verdicts=[Verdict("paused", until=reset)])
    f.new_issues(issue(1))
    f.manager.tick()
    assert f.limits.until["anthropic"] == reset

    f.manager.tick()
    assert len(f.runs) == 1  # still before the reset

    f.clock.advance(timedelta(hours=1, minutes=1))
    f.manager.tick()
    assert f.runs[-1] == Recorded("claude", 1, RunKind.CONTINUATION)
    claim = f.store.current(1)
    assert claim is not None and claim.state is ClaimState.DONE


def test_own_claims_are_adopted_after_a_restart() -> None:
    f = Fixture([slot("claude")])
    f.host.issues[5] = issue(5)
    f.store.force_create(POLICY.new_claim(5, Holder(ME, "claude"), T0, "issue/5-x"))
    f.manager.tick()
    assert f.runs == [Recorded("claude", 5, RunKind.CONTINUATION)]


def test_a_paused_claim_waits_for_a_later_account_reset() -> None:
    reset = T0 + timedelta(minutes=5)
    f = Fixture([slot("antigravity", "antigravity")], verdicts=[Verdict("paused", until=reset)])
    f.new_issues(issue(1))
    f.manager.tick()
    # Another run on the same account learns a later reset while this issue waits.
    f.limits.set_limited("a", T0 + timedelta(hours=2))
    f.clock.advance(timedelta(minutes=6))
    f.manager.tick()
    assert len(f.runs) == 1
    f.clock.advance(timedelta(hours=2))
    f.manager.tick()
    assert f.runs[-1] == Recorded("antigravity", 1, RunKind.CONTINUATION)


@pytest.mark.parametrize("worked", [False, True])
def test_quota_probe_keeps_its_pause_but_only_actual_work_enters_history(worked: bool) -> None:
    reset = T0 + timedelta(hours=2)
    f = Fixture([slot("antigravity", "antigravity")], verdicts=[Verdict("paused", until=reset)])
    recorded = []
    f.manager.on_finished = recorded.append

    f.manager.run_issue = observed_run(f, worked)
    f.new_issues(issue(1))
    f.manager.tick()
    claim = f.store.current(1)
    assert claim is not None and claim.state is ClaimState.PAUSED
    assert f.limits.limited_until("a") == reset
    assert len(claim.runs) == len(recorded) == int(worked)


def test_model_switches_survive_the_local_and_shared_work_history() -> None:
    f = Fixture([slot("claude")])
    recorded = []
    f.manager.on_finished = recorded.append

    f.manager.run_issue = observed_run(f, True, ("Initial Model", "Final Model"))
    f.new_issues(issue(1))
    f.manager.tick()
    claim = f.store.current(1)
    assert claim is not None
    (entry,) = claim.runs
    (local,) = recorded
    assert local.models == entry.models == ("Initial Model", "Final Model")
    assert local.model == entry.model == "Final Model"


def test_finishing_an_existing_pull_counts_even_without_another_model_invocation() -> None:
    f = Fixture([slot("claude")])
    recorded = []
    f.manager.on_finished = recorded.append

    f.manager.run_issue = observed_run(f, False)
    f.new_issues(issue(1))
    f.manager.tick()
    assert len(recorded) == 1 and recorded[0].verdict == "merged"


def test_missing_login_queues_work_until_health_recovers() -> None:
    f = Fixture([slot("claude")])
    healthy = False

    def refresh() -> None:
        f.manager.workers[0].auth_error = None if healthy else "Claude login required"

    f.manager.refresh_workers = refresh
    f.new_issues(issue(1))
    f.manager.tick()
    assert not f.runs and f.store.current(1) is None
    assert f.host.worker_label[1] == "worker:queued"
    healthy = True
    f.manager.tick()
    assert len(f.runs) == 1


def test_login_failure_keeps_the_claim_without_becoming_a_quota_or_history_entry() -> None:
    f = Fixture(
        [slot("claude")], verdicts=[Verdict("auth-blocked", detail="Claude login required")]
    )
    recorded = []
    f.manager.on_finished = recorded.append
    f.new_issues(issue(1))
    f.manager.tick()
    f.manager.tick()
    assert len(f.runs) == 1 and not recorded
    claim = f.store.current(1)
    assert claim is not None and claim.state is ClaimState.PAUSED
    assert not f.limits.until
    f.manager.workers[0].auth_error = None
    f.manager.tick()
    assert f.runs[-1].kind == RunKind.CONTINUATION and len(f.runs) == 2


def test_antigravity_resumes_at_the_captured_vendor_reset(tmp_path: Path) -> None:
    f = Fixture([slot("antigravity", "antigravity")])
    output = (Path(__file__).parents[1] / "fixtures/antigravity/usage-limit.ndjson").read_text()
    report = AntigravityAdapter("agy", now=f.clock.now).report(
        AgentRun(tmp_path, "continue"), 1, output, ""
    )
    assert report.limit is not None and report.limit.reset_at is not None
    f.verdicts.append(Verdict("paused", until=report.limit.reset_at))
    f.new_issues(issue(1))
    f.manager.tick()
    f.clock.advance(timedelta(minutes=5))
    f.manager.tick()
    assert len(f.runs) == 1
    f.clock.advance(report.limit.reset_at - f.clock.now())
    f.manager.tick()
    assert f.runs[-1] == Recorded("antigravity", 1, RunKind.CONTINUATION)
    claim = f.store.current(1)
    assert claim is not None and claim.state is ClaimState.DONE


def test_another_managers_claim_is_left_alone() -> None:
    f = Fixture([slot("claude")])
    f.host.issues[5] = issue(5)
    f.store.force_create(POLICY.new_claim(5, Holder("laptop-01ab", "codex"), T0, "issue/5-x"))
    f.new_issues(issue(5))
    f.manager.tick()
    assert f.runs == []


@pytest.mark.parametrize(
    ("state", "step"),
    [
        (None, "triage"),
        (ClaimState.WORKING, "implement"),
        (ClaimState.PAUSED, "implement"),
        (ClaimState.DONE, "close"),
        (ClaimState.RELEASED, "needs-input"),
        (ClaimState.RELEASED, "awaiting-review"),
        (ClaimState.RELEASED, "failed"),
        (ClaimState.RELEASED, "split"),
        (ClaimState.RELEASED, "implement"),
    ],
)
@pytest.mark.parametrize("edited", [False, True], ids=["new-comment", "edited-comment"])
@pytest.mark.parametrize("reason", ["completed", "not_planned"])
def test_given_a_closed_issue_when_comments_are_polled_then_no_run_or_claim_write(
    state: ClaimState | None,
    step: str,
    edited: bool,
    reason: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    f = Fixture([slot("worker")])
    closed = replace(issue(1), state="closed", state_reason=reason)
    if state is not None:
        claim = POLICY.new_claim(1, Holder(ME, "worker"), T0, "issue/1-x")
        f.store.force_create(claim.replace(state=state, step=step, paused_until=T0))
    before = f.store.read(1)
    created = T0 - timedelta(days=1) if edited else T0
    comment = Comment(10, 1, OWNER, "please do more", created, T0)
    f.host.issue_comments = [comment]
    f.new_issues(closed)
    f.manager.tick()

    for _ in range(2):
        f.polls.append(PollResult(comments=(comment,)))
        f.manager.tick()

    assert f.runs == []
    assert f.store.read(1) == before
    assert f.host.worker_label == {}
    assert f.host.posted == [] and f.host.pulls == {} and f.host.merged == []
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]


def test_given_a_cached_open_issue_when_only_a_closed_issues_comment_is_polled_then_no_run(
    caplog: pytest.LogCaptureFixture,
) -> None:
    f = Fixture([slot("worker")])
    old = replace(issue(1), created_at=T0 - timedelta(days=2))
    f.new_issues(old)
    f.manager.tick()
    assert f.runs == []

    f.host.issues[1] = replace(old, state="closed", updated_at=T0 + timedelta(minutes=1))
    comment = Comment(10, 1, OWNER, "please do more", T0, T0)
    f.host.issue_comments = [comment]
    f.polls.append(PollResult(comments=(comment,)))
    f.manager.tick()

    assert f.runs == []
    assert f.store.read(1) is None
    assert f.host.posted == [] and f.host.worker_label == {}
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]


@pytest.mark.parametrize("waiting", [False, True], ids=["first-run", "rework"])
def test_given_an_open_issue_when_a_trusted_comment_arrives_then_work_is_scheduled(
    waiting: bool,
) -> None:
    f = Fixture([slot("worker")])
    old = replace(issue(1), created_at=T0 - timedelta(days=2))
    if waiting:
        claim = POLICY.new_claim(1, Holder(ME, "worker"), T0, "issue/1-x")
        f.store.force_create(claim.replace(state=ClaimState.RELEASED, step="needs-input"))
    f.new_issues(old)
    f.manager.tick()
    assert f.runs == []

    comment = Comment(10, 1, OWNER, "please do more", T0, T0)
    f.host.issue_comments = [comment]
    f.polls.append(PollResult(comments=(comment,)))
    f.manager.tick()

    expected = RunKind.REWORK if waiting else RunKind.FIRST
    assert f.runs == [Recorded("worker", 1, expected)]


def test_given_a_completed_closed_issue_when_reopened_then_a_reopen_run_is_scheduled() -> None:
    f = Fixture([slot("worker")])
    claim = POLICY.new_claim(1, Holder(ME, "worker"), T0, "issue/1-x")
    f.store.force_create(claim.replace(state=ClaimState.DONE, step="close"))
    comment = Comment(10, 1, OWNER, "please do more", T0, T0)
    f.host.issue_comments = [comment]
    f.new_issues(replace(issue(1), state="closed"))
    f.manager.tick()
    assert f.runs == []

    f.new_issues(issue(1, minutes=1))
    f.manager.tick()

    assert f.runs == [Recorded("worker", 1, RunKind.REOPEN)]


def test_an_unavailable_worker_is_never_used() -> None:
    f = Fixture([slot("claude", available=False, reason="not logged in")])
    f.new_issues(issue(1))
    f.manager.tick()
    assert f.runs == []
    assert f.host.worker_label[1] == "worker:unserved"


@pytest.mark.parametrize("is_bot", [False, True])
def test_untrusted_issue_is_logged_once_with_its_opener(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, is_bot: bool
) -> None:
    f = Fixture([slot("worker")])
    monkeypatch.setattr(f.host, "role", lambda login: "admin" if login == OWNER.login else "read")
    outsider_issue = replace(issue(1), author=Actor("outsider", is_bot=is_bot))
    with caplog.at_level(logging.INFO):
        for _ in range(3):
            f.new_issues(outsider_issue)
            f.manager.tick()
    assert caplog.messages == [
        "Hawkynt/ShiftDiff#1: ignored issue opened by untrusted author outsider"
    ]
    assert all(record.levelno == logging.INFO for record in caplog.records)
    assert f.runs == []


@pytest.mark.parametrize("is_bot", [False, True])
def test_untrusted_comments_are_logged_once_per_comment_id(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    is_bot: bool,
) -> None:
    f = Fixture([slot("worker")], verdicts=[Verdict("needs-input")])
    monkeypatch.setattr(f.host, "role", lambda login: "admin" if login == OWNER.login else "read")
    f.new_issues(issue(1))
    f.manager.tick()
    f.host.issue_comments = [
        Comment(n, 1, Actor("outsider", is_bot=is_bot), "answer", T0, T0) for n in (10, 11)
    ]
    with caplog.at_level(logging.INFO):
        for _ in range(3):
            f.new_issues(issue(1))
            f.manager.tick()
    assert caplog.messages == [
        f"Hawkynt/ShiftDiff#1: ignored comment {n} by untrusted author outsider" for n in (10, 11)
    ]
    assert all(record.levelno == logging.INFO for record in caplog.records)
    assert len(f.runs) == 1


@pytest.mark.parametrize("is_bot", [False, True])
def test_manager_marker_comments_are_not_logged_as_untrusted(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    is_bot: bool,
) -> None:
    f = Fixture([slot("worker")], verdicts=[Verdict("needs-input")])
    monkeypatch.setattr(f.host, "role", lambda login: "admin" if login == OWNER.login else "read")
    f.new_issues(issue(1))
    f.manager.tick()
    f.host.issue_comments = [
        Comment(10, 1, Actor("outsider", is_bot=is_bot), "<!-- ghiw:test -->", T0, T0)
    ]
    with caplog.at_level(logging.INFO):
        for _ in range(3):
            f.new_issues(issue(1))
            f.manager.tick()
    assert caplog.messages == []
    assert len(f.runs) == 1


def test_a_paused_worker_claims_nothing() -> None:
    f = Fixture([slot("claude", enabled=False), slot("codex", "codex")])
    f.new_issues(issue(1))
    f.manager.tick()
    assert f.runs == [Recorded("codex", 1, RunKind.FIRST)]


def test_issues_wait_queued_while_every_worker_is_paused_and_start_on_resume() -> None:
    f = Fixture([slot("claude", enabled=False)])
    f.new_issues(issue(1))
    f.manager.tick()
    assert f.runs == []
    assert f.host.worker_label[1] == "worker:queued"  # paused is not "no worker can serve it"

    f.manager.workers[0].enabled = True
    f.manager.tick()
    assert f.runs == [Recorded("claude", 1, RunKind.FIRST)]


def test_a_running_worker_shows_its_issue_and_start_time() -> None:
    seen: list[tuple[object, ...]] = []

    def run_issue(watch, slot, handle, issue, comments, kind):  # type: ignore[no-untyped-def]
        seen.append((slot.current, slot.issue_title, slot.started_at, slot.branch))
        f.coordinator.complete(handle)
        return Verdict("merged")

    f = Fixture([slot("claude")])
    f.manager.run_issue = run_issue
    f.new_issues(issue(1))
    f.manager.tick()
    assert seen == [(("Hawkynt/ShiftDiff", 1), "Issue 1", T0, "issue/1-issue-1")]
    worker = f.manager.workers[0]
    assert worker.current is None and worker.step is None and worker.issue_title is None


def test_every_finished_run_is_recorded_for_the_cockpit() -> None:
    from github_issue_worker.application.history import RunRecord

    recorded: list[RunRecord] = []
    f = Fixture([slot("claude", observed_model="claude-opus-5-5")], verdicts=[Verdict("merged")])
    f.manager.on_finished = recorded.append
    f.new_issues(issue(1))
    f.manager.tick()
    (run,) = recorded
    assert (run.repository, run.issue, run.worker, run.agent) == (
        "Hawkynt/ShiftDiff",
        1,
        "claude",
        "claude",
    )
    assert (run.model, run.kind, run.verdict) == ("Claude Opus 5.5", "first", "merged")
    assert run.started == T0 and run.finished == T0


def test_each_worker_runs_one_issue_and_an_agent_added_twice_runs_two() -> None:
    # F12.11: claude added twice on one account takes two issues; the third waits.
    workers = [slot("claude"), slot("claude-2")]
    f = Fixture(workers, verdicts=[Verdict("paused", until=T0 + timedelta(hours=1))] * 3)
    f.limits.limited_until = lambda account: None  # type: ignore[method-assign]
    f.new_issues(issue(1), issue(2, minutes=1), issue(3, minutes=2))
    f.manager.tick()
    assert sorted(run.issue for run in f.runs) == [1, 2]
    assert {run.worker for run in f.runs} == {"claude", "claude-2"}
    assert f.host.worker_label[3] == "worker:queued"


def split_parent(f: Fixture, *children: Issue) -> None:
    """Issue 1 was split into ``children``: labelled, its claim released with step split."""
    f.host.issues[1] = issue(1, frozenset({"worker:split"}))
    f.host.worker_label[1] = "worker:split"
    claim = POLICY.new_claim(1, Holder(ME, "claude"), T0, "issue/1-x")
    f.store.force_create(claim.replace(state=ClaimState.RELEASED, step="split"))
    for child in children:
        f.host.issues[child.number] = child
        f.host.children.setdefault(1, []).append(child.number)


def sub_issue(number: int, state: str = "open", reason: str | None = None) -> Issue:
    body = sub_issue_body(1, SubIssue(f"Part {number}", "", ()))
    return replace(issue(number), body=body, state=state, state_reason=reason)  # type: ignore[arg-type]


def test_a_split_parent_waits_while_a_sub_issue_is_open() -> None:
    f = Fixture([slot("claude")])
    split_parent(f, sub_issue(2, "closed", "completed"), sub_issue(3))
    f.polls.append(PollResult(issues=(f.host.issues[1], f.host.issues[2])))
    f.manager.tick()
    assert f.runs == []
    assert f.host.posted == [] and f.host.closed == []
    assert f.host.worker_label[1] == "worker:split"


def test_a_split_parent_closes_when_its_last_sub_issue_is_completed() -> None:
    f = Fixture([slot("claude")])
    split_parent(f, sub_issue(2, "closed", "completed"), sub_issue(3, "closed", "completed"))
    merged = f"Merged in https://x/pull/50 (m1).\n\n{MARKER_PREFIX}comment -->"
    f.host.issue_comments.append(Comment(70, 3, OWNER, merged, T0, T0))
    f.polls.append(PollResult(issues=(f.host.issues[3],)))
    f.manager.tick()

    assert f.runs == []
    assert f.host.closed == [1]
    ((number, summary),) = f.host.posted
    assert number == 1 and "#2" in summary and "#3" in summary
    assert "https://x/pull/50" in summary
    assert f.host.worker_label[1] is None


def test_a_sub_issue_not_planned_leaves_the_parent_to_a_person() -> None:
    f = Fixture([slot("claude")])
    split_parent(f, sub_issue(2, "closed", "completed"), sub_issue(3, "closed", "not_planned"))
    f.polls.append(PollResult(issues=(f.host.issues[3],)))
    f.manager.tick()
    assert f.host.closed == [] and f.host.posted == []
    assert f.host.worker_label[1] == "worker:split"


def test_a_trusted_comment_on_a_split_parent_queues_a_rework_run() -> None:
    f = Fixture([slot("claude")])
    split_parent(f, sub_issue(2, "closed", "not_planned"))
    note = Comment(80, 1, OWNER, "Do part 2 here after all.", T0, T0)
    f.host.issue_comments.append(note)
    f.polls.append(PollResult(comments=(note,)))
    f.manager.tick()
    assert f.runs == [Recorded("claude", 1, RunKind.REWORK)]


def test_housekeeping_runs_hourly_with_the_claims_held_here_and_anywhere() -> None:
    f = Fixture([slot("claude")], verdicts=[Verdict("paused", until=T0 + timedelta(hours=2))])
    swept: list[tuple[set[int], set[int]]] = []
    f.manager.sweep = lambda watch, mine, claimed: swept.append((mine, claimed))
    other = POLICY.new_claim(5, Holder("laptop-01ab", "codex"), T0, "issue/5-x")
    f.store.force_create(other)
    f.new_issues(issue(1))
    f.manager.tick()
    assert swept == [({1}, {1, 5})]
    f.manager.tick()
    assert len(swept) == 1  # not again within the hour
    f.clock.advance(timedelta(hours=1))
    f.manager.tick()
    assert len(swept) == 2


def test_a_finished_run_leaves_no_blocker_behind() -> None:
    f = Fixture([slot("claude")])
    original = f.run_issue

    def blocked_then_merged(watch, worker, handle, item, comments, kind):  # type: ignore[no-untyped-def]
        worker.blocker = Blocker(
            "CI's pull request run waits for approval to run",
            approvals=(7,),
        )
        return original(watch, worker, handle, item, comments, kind)

    f.manager.run_issue = blocked_then_merged
    f.new_issues(issue(1))
    f.manager.tick()
    assert f.manager.workers[0].blocker is None


def test_the_claim_carries_the_model_and_every_finished_run_for_the_whole_fleet() -> None:
    f = Fixture(
        [slot("claude", observed_model="claude-opus-5-5")],
        verdicts=[Verdict("needs-input"), Verdict("merged")],
    )
    f.new_issues(issue(1))
    f.manager.tick()
    claim = f.store.current(1)
    assert claim is not None and claim.model == "Claude Opus 5.5"  # shown on other managers
    assert [(run.manager, run.model, run.verdict) for run in claim.runs] == [
        (ME, "Claude Opus 5.5", "needs-input")
    ]


def test_labeled_mode_ignores_issues_without_the_worker_label_and_works_labeled_ones() -> None:
    f = Fixture([slot("claude")])
    f.watch.mode = "labeled"
    f.new_issues(issue(1, frozenset({"bug"})), issue(2, frozenset({"worker"}), minutes=1))
    f.manager.tick()

    assert f.runs == [Recorded("claude", 2, RunKind.FIRST)]
    assert 1 not in f.host.worker_label
    assert f.store.current(1) is None

    # Adding the `worker` label later makes the issue eligible in labeled mode.
    f.new_issues(issue(1, frozenset({"bug", "worker"}), minutes=2))
    f.manager.tick()
    assert [run.issue for run in f.runs] == [2, 1]


@pytest.mark.parametrize("mode", ["all", "labeled"])
def test_worker_skip_is_honoured_in_every_mode_and_clears_a_queued_issue(mode: str) -> None:
    f = Fixture([slot("claude")], verdicts=[Verdict("paused", until=T0 + timedelta(hours=1))])
    f.watch.mode = mode  # type: ignore[assignment]
    labels = frozenset({"worker"}) if mode == "labeled" else frozenset()
    f.new_issues(
        issue(1, labels),
        issue(2, labels, minutes=1),
        issue(3, labels | {"worker:skip"}, minutes=2),
    )
    f.manager.tick()

    assert [run.issue for run in f.runs] == [1]
    assert f.host.worker_label[2] == "worker:queued"
    assert 3 not in f.host.worker_label

    # Issue 2 is now labelled worker:skip while waiting in the queue.
    f.new_issues(issue(2, labels | {"worker:queued", "worker:skip"}, minutes=3))
    f.clock.advance(timedelta(hours=1, minutes=1))
    f.manager.tick()

    assert f.host.worker_label[2] is None
    assert [run.issue for run in f.runs] == [1, 1]


def test_worker_skip_on_a_paused_or_adopted_claim_releases_the_claim_without_resuming() -> None:
    reset = T0 + timedelta(hours=2)
    f = Fixture([slot("claude", account="anthropic")], verdicts=[Verdict("paused", until=reset)])
    f.new_issues(issue(1))
    f.manager.tick()
    assert f.store.current(1) is not None and f.store.current(1).state is ClaimState.PAUSED  # type: ignore[union-attr]

    # Before the limit resets, the maintainer adds worker:skip to the paused issue.
    f.new_issues(issue(1, frozenset({"worker:paused", "worker:skip"}), minutes=5))
    f.manager.tick()

    current = f.store.current(1)
    assert (
        current is not None and current.state is ClaimState.RELEASED and current.step == "skipped"
    )
    assert f.host.worker_label[1] is None
    assert len(f.runs) == 1


def test_given_an_older_issue_and_a_newer_priority_high_one_then_high_is_claimed_first() -> None:
    f = Fixture([slot("claude")], verdicts=[Verdict("paused", until=T0 + timedelta(hours=1))])
    f.new_issues(issue(1), issue(2, frozenset({"priority:high"}), minutes=5))
    f.manager.tick()
    assert [run.issue for run in f.runs] == [2]
    assert f.host.worker_label[1] == "worker:queued"


def test_given_an_older_priority_low_issue_and_a_newer_plain_one_then_plain_goes_first() -> None:
    f = Fixture([slot("claude")], verdicts=[Verdict("needs-input"), Verdict("merged")])
    f.new_issues(issue(1, frozenset({"priority:low"})), issue(2, minutes=5))
    f.manager.tick()
    assert [run.issue for run in f.runs] == [2, 1]


def test_given_a_waiting_issue_labelled_priority_high_then_the_label_alone_queues_nothing() -> None:
    f = Fixture([slot("claude")], verdicts=[Verdict("needs-input")])
    f.new_issues(issue(1))
    f.manager.tick()
    assert [run.issue for run in f.runs] == [1]
    relabelled = issue(1, frozenset({"priority:high"}), minutes=30)
    f.new_issues(relabelled)
    f.manager.tick()
    assert [run.issue for run in f.runs] == [1]


def test_given_a_priority_high_issue_claimed_elsewhere_then_the_next_candidate_is_claimed() -> None:
    f = Fixture([slot("claude")])
    f.store.force_create(POLICY.new_claim(5, Holder("laptop-01ab", "codex"), T0, "issue/5-x"))
    f.new_issues(issue(5, frozenset({"priority:high"}), minutes=5), issue(6, minutes=9))
    f.manager.tick()
    assert f.runs == [Recorded("claude", 6, RunKind.FIRST)]


def stalled_claim(takeovers: int) -> Claim:
    claim = POLICY.new_claim(5, Holder("laptop-01ab", "codex"), T0, "issue/5-x")
    return claim.replace(takeovers=takeovers, step="verify")


def test_given_an_abandoned_claim_below_max_takeovers_when_polled_then_it_is_taken_over() -> None:
    f = Fixture([slot("claude")])
    f.store.force_create(stalled_claim(2))
    f.clock.advance(timedelta(days=8))
    f.new_issues(issue(5))
    f.manager.tick()
    assert f.runs == [Recorded("claude", 5, RunKind.CONTINUATION)]


def test_given_max_takeovers_without_progress_when_abandoned_again_then_the_issue_fails() -> None:
    f = Fixture([slot("claude")])
    f.store.force_create(stalled_claim(3))
    f.clock.advance(timedelta(days=8))
    f.new_issues(issue(5))
    f.manager.tick()

    assert f.runs == []
    claim = f.store.current(5)
    assert claim is not None
    assert claim.state is ClaimState.RELEASED and claim.step == "failed"
    assert f.host.worker_label[5] == "worker:failed"
    [(number, body)] = f.host.posted
    assert number == 5
    assert "3 takeovers" in body and "`verify`" in body and "laptop-01ab/codex" in body


def test_given_a_failed_stalled_issue_then_only_a_trusted_comment_brings_it_back() -> None:
    f = Fixture([slot("claude")])
    f.store.force_create(stalled_claim(3))
    f.clock.advance(timedelta(days=8))
    f.new_issues(issue(5))
    f.manager.tick()
    f.manager.tick()
    assert f.runs == []

    comment = Comment(10, 5, OWNER, "try again", f.clock.now(), f.clock.now())
    f.host.issue_comments = [comment]
    f.polls.append(PollResult(comments=(comment,)))
    f.manager.tick()
    assert f.runs == [Recorded("claude", 5, RunKind.REWORK)]


def test_removing_a_repository_stops_scheduling_and_waits_through_run_recording() -> None:
    jobs = []
    f = Fixture([slot("w")])
    f.manager.spawn = jobs.append
    f.new_issues(issue(1))
    f.manager.tick()
    pending = f.manager.stop_repository(f.watch)
    assert len(pending) == 1 and not pending[0][1].is_set()
    assert f.watch.stopping.is_set()
    f.manager.on_finished = lambda record: pytest.fail("recording is replaced below")
    recorded = []
    f.manager.on_finished = lambda record: recorded.append(not pending[0][1].is_set())
    jobs.pop()()
    assert pending[0][1].is_set() and recorded == [True]
    f.new_issues(issue(2))
    f.manager.tick()
    assert not jobs


def test_removal_keeps_worker_busy_until_claim_history_recording_has_finished() -> None:
    f = Fixture([slot("w")])
    observed = []
    f.manager.on_finished = lambda record: observed.append(f.manager.workers[0].busy)
    f.new_issues(issue(1))
    f.manager.tick()
    assert observed == [True]
    assert not f.manager.workers[0].busy


def test_given_a_paused_manager_when_issues_arrive_then_nothing_is_claimed_labelled_or_run() -> (
    None
):
    f = Fixture([slot("claude")])
    ensured: list[bool] = []
    f.host.ensure_worker_labels = lambda: ensured.append(True)  # type: ignore[method-assign]
    paused = True
    f.manager.paused = lambda: paused
    f.new_issues(issue(1))

    f.manager.tick()

    assert not f.runs
    assert f.store.current(1) is None
    assert f.host.worker_label == {}
    assert ensured == []

    paused = False
    f.manager.tick()  # nothing new is polled: the issue seen while paused is still pending
    assert f.runs == [Recorded("claude", 1, RunKind.FIRST)]
    assert ensured == [True]


def test_given_a_paused_manager_when_it_holds_a_claim_then_the_work_does_not_continue() -> None:
    f = Fixture([slot("claude")], verdicts=[Verdict("paused")])
    f.new_issues(issue(1))
    f.manager.tick()
    assert len(f.runs) == 1 and f.store.current(1).state.holds
    paused = True
    f.manager.paused = lambda: paused
    f.polls.append(PollResult(issues=(issue(1),)))
    f.manager.tick()
    assert len(f.runs) == 1
    paused = False
    f.manager.tick()
    assert len(f.runs) == 2


def test_given_issues_switched_off_when_an_issue_arrives_then_it_is_neither_labelled_nor_run() -> (
    None
):
    f = Fixture([slot("claude")])
    f.watch.issues = False
    f.new_issues(issue(1))
    f.manager.tick()
    assert not f.runs and f.store.current(1) is None and f.host.worker_label == {}


def test_given_issues_switched_off_when_one_is_held_then_its_work_still_finishes() -> None:
    f = Fixture([slot("claude")], verdicts=[Verdict("paused")])
    f.new_issues(issue(1))
    f.manager.tick()
    assert len(f.runs) == 1 and f.store.current(1).state.holds
    f.watch.issues = False
    f.manager.tick()
    assert len(f.runs) == 2  # the paused claim continues to its end


def _old_issue(f: Fixture, number: int = 5) -> Issue:
    """Open since before the watch began, untouched since: only the backlog finds it."""
    old = issue(number, minutes=-180)
    f.host.issues[number] = old
    return old


def test_given_backlog_on_when_an_old_issue_is_open_then_a_worker_claims_it() -> None:
    f = Fixture([slot("claude")])
    f.watch.process_backlog = True
    _old_issue(f)
    f.manager.tick()
    assert f.runs == [Recorded("claude", 5, RunKind.FIRST)]


def test_given_backlog_off_when_an_old_issue_is_open_then_it_is_left_alone() -> None:
    f = Fixture([slot("claude")])
    _old_issue(f)
    f.manager.tick()
    assert not f.runs


def test_given_backlog_on_when_ticking_again_then_open_issues_are_listed_once() -> None:
    f = Fixture([slot("claude")], verdicts=[Verdict("needs-input")])
    f.watch.process_backlog = True
    _old_issue(f)
    listed: list[int] = []
    original = f.host.open_issues
    f.host.open_issues = lambda: (listed.append(1), original())[1]  # type: ignore[method-assign]
    f.manager.tick()
    f.manager.tick()
    assert listed == [1]


def test_given_backlog_switched_on_later_when_ticking_then_the_backlog_is_taken_up() -> None:
    f = Fixture([slot("claude")])
    _old_issue(f)
    f.manager.tick()
    assert not f.runs
    f.watch.process_backlog = True
    f.manager.tick()
    assert f.runs == [Recorded("claude", 5, RunKind.FIRST)]


def test_given_a_blocked_run_then_only_its_issue_waits_and_the_account_keeps_working() -> None:
    # F8.5: a machine problem is no usage limit; the other workers on the account go on.
    until = T0 + timedelta(hours=1)
    f = Fixture(
        [slot("claude", account="anthropic"), slot("claude-2", account="anthropic")],
        verdicts=[Verdict("blocked", until=until, detail="blocked on this machine: no pytest")],
    )
    f.new_issues(issue(1))
    f.manager.tick()
    assert "anthropic" not in f.limits.until
    f.new_issues(issue(2, minutes=1))
    f.manager.tick()
    assert [run.issue for run in f.runs] == [1, 2]

    f.clock.advance(timedelta(hours=1, minutes=1))
    f.manager.tick()
    assert f.runs[-1] == Recorded(f.runs[-1].worker, 1, RunKind.CONTINUATION)
