"""F7.9 to F7.12: pull requests are left to the merge train, and the worker takes the next issue."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from github_issue_worker.application.coordinator import ClaimHandle
from github_issue_worker.application.history import RunRecord
from github_issue_worker.application.issue_run import IssueRun, RunSettings, Verdict
from github_issue_worker.application.manager import RepositoryWatch, WorkerSlot
from github_issue_worker.application.poller import PollResult
from github_issue_worker.domain.claim import ClaimState, Holder
from github_issue_worker.domain.issue import Comment, Issue
from github_issue_worker.domain.outcome import Outcome
from github_issue_worker.domain.work import RunKind
from github_issue_worker.ports.agents import AgentRun, RunReport
from github_issue_worker.ports.repository import Check, PullRequest, TrainStatus
from github_issue_worker.product import MARKER_PREFIX
from tests.application.run_fakes import FakeWorkspace
from tests.application.test_manager import ME, OWNER, T0, Fixture, issue, slot
from tests.application.test_pull_request_work import opened

RUN_URL = "https://github.com/Hawkynt/ShiftDiff/actions/runs/77"
GREEN = [Check("smoke", "completed", "success", id=1)]
RED = [Check("smoke", "completed", "failure", "2 failed", id=2)]


class TrainFixture(Fixture):
    """The manager with real issue runs, on a faked host, workspace and agent."""

    def __init__(self, tmp_path: Path, method: str = "train") -> None:
        super().__init__([slot("claude")])
        self.method = method
        self.workspace = FakeWorkspace(tmp_path)
        self.workspace.head_listener = self.host.head_of.__setitem__
        self.host.link_listener = self.workspace.remote.__setitem__
        self.prompts: list[tuple[int, str]] = []
        self.records: list[RunRecord] = []
        self.during: Callable[[], None] = lambda: None
        self.slept = 0
        self.watch.merge_train = method in ("train", "auto")
        self.manager.run_issue = self.work
        self.manager.on_finished = self.records.append
        self.manager.clean = lambda watch, number, branch: self.workspace.remove(
            watch.name, number, branch
        )

    def work(
        self,
        watch: RepositoryWatch,
        worker: WorkerSlot,
        handle: ClaimHandle,
        item: Issue,
        comments: tuple[Comment, ...],
        kind: RunKind,
    ) -> Verdict:
        worker.worked = True

        def agent(run: AgentRun) -> RunReport:
            self.prompts.append((item.number, run.prompt))
            self.workspace.add_commit(item.number, f"+ part {len(self.prompts)}\n\n+ done")
            self.during()
            return RunReport("s", Outcome("done", "ok", scenarios=("Given a When b Then c",)))

        def sleep(seconds: float) -> None:
            self.slept += 1
            self.clock.advance(timedelta(seconds=seconds))

        return IssueRun(
            host=self.host,
            workspace=self.workspace,
            coordinator=self.coordinator,
            agent=agent,
            verify=lambda tree: (True, "green"),
            sessions={},
            clock=self.clock,
            sleep=sleep,
            settings=RunSettings(
                worker=worker.name, merge_method=self.method, understand_first=False
            ),
            trusted=lambda login: True,
        ).run(handle, item, comments, kind)

    def later(self) -> None:
        self.clock.advance(timedelta(minutes=6))
        self.manager.tick()

    def pull(self, number: int = 100) -> PullRequest:
        return self.host.pulls[number]

    def head(self, number: int = 100) -> str:
        return self.host.head_of[self.host.pull_bodies[number][0]]

    def land(self, number: int = 100) -> None:
        self.host.pulls[number] = replace(
            self.pull(number), merged=True, state="closed", merge_sha="5afe"
        )

    def say(self, on: int, comment: int, body: str) -> None:
        said = Comment(comment, on, OWNER, body, self.clock.now(), self.clock.now())
        self.host.issue_comments.append(said)

    def step(self, number: int) -> str:
        claim = self.store.current(number)
        assert claim is not None
        return claim.step if not claim.state.holds else f"held at {claim.step}"


def handed(tmp_path: Path) -> TrainFixture:
    """Issue 1 is done and its pull request, #100, is at the train."""
    f = TrainFixture(tmp_path)
    f.new_issues(issue(1))
    f.manager.tick()
    assert f.step(1) == "train" and len(f.prompts) == 1
    return f


def reject(f: TrainFixture, number: int = 100) -> None:
    f.host.train_statuses[f.head(number)] = TrainStatus("failure", "the battery failed", RUN_URL)
    f.host.run_jobs[RUN_URL] = [Check("full (windows)", "completed", "failure", id=9)]
    f.host.job_logs[9] = "AssertionError: path separator"


def test_a_worker_takes_the_next_issue_while_the_train_has_the_first_and_repairs_it_when_red(
    tmp_path: Path,
) -> None:
    f = TrainFixture(tmp_path)
    f.new_issues(issue(1))
    f.manager.tick()
    assert f.host.worker_label[1] == "worker:train"
    claim = f.store.current(1)
    assert claim is not None and claim.state is ClaimState.RELEASED
    assert f.host.merged == [] and f.slept == 0

    f.new_issues(issue(2))
    f.manager.tick()
    assert [number for number, _ in f.prompts] == [1, 2]
    assert f.step(1) == f.step(2) == "train"

    reject(f)
    f.later()
    assert [number for number, _ in f.prompts] == [1, 2, 1]
    assert "the battery failed" in f.prompts[-1][1]
    assert "AssertionError: path separator" in f.prompts[-1][1]
    assert f.step(1) == "train" and f.head() == "c3"

    f.land()
    f.later()
    assert f.host.closed == [1] and f.step(1) == "done" and f.step(2) == "train"
    assert f.host.merged == []  # the manager itself merged nothing


def test_a_pull_request_the_train_can_take_wakes_nobody(tmp_path: Path) -> None:
    f = handed(tmp_path)
    f.host.checks_of[f.head()] = [*GREEN, Check("full", "in_progress", None, id=5)]
    f.host.train_statuses[f.head()] = TrainStatus("pending")
    f.host.states = ["blocked"]
    for _ in range(3):
        f.later()
    assert len(f.prompts) == 1 and f.step(1) == "train"


def test_the_train_is_asked_every_five_minutes_not_every_poll(tmp_path: Path) -> None:
    f = handed(tmp_path)
    f.later()
    reject(f)
    f.clock.advance(timedelta(minutes=1))
    f.manager.tick()
    assert len(f.prompts) == 1
    f.later()
    assert len(f.prompts) == 2


def test_a_red_check_is_repaired_unless_a_newer_run_of_it_passed(tmp_path: Path) -> None:
    f = handed(tmp_path)
    f.host.checks_of[f.head()] = [*RED, Check("smoke", "completed", "success", id=3)]
    f.later()
    assert len(f.prompts) == 1

    f.host.checks_of[f.head()] = RED
    f.later()
    assert "2 failed" in f.prompts[-1][1] and f.step(1) == "train"


def test_a_conflict_is_rebased_without_the_agent_and_handed_back(tmp_path: Path) -> None:
    f = handed(tmp_path)
    f.host.states = ["dirty"]
    f.later()
    assert len(f.prompts) == 1 and len(f.workspace.pushes) == 2
    assert f.step(1) == "train"


def test_needs_rebase_counts_only_while_the_base_is_ahead(tmp_path: Path) -> None:
    f = handed(tmp_path)
    f.host.pulls[100] = replace(f.pull(), labels=frozenset({"needs-rebase"}))
    f.later()  # the label is left over from before the last push
    assert len(f.workspace.pushes) == 1

    f.host.outdated.add(f.head())
    f.host.states = ["clean"]
    f.later()
    assert len(f.workspace.pushes) == 2 and f.step(1) == "train"


@pytest.mark.parametrize("on", [1, 100])
def test_a_trusted_comment_on_the_issue_or_the_pull_request_is_worked_once(
    tmp_path: Path, on: int
) -> None:
    f = handed(tmp_path)
    f.say(on, 50, "Also retry on 503.")
    f.later()
    assert len(f.prompts) == 2 and "Also retry on 503." in f.prompts[-1][1]
    f.later()
    assert len(f.prompts) == 2


def test_the_merge_command_is_left_to_the_train(tmp_path: Path) -> None:
    f = handed(tmp_path)
    f.say(100, 50, "/merge")
    f.later()
    assert len(f.prompts) == 1


def test_a_pull_request_in_the_running_batch_is_not_pushed_to(tmp_path: Path) -> None:
    f = handed(tmp_path)
    f.host.batches = [frozenset({100})]
    f.host.states = ["dirty"]
    f.host.checks_of[f.head()] = RED
    f.later()
    assert len(f.records) == 1 and len(f.workspace.pushes) == 1  # no run was even started

    f.host.batches = [frozenset({7})]
    f.later()
    assert len(f.workspace.pushes) == 2


def test_a_worker_waits_with_its_push_until_the_batch_ended(tmp_path: Path) -> None:
    f = handed(tmp_path)
    f.say(1, 50, "Also retry on 503.")
    f.host.batches = [frozenset({100}), frozenset({100}), frozenset()]
    f.later()
    assert f.slept == 2 and len(f.workspace.pushes) == 2 and f.step(1) == "train"


def test_work_the_batch_overtook_goes_into_a_new_pull_request(tmp_path: Path) -> None:
    f = handed(tmp_path)
    f.say(1, 50, "Also retry on 503.")
    f.during = f.land
    f.later()
    assert sorted(f.host.pulls) == [100, 101] and f.step(1) == "train"
    f.during = lambda: None
    f.land(101)
    f.later()
    assert f.step(1) == "done" and f.host.closed == [1]
    assert "Merged in https://x/pull/101" in f.host.posted[-1][1]


def test_repair_rounds_count_across_hand_overs_and_end_in_a_question(tmp_path: Path) -> None:
    f = handed(tmp_path)
    for _ in range(6):
        reject(f)
        f.later()
    assert len(f.prompts) == 1 + 3
    assert f.step(1) == "needs-input" and f.host.worker_label[1] == "worker:needs-input"

    f.say(1, 50, "Try the other lock.")
    f.polls.append(PollResult(comments=(f.host.issue_comments[-1],)))
    f.manager.tick()
    claim = f.store.current(1)
    assert claim is not None and claim.step == "train" and claim.repairs == 1


def test_a_merge_by_the_train_ends_the_issue_like_one_by_the_manager(tmp_path: Path) -> None:
    f = handed(tmp_path)
    f.land()
    f.later()
    branch = "issue/1-issue-1"
    assert f.host.closed == [1] and f.host.deleted_branches == [branch]
    assert f.workspace.removed == [1] and f.host.worker_label[1] is None
    number, text = f.host.posted[-1]
    assert number == 1 and text.startswith("Merged in https://x/pull/100 (5afe).\n\n+ part 1")
    assert "Given" not in text
    claim = f.store.current(1)
    assert claim is not None and claim.state is ClaimState.DONE
    assert [(run.verdict, run.finished) for run in claim.runs] == [("merged", f.clock.now())]
    assert [record.verdict for record in f.records] == ["handed-over", "merged"]
    assert f.records[0].started == f.records[1].started
    said = len(f.host.posted)
    f.later()
    assert len(f.host.posted) == said


def test_a_merge_closed_by_its_keyword_is_finished_too(tmp_path: Path) -> None:
    f = handed(tmp_path)
    f.land()
    f.host.closed.append(1)
    f.later()
    assert f.step(1) == "done" and f.host.closed == [1]


def test_a_crash_while_finishing_is_taken_up_after_a_restart(tmp_path: Path) -> None:
    f = handed(tmp_path)
    f.land()
    stored = f.store.read(1)
    assert stored is not None
    f.coordinator.move(ClaimHandle(stored.version, stored.claim), Holder(ME, "claude"))
    f.host.posted.append((1, "x"))
    f.host.issue_comments.append(
        Comment(9, 1, OWNER, f"Merged in https://x/pull/100 (5afe). {MARKER_PREFIX}x -->", T0, T0)
    )
    f.manager._adopted.clear()
    f.later()
    f.later()
    assert f.step(1) == "done" and len(f.prompts) == 1
    assert f.host.posted[-1] == (1, "x")  # it was already said
    assert not f.manager._own


def test_a_pull_request_closed_unmerged_parks_the_issue(tmp_path: Path) -> None:
    f = handed(tmp_path)
    f.host.pulls[100] = replace(f.pull(), state="closed")
    f.later()
    assert f.step(1) == "needs-input" and f.host.worker_label[1] == "worker:needs-input"
    assert "closed without a merge" in f.host.posted[-1][1] and f.host.closed == []


def test_a_busy_worker_keeps_the_train_label_until_it_is_free(tmp_path: Path) -> None:
    f = handed(tmp_path)
    reject(f)
    f.manager.workers[0].enabled = False
    f.later()
    assert f.host.worker_label[1] == "worker:train" and len(f.prompts) == 1
    f.manager.workers[0].enabled = True
    f.manager.tick()
    assert len(f.prompts) == 2


def test_a_stacked_pull_request_moves_to_the_default_branch_once_its_base_landed(
    tmp_path: Path,
) -> None:
    f = handed(tmp_path)
    below = PullRequest(90, "b", "https://x/pull/90", "unknown", base_ref="main")
    f.host.branch_pulls["feature"] = [below]
    f.host.pulls[100] = replace(f.pull(), base_ref="feature")
    f.later()
    assert f.host.retargeted == []
    f.host.branch_pulls["feature"] = [replace(below, state="closed", merged=True)]
    f.later()
    assert f.host.retargeted == [(100, "main")]


def test_the_configured_base_branch_is_no_stack(tmp_path: Path) -> None:
    f = handed(tmp_path)
    f.watch.base_branch = "develop"
    f.host.branch_pulls["develop"] = [
        PullRequest(90, "b", "https://x/pull/90", "unknown", merged=True, state="closed")
    ]
    f.host.pulls[100] = replace(f.pull(), base_ref="develop")
    f.later()
    assert f.host.retargeted == []


def test_somebody_elses_pull_request_is_handed_over_and_repaired_too(tmp_path: Path) -> None:
    f = TrainFixture(tmp_path)
    f.watch.pull_requests = True
    opened(f, checks=GREEN)
    f.workspace.remote["retry-uploads"] = "head-1"
    f.manager.tick()
    assert f.step(7) == "train" and f.prompts == [] and f.host.merged == []

    reject(f, 7)
    f.later()
    assert "path separator" in f.prompts[-1][1] and f.workspace.ff_pushes == ["retry-uploads"]
    assert f.step(7) == "train"

    f.land(7)
    f.later()
    assert f.step(7) == "done" and f.host.closed == [] and f.host.deleted_branches == []


def test_without_a_train_nothing_is_asked_of_it(tmp_path: Path) -> None:
    f = TrainFixture(tmp_path, method="squash")
    f.host.batches = []  # asking would fail
    f.new_issues(issue(1))
    f.manager.tick()
    assert f.step(1) == "done" and f.host.merged == [(100, "squash", "c1")]
