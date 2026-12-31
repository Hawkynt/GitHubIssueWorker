"""F4.8, F4.9: several issues that fit together are worked in one run, and one may leave it."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from github_issue_worker.application.coordinator import ClaimHandle
from github_issue_worker.application.history import (
    LedgerRow,
    RunRecord,
    fleet_records,
    kpis,
    merged_history,
    model_ledger,
)
from github_issue_worker.application.issue_run import IssueRun, RunSettings, Verdict
from github_issue_worker.application.manager import Manager, RepositoryWatch, WorkerSlot
from github_issue_worker.application.repository_removal import release_repository
from github_issue_worker.domain.backlog import BacklogFilter
from github_issue_worker.domain.bundle import Bundle
from github_issue_worker.domain.claim import Claim, ClaimState, Holder, RunEntry
from github_issue_worker.domain.issue import Comment, Issue
from github_issue_worker.domain.outcome import BundleAnswer, Outcome, Question
from github_issue_worker.domain.queue import FleetOrder
from github_issue_worker.domain.run_limit import RunCutOff
from github_issue_worker.domain.work import RunKind
from github_issue_worker.ports.agents import AgentRun, RunReport, UsageLimit
from github_issue_worker.ports.github import GitHubError
from github_issue_worker.ports.repository import Check, PullRequest
from github_issue_worker.product import MARKER_PREFIX
from tests.application.run_fakes import FakeWorkspace
from tests.application.test_backlog import backlog, changed, old
from tests.application.test_manager import ME, OWNER, Fixture, issue, slot

OTHER = "laptop-01ab"
QUESTION = Question("Which one?", ("a", "b"), "a")


class BundleFixture(Fixture):
    """The manager with real issue runs, on a faked host, workspace and agent."""

    def __init__(self, tmp_path: Path, method: str = "squash", most: int = 3) -> None:
        super().__init__([slot("claude")])
        self.method = method
        self.workspace = FakeWorkspace(tmp_path)
        self.workspace.head_listener = self.host.head_of.__setitem__
        self.host.link_listener = self.workspace.remote.__setitem__
        self.watch.max_bundle = most
        self.watch.merge_train = method == "train"
        self.manager.run_issue = self.work
        post = self.host.comment

        def comment(on: int, body: str) -> None:
            """What a manager posts is read again by the runs after it."""
            post(on, body)
            newest = max((said.id for said in self.host.issue_comments), default=0)
            self.say(on, newest + 1, f"{body}\n\n{MARKER_PREFIX}by {ME} -->")

        self.host.comment = comment  # type: ignore[method-assign]
        self.unfit: set[int] = set()
        self.understand: Callable[[RunReport], RunReport] = lambda report: report
        self.implement: Callable[[int], RunReport | None] = lambda number: None
        self.unclear: set[int] = set()
        """Candidates the understanding run has a question about."""
        self.prompts: list[tuple[int, str, str]] = []
        self.verified = 0
        self.shortage = ""

    def commits(self, number: int, *issues: int) -> None:
        for item in issues:
            self.workspace.add_commit(number, f"+ part (#{item})\n\n+ change of {item}")

    def apart(self, **files: str) -> None:
        """Let the run commit ``i<issue>`` with changes to the files of the given letters."""

        def work(number: int) -> None:
            if not self.workspace.trees[number]:
                for name, touched in files.items():
                    item = name.removeprefix("i")
                    self.workspace.add_commit(
                        number, f"+ part (#{item})\n\n+ change of {item}", *touched
                    )

        self.implement = work

    def agent(self, number: int, run: AgentRun) -> RunReport:
        claim = self.claim(number)
        first = "understand the issue, change nothing" in run.prompt
        self.prompts.append((number, "understand" if first else "implement", run.prompt))
        if first:
            answers = tuple(
                BundleAnswer(n, False, f"reason {n}", questions=(QUESTION,))
                if n in self.unclear
                else BundleAnswer(n, n not in self.unfit, f"reason {n}", f"Restated {n}.")
                for n in claim.companions
            )
            return self.understand(
                RunReport("s", Outcome("done", "ok", restatement="Restated.", bundle=answers))
            )
        special = self.implement(number)
        if special is not None:
            return special
        if not self.workspace.trees[number]:
            self.commits(number, number, *claim.companions)
        return RunReport("s", Outcome("done", "ok"))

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

        def verify(tree: Path) -> tuple[bool, str]:
            self.verified += 1
            return True, "green"

        return IssueRun(
            host=self.host,
            workspace=self.workspace,
            coordinator=self.coordinator,
            agent=lambda run: self.agent(item.number, run),
            verify=verify,
            sessions={},
            clock=self.clock,
            sleep=lambda seconds: self.clock.advance(timedelta(seconds=seconds)),
            settings=RunSettings(worker=worker.name, merge_method=self.method, areas=watch.areas),
            trusted=lambda login: True,
            disk_shortage=lambda: self.shortage,
        ).run(handle, item, comments, kind)

    def claim(self, number: int) -> Claim:
        claim = self.store.current(number)
        assert claim is not None
        return claim

    def later(self, by: timedelta = timedelta(minutes=6)) -> None:
        self.clock.advance(by)
        self.manager.tick()

    def say(self, on: int, comment: int, body: str) -> None:
        said = Comment(comment, on, OWNER, body, self.clock.now(), self.clock.now())
        self.host.issue_comments.append(said)

    def told(self, number: int) -> str:
        return "\n".join(body for on, body in self.host.posted if on == number)

    def runs_of(self, phase: str) -> list[int]:
        return [number for number, what, _ in self.prompts if what == phase]

    def three(self) -> None:
        self.new_issues(*(issue(n, minutes=n) for n in (1, 2, 3)))
        self.manager.tick()


def label(f: BundleFixture, number: int, *labels: str) -> None:
    f.host.issues[number] = replace(f.host.issues[number], labels=frozenset(labels))


def another_manager(f: BundleFixture) -> Manager:
    return Manager(
        manager_id=OTHER,
        manager_tags=frozenset(),
        repositories=[replace(f.watch)],
        workers=[slot("codex", "codex", "b")],
        poll=f.poll,
        poll_states={},
        limits=f.limits,
        clock=f.clock,
        trusted_users=(),
        run_issue=f.work,
        spawn=lambda job: job(),
    )


def test_three_small_issues_end_in_one_test_run_and_are_all_closed(tmp_path: Path) -> None:
    f = BundleFixture(tmp_path)
    f.new_issues(*(issue(n, minutes=n) for n in (1, 2, 3)))
    f.say(3, 5, "Mind the tabs.")
    f.manager.tick()

    assert f.runs_of("understand") == f.runs_of("implement") == [1]
    assert f.verified == 1 and len(f.workspace.pushes) == 1
    assert sorted(f.host.closed) == [1, 2, 3] and f.host.merged == [(100, "squash", "c3")]
    pull = f.host.pulls[100]
    assert pull.title == "+ Issue 1 (with #2, #3)"
    assert pull.body.endswith("\n\nCloses #1\nCloses #2\nCloses #3")
    for number in (1, 2, 3):
        claim = f.claim(number)
        assert claim.state is ClaimState.DONE and claim.bundle is None
        assert f.host.worker_label[number] is None
        assert "Merged in https://x/pull/100" in f.told(number)
    assert "Restated 2." in f.told(2) and "- #3 fits: reason 3" in f.told(1)
    brief = f.prompts[-1][2]
    assert "### Issue #2: Issue 2" in brief and "Restated 3." in brief
    assert "wrote on #3:\n\nMind the tabs." in brief and "one commit per issue" in brief


def test_by_default_every_issue_has_its_own_run(tmp_path: Path) -> None:
    assert RepositoryWatch.__dataclass_fields__["max_bundle"].default == 1
    f = BundleFixture(tmp_path, most=1)
    f.three()
    f.later()
    f.later()
    assert f.runs_of("implement") == [1, 2, 3] and f.verified == 3


def test_no_more_issues_than_the_limit_are_claimed(tmp_path: Path) -> None:
    f = BundleFixture(tmp_path, most=2)
    f.three()
    assert "Closes #2" in f.host.pulls[100].body and "Closes #3" not in f.host.pulls[100].body
    assert f.runs_of("implement") == [1, 3]  # the worker was free again


def test_what_does_not_fit_is_released_at_once_and_worked_on_its_own(tmp_path: Path) -> None:
    f = BundleFixture(tmp_path)
    f.unfit = {2}
    seen: list[tuple[ClaimState, str | None]] = []

    def look(number: int) -> None:
        if number == 1:
            seen.append((f.claim(2).state, f.host.worker_label[2]))

    f.implement = look
    f.three()
    assert seen == [(ClaimState.RELEASED, "worker:queued")]
    assert f.host.pulls[100].body.endswith("Closes #1\nCloses #3")
    assert "Restated 2." not in f.told(2) and "- #2 is worked on its own: reason 2" in f.told(1)
    f.later()
    assert f.runs_of("understand") == f.runs_of("implement") == [1, 2]
    assert sorted(f.host.closed) == [1, 2, 3]


def test_urgent_started_and_unserved_issues_are_not_taken_along(tmp_path: Path) -> None:
    f = BundleFixture(tmp_path, most=9)
    f.coordinator.claim(4, Holder(OTHER, "codex"), "issue/4")
    f.new_issues(
        issue(1),
        issue(2, frozenset({"agent:codex"}), 1),
        issue(4, minutes=2),
        issue(5, minutes=3),
    )
    f.manager.tick()
    assert sorted(f.host.closed) == [1, 5]
    f.new_issues(issue(6, frozenset({"priority:high"})), issue(7, minutes=1))
    f.manager.tick()
    assert f.runs_of("implement") == [1, 6, 7]


def test_a_question_before_the_work_frees_the_others(tmp_path: Path) -> None:
    f = BundleFixture(tmp_path)
    asks = RunReport("s", Outcome("needs-input", "Unclear.", questions=(QUESTION,)))
    f.understand = lambda report: asks if f.runs_of("understand") == [1] else report
    f.three()
    f.later()
    assert f.claim(1).bundle is None and f.runs_of("implement") == [2, 3]
    assert sorted(f.host.closed) == [2, 3] and f.claim(1).step == "needs-input"


ASKS = RunReport("s", Outcome("needs-input", "Unclear.", questions=(QUESTION,)))


def leaves(number: int, *questions: Question) -> RunReport:
    """The run is done, but for one issue of the bundle."""
    answer = BundleAnswer(number, False, "The format is unknown.", questions=questions)
    return RunReport("s", Outcome("done", "ok", bundle=(answer,)))


def take_out(f: BundleFixture, number: int, issue: int) -> None:
    tree = f.workspace.trees[number]
    tree[:] = [commit for commit in tree if f"(#{issue})" not in commit.message]


def test_a_question_about_a_candidate_is_answered_and_worked_by_another_manager(
    tmp_path: Path,
) -> None:
    f = BundleFixture(tmp_path)
    f.unclear = {3}
    seen: list[tuple[ClaimState, str, str | None]] = []

    def look(number: int) -> None:
        if number == 1:
            seen.append((f.claim(3).state, f.claim(3).step, f.host.worker_label[3]))

    f.implement = look
    f.new_issues(*(issue(n, minutes=n) for n in (1, 2, 3)))
    f.say(3, 5, "Mind the tabs.")
    f.manager.tick()
    f.later()
    assert seen == [(ClaimState.RELEASED, "needs-input", "worker:needs-input")]
    assert "**1. Which one?**" in f.told(3) and "- #3 waits for an answer" in f.told(1)
    assert sorted(f.host.closed) == [1, 2] and f.runs_of("implement") == [1]
    assert f.claim(3).bundle is None

    f.manager = another_manager(f)
    f.new_issues(f.host.issues[3])
    f.manager.tick()
    assert f.runs_of("implement") == [1]  # nobody answered yet
    f.say(3, 50, "Take a.")
    f.new_issues(f.host.issues[3])
    f.later()
    assert f.runs_of("implement") == [1, 3] and sorted(f.host.closed) == [1, 2, 3]
    assert f.claim(3).holder == Holder(OTHER, "codex")
    brief = f.prompts[-1][2]
    assert "**1. Which one?**" in brief and "- b" in brief and "Take a." in brief
    assert "Mind the tabs." in brief and MARKER_PREFIX not in brief


def test_an_answered_question_is_not_repeated_in_later_briefs(tmp_path: Path) -> None:
    f = BundleFixture(tmp_path, method="train", most=1)
    f.implement = lambda number: ASKS
    f.new_issues(issue(1))
    f.manager.tick()
    f.implement = lambda number: None
    for comment, body in ((50, "Take a."), (90, "One more thing.")):
        f.say(1, comment, body)
        f.new_issues(f.host.issues[1])
        f.later()
    assert f.runs_of("implement") == [1, 1, 1]
    assert "Which one?" in f.prompts[-2][2] and "Which one?" not in f.prompts[-1][2]


@pytest.mark.parametrize("asks", [False, True])
def test_an_issue_that_cannot_be_finished_leaves_and_the_others_are_shipped_without_it(
    tmp_path: Path, asks: bool
) -> None:
    f = BundleFixture(tmp_path)
    step = "needs-input" if asks else "failed"

    def work(number: int) -> RunReport | None:
        if number != 1:
            return None
        if not f.workspace.trees[1]:
            f.commits(1, 1, 2, 3)
            return leaves(2, *([QUESTION] if asks else []))
        assert f.claim(2).state is ClaimState.RELEASED and f.claim(2).step == step
        assert f.verified == 0 and not f.workspace.pushes
        take_out(f, 1, 2)
        return RunReport("s", Outcome("done", "ok"))

    f.implement = work
    f.three()
    f.later()
    assert f.runs_of("implement") == [1, 1] and "- + part (#2)" in f.prompts[-1][2]
    assert f.verified == 1 and sorted(f.host.closed) == [1, 3]
    body = f.host.pulls[100].body
    assert body.endswith("\n\nCloses #1\nCloses #3") and "change of 2" not in body
    assert f.host.worker_label[2] == f"worker:{step}" and f.claim(2).bundle is None
    assert "The format is unknown." in f.told(2)
    assert ("**1. Which one?**" in f.told(2)) is asks

    f.say(2, 90, "It is CSV.")
    f.new_issues(f.host.issues[2])
    f.later()
    assert sorted(f.host.closed) == [1, 2, 3] and "It is CSV." in f.prompts[-1][2]
    assert ("Which one?" in f.prompts[-1][2]) is asks


def test_an_issue_that_leaves_at_the_train_gives_up_its_closing_line(tmp_path: Path) -> None:
    f = BundleFixture(tmp_path, method="train")
    f.three()

    def work(number: int) -> RunReport:
        take_out(f, 1, 2)
        return leaves(2, QUESTION)

    f.implement = work
    f.say(2, 60, "Also on Windows.")
    f.later()
    assert f.host.pulls[100].body.endswith("Closes #1\nCloses #3")
    assert f.claim(1).step == f.claim(3).step == "train"
    f.later()
    # The comment was read before the question was asked: it is no answer to it.
    assert f.runs_of("implement") == [1, 1] and f.claim(2).step == "needs-input"


@pytest.mark.parametrize("kind", ["needs-input", "impossible"])
def test_the_others_go_on_together_when_the_first_issue_leaves(tmp_path: Path, kind: str) -> None:
    f = BundleFixture(tmp_path)

    def work(number: int) -> RunReport | None:
        if number == 1 and not f.workspace.trees[1]:
            f.commits(1, 1, 2)
            return RunReport("s", Outcome(kind, "Unclear.", questions=(QUESTION,)))  # type: ignore[arg-type]
        if number == 1:
            take_out(f, 1, 2)
        return None

    f.implement = work
    f.three()
    f.later()
    assert f.runs_of("understand") == [1] and f.runs_of("implement") == [1, 2]
    assert sorted(f.host.closed) == [2, 3] and len(f.host.pulls) == 1
    assert f.host.pulls[100].body.endswith("\n\nCloses #2\nCloses #3")
    assert f.claim(1).step == "needs-input" and f.claim(1).state is ClaimState.RELEASED
    assert f.claim(1).bundle == Bundle(1, (), agreed=True, left=(2, 3))

    f.say(1, 90, "Take a.")
    f.new_issues(f.host.issues[1])
    f.later()
    assert "- + part (#2)" in f.prompts[-1][2]
    assert sorted(f.host.closed) == [1, 2, 3]
    assert f.host.pulls[101].body.endswith("\n\nCloses #1")


def test_another_manager_may_take_the_others_after_the_first_issue_left(tmp_path: Path) -> None:
    f = BundleFixture(tmp_path)

    def work(number: int) -> RunReport | None:
        f.manager.workers[0].enabled = False  # this machine takes nothing more
        return ASKS

    f.implement = work
    f.three()
    f.later()
    assert not f.host.closed and f.runs_of("implement") == [1]
    assert {f.host.worker_label[n] for n in (2, 3)} == {"worker:queued"}

    f.implement = lambda number: None
    f.manager = another_manager(f)
    f.new_issues(*(f.host.issues[n] for n in (3, 2, 1)))
    f.manager.tick()
    f.later()
    assert sorted(f.host.closed) == [2, 3] and f.runs_of("implement") == [1, 2]
    assert {f.claim(n).holder for n in (2, 3)} == {Holder(OTHER, "codex")}


@pytest.mark.parametrize("writes", range(4))
def test_a_crash_while_the_first_issue_leaves_loses_none_of_the_others(
    tmp_path: Path, writes: int
) -> None:
    f = BundleFixture(tmp_path)
    leave, set_bundle, done = f.coordinator.leave, f.coordinator.set_bundle, [0]

    def cut(write: Callable[..., ClaimHandle]) -> Callable[..., ClaimHandle]:
        def step(*args: object, **kwargs: object) -> ClaimHandle:
            if f.runs_of("implement") == [1]:
                if done[0] == writes:
                    done[0] = -1
                    raise RuntimeError("power cut")
                done[0] += 1 if done[0] >= 0 else 0
            return write(*args, **kwargs)

        return step

    object.__setattr__(f, "coordinator", _Cut(f, cut(leave), cut(set_bundle)))
    f.implement = lambda number: ASKS if number == 1 else None
    f.three()
    for _ in range(6):
        f.later()
    assert (done[0] == -1) == (writes < 3)  # two issues let go, and the first one's own claim
    assert sorted(f.host.closed) == [2, 3] and f.claim(1).step == "needs-input"
    assert f.runs_of("implement").count(2) == 1


class _Cut:
    """The fixture's coordinator, cut off at one of the writes that hand the lead on."""

    def __init__(
        self,
        f: BundleFixture,
        leave: Callable[..., ClaimHandle],
        set_bundle: Callable[..., ClaimHandle],
    ) -> None:
        self._coordinator, self.leave, self.set_bundle = f.coordinator, leave, set_bundle

    def __getattr__(self, name: str) -> object:
        return getattr(self._coordinator, name)


def test_an_answer_that_came_before_the_question_was_posted_is_not_lost(tmp_path: Path) -> None:
    f = BundleFixture(tmp_path)
    f.unclear = {2}
    f.new_issues(*(issue(n, minutes=n) for n in (1, 2, 3)))
    f.say(3, 40, "Read by the run.")

    def meanwhile(report: RunReport) -> RunReport:
        f.say(2, 30, "It is CSV.")
        return report

    f.understand = meanwhile
    f.manager.tick()
    f.understand = lambda report: report
    f.new_issues(f.host.issues[2])
    f.later()
    assert sorted(f.host.closed) == [1, 2, 3] and "It is CSV." in f.prompts[-1][2]


def test_a_question_of_the_first_issue_holds_the_bundle_once_its_pull_request_is_open(
    tmp_path: Path,
) -> None:
    f = BundleFixture(tmp_path, method="train")
    f.three()
    f.implement = lambda number: ASKS
    f.say(1, 60, "One more thing.")
    f.later()
    for number in (1, 2, 3):
        assert f.host.worker_label[number] == "worker:needs-input"
        assert f.claim(number).state is ClaimState.RELEASED
    assert "Worked together with #1" in f.told(3)
    f.later()
    assert f.runs_of("implement") == [1, 1]

    f.implement = lambda number: None
    f.say(3, 90, "Take a.")
    f.new_issues(f.host.issues[3])
    f.manager.tick()
    f.later()
    assert f.runs_of("implement") == [1, 1, 1]
    assert "Take a." in f.prompts[-1][2] and "Which one?" in f.prompts[-1][2]
    assert {f.claim(n).step for n in (1, 2, 3)} == {"train"}


def test_two_managers_racing_never_work_one_issue_twice(tmp_path: Path) -> None:
    f = BundleFixture(tmp_path)
    f.new_issues(*(issue(n, minutes=n) for n in (1, 2, 3)))
    join = f.coordinator.join

    def beaten(number: int, *args: object, **kwargs: object) -> ClaimHandle | None:
        if number == 2:
            f.store.interleave_before_write = lambda: f.store.force_create(
                replace(f.claim(1), issue=2, holder=Holder(OTHER, "codex"), bundle=None)
            )
        return join(number, *args, **kwargs)  # type: ignore[arg-type]

    f.watch.coordinator = _Racing(f, join=beaten)  # type: ignore[assignment]
    f.manager.tick()
    assert sorted(f.host.closed) == [1, 3]
    assert f.claim(2).holder == Holder(OTHER, "codex") and f.claim(2).state.holds


class _Racing:
    """The fixture's coordinator with other methods in place of some of its own."""

    def __init__(self, f: BundleFixture, **replaced: Callable[..., object]) -> None:
        self._coordinator = f.coordinator
        self.__dict__.update(replaced)

    def __getattr__(self, name: str) -> object:
        return getattr(self._coordinator, name)


def test_another_manager_leaves_the_bundle_alone_and_takes_all_of_it_over(tmp_path: Path) -> None:
    f = BundleFixture(tmp_path)

    def crash(number: int) -> RunReport:
        raise RuntimeError("power cut")

    f.implement = crash
    f.three()
    assert f.claim(1).bundle == Bundle(1, (2, 3), agreed=True)

    f.implement = lambda number: None
    f.manager = another_manager(f)
    f.new_issues(*(f.host.issues[n] for n in (1, 2, 3)))
    f.manager.tick()
    assert f.runs_of("implement") == [1]

    f.new_issues(*(f.host.issues[n] for n in (2, 3, 1)))
    f.later(timedelta(days=9))
    assert f.runs_of("implement") == [1, 1] and sorted(f.host.closed) == [1, 2, 3]
    assert {f.claim(n).holder for n in (1, 2, 3)} == {Holder(OTHER, "codex")}


def test_a_restart_continues_the_bundle_and_the_worker_is_free_afterwards(tmp_path: Path) -> None:
    f = BundleFixture(tmp_path)
    f.implement = lambda number: RunReport("s", None, limit=UsageLimit("limit", None))
    f.three()
    assert {f.claim(n).state for n in (1, 2, 3)} == {ClaimState.PAUSED}
    assert {f.host.worker_label[n] for n in (1, 2, 3)} == {"worker:paused"}

    f.implement = lambda number: None
    f.manager = replace(another_manager(f), manager_id=ME, workers=[slot("claude")])
    f.later()
    assert sorted(f.host.closed) == [1, 2, 3]
    f.new_issues(issue(9))
    f.manager.tick()
    assert 9 in f.host.closed


def test_candidates_a_crash_left_unnamed_are_freed(tmp_path: Path) -> None:
    f = BundleFixture(tmp_path)
    f.host.issues.update({1: issue(1), 2: issue(2)})
    assert f.coordinator.claim(1, Holder(ME, "claude"), "issue/1") is not None
    assert f.coordinator.join(2, 1, Holder(ME, "claude"), "issue/2") is not None
    for _ in range(3):
        f.later()
    assert sorted(f.host.closed) == [1, 2] and f.runs_of("understand") == [2]


def test_commits_that_do_not_name_their_issue_are_sent_back(tmp_path: Path) -> None:
    f = BundleFixture(tmp_path)

    def sloppy(number: int) -> None:
        if not f.workspace.trees[number]:
            f.commits(number, 1, 2)
        else:
            f.commits(number, 3)

    f.implement = sloppy
    f.three()
    assert f.runs_of("implement") == [1, 1]
    assert "No commit names #3" in f.prompts[-1][2] and sorted(f.host.closed) == [1, 2, 3]


def test_the_merge_train_takes_the_bundle_as_one_pull_request(tmp_path: Path) -> None:
    f = BundleFixture(tmp_path, method="train")
    f.three()
    assert {f.host.worker_label[n] for n in (1, 2, 3)} == {"worker:train"}
    assert {f.claim(n).step for n in (1, 2, 3)} == {"train"}
    f.later()
    assert f.runs_of("implement") == [1]

    f.host.pulls[100] = replace(f.host.pulls[100], merged=True, state="closed", merge_sha="5afe")
    f.later()
    assert sorted(f.host.closed) == [1, 2, 3]
    for number in (1, 2, 3):
        assert f.claim(number).state is ClaimState.DONE and f.host.worker_label[number] is None
        assert "(5afe)" in f.told(number)


def test_a_comment_on_any_issue_of_a_bundle_wakes_it_at_the_train(tmp_path: Path) -> None:
    f = BundleFixture(tmp_path, method="train")
    f.three()
    f.say(2, 60, "Also on Windows.")
    f.later()
    assert f.runs_of("implement") == [1, 1] and "wrote on #2:" in f.prompts[-1][2]
    f.later()
    assert f.runs_of("implement") == [1, 1]


def test_a_skipped_issue_is_taken_out_with_its_commits_and_its_closing_line(
    tmp_path: Path,
) -> None:
    f = BundleFixture(tmp_path, method="train")
    f.three()
    f.implement = lambda number: label(f, 2, "worker:skip")
    f.say(1, 60, "One more thing.")
    f.later()
    assert f.claim(2).step == "skipped" and f.host.worker_label[2] is None
    assert f.claim(1).bundle == Bundle(1, (3,), agreed=True, left=(2,))
    assert f.host.worker_label[3] == "worker:queued"

    def take_out(number: int) -> None:
        tree = f.workspace.trees[number]
        tree[:] = [commit for commit in tree if "#2" not in commit.message]

    f.implement = take_out
    f.new_issues(f.host.issues[1])
    f.manager.tick()
    f.later()
    assert "- + part (#2)" in f.prompts[-1][2]
    assert f.host.pulls[100].body.endswith("Closes #1\nCloses #3")
    assert f.claim(1).step == f.claim(3).step == "train" and f.claim(2).step == "skipped"


@pytest.mark.parametrize("how", ["closed", "skipped"])
def test_the_others_go_on_when_their_leader_is_closed_or_skipped(tmp_path: Path, how: str) -> None:
    f = BundleFixture(tmp_path)
    cut = RunCutOff("time", "2 h")
    f.implement = lambda number: RunReport("s", None, cut_off=cut)
    f.three()
    f.implement = lambda number: None
    if how == "closed":
        f.host.issues[1] = replace(f.host.issues[1], state="closed")
    else:
        label(f, 1, "worker:skip")
    f.new_issues(f.host.issues[1])
    for _ in range(4):
        f.later()
    assert sorted(f.host.closed) == [2, 3]
    left = f.claim(1).bundle
    assert left is not None and left.issues == () and left.left == (2, 3)


def test_a_bundle_counts_as_one_active_issue(tmp_path: Path) -> None:
    f = BundleFixture(tmp_path)
    f.manager.workers.append(slot("second", account="b"))
    f.watch.max_active_issues_per_repository = 2
    f.implement = lambda number: (
        RunReport("s", None, limit=UsageLimit("limit", None)) if number == 1 else None
    )
    f.new_issues(*(issue(n, minutes=n) for n in (1, 2, 3, 4)))
    f.manager.tick()
    assert f.claim(1).state is ClaimState.PAUSED and f.host.closed == [4]


def test_two_managers_polling_the_same_issues_share_them_without_overlap(tmp_path: Path) -> None:
    f = BundleFixture(tmp_path, most=2)
    second = another_manager(f)
    items = [issue(n, minutes=n) for n in (1, 2, 3, 4)]

    def meanwhile(report: RunReport) -> RunReport:
        if f.runs_of("understand") == [1]:
            f.new_issues(*items)  # the other manager polls while the first one is at work
            second.tick()
        return report

    f.understand = meanwhile
    f.new_issues(*items)
    f.manager.tick()
    f.later()
    assert f.runs_of("implement") == [3, 1]
    assert sorted(f.host.closed) == [1, 2, 3, 4]
    assert {n: f.claim(n).holder.manager for n in (1, 2, 3, 4)} == {
        1: ME,
        2: ME,
        3: OTHER,
        4: OTHER,
    }


def test_removing_the_repository_checkpoints_the_one_worktree_of_a_bundle(tmp_path: Path) -> None:
    f = BundleFixture(tmp_path)
    f.implement = lambda number: RunReport("s", None, limit=UsageLimit("limit", None))
    f.three()
    saved: list[int] = []

    def checkpoint(repository: str, number: int, branch: str, base: str) -> str:
        saved.append(number)
        return "snapshot"

    f.workspace.checkpoint = checkpoint  # type: ignore[method-assign]
    release_repository(f.watch, ME, f.workspace, "main")
    assert saved == [1] and {f.claim(n).state for n in (1, 2, 3)} == {ClaimState.RELEASED}


def test_a_crash_while_the_merged_issues_are_closed_is_finished_by_the_next_run(
    tmp_path: Path,
) -> None:
    f = BundleFixture(tmp_path, method="train")
    f.three()
    f.host.pulls[100] = replace(f.host.pulls[100], merged=True, state="closed", merge_sha="5afe")
    close, failed = f.host.close_issue, []

    def once(number: int) -> None:
        if number == 3 and not failed:
            failed.append(number)
            raise GitHubError(502, "bad gateway")
        close(number)

    f.host.close_issue = once  # type: ignore[method-assign]
    f.later()
    assert (
        failed and f.claim(2).state is ClaimState.DONE and f.claim(3).state is not ClaimState.DONE
    )
    f.later()
    f.later()
    assert sorted(f.host.closed) == [1, 2, 3] and f.runs_of("implement") == [1]
    assert {f.claim(n).state for n in (1, 2, 3)} == {ClaimState.DONE}
    assert f.told(2).count("Merged in") == 1


def test_candidates_nobody_judged_before_a_crash_are_let_go(tmp_path: Path) -> None:
    f = BundleFixture(tmp_path)

    def crash(report: RunReport) -> RunReport:
        raise RuntimeError("power cut")

    f.understand = crash
    f.three()
    assert f.claim(2).leader == 1 and f.claim(1).bundle == Bundle(1, (2, 3))
    f.understand = lambda report: report
    for _ in range(3):
        f.later()
    assert f.host.pulls[100].body.endswith("\n\nCloses #1")
    assert sorted(f.host.closed) == [1, 2, 3]


def closes(f: BundleFixture) -> list[list[str]]:
    return [
        [line for line in pull.body.splitlines() if line.startswith("Closes")]
        for pull in f.host.pulls.values()
    ]


def test_three_issues_with_separate_files_end_in_one_test_run_and_three_pull_requests(
    tmp_path: Path,
) -> None:
    f = BundleFixture(tmp_path, method="train")
    f.apart(i1="a", i2="b", i3="c")
    f.three()
    assert f.verified == 1 and f.runs_of("implement") == [1]
    assert closes(f) == [["Closes #2"], ["Closes #3"], ["Closes #1"]]
    assert [pull.title for pull in f.host.pulls.values()] == ["+ Issue 2", "+ Issue 3", "+ Issue 1"]
    assert "+ change of 2" in f.host.pulls[100].body and "of 1" not in f.host.pulls[100].body
    branches = {f.claim(n).branch for n in (1, 2, 3)}
    assert {branch for branch, _ in f.workspace.pushes} == branches and len(branches) == 3
    for number in (1, 2, 3):
        claim = f.claim(number)
        assert f.host.links[number] == [claim.branch]
        assert (claim.state, claim.step) == (ClaimState.RELEASED, "train")
        assert claim.companions == () and claim.leader is None
        assert f.host.worker_label[number] == "worker:train"

    f.host.pulls = {
        n: replace(pull, merged=True, state="closed", merge_sha=f"5afe{n}")
        for n, pull in f.host.pulls.items()
    }
    f.later()
    assert sorted(f.host.closed) == [1, 2, 3] and f.runs_of("implement") == [1]
    assert "(5afe100)" in f.told(2) and "(5afe101)" in f.told(3) and "(5afe102)" in f.told(1)
    assert {f.claim(n).state for n in (1, 2, 3)} == {ClaimState.DONE}


def test_two_issues_with_a_file_in_common_share_a_pull_request(tmp_path: Path) -> None:
    f = BundleFixture(tmp_path, method="train")
    f.apart(i1="a", i2="bc", i3="c")
    f.three()
    assert f.verified == 1 and closes(f) == [["Closes #2", "Closes #3"], ["Closes #1"]]
    assert f.host.pulls[100].title == "+ Issue 2 (with #3)"
    assert f.claim(2).bundle == Bundle(2, (3,), agreed=True) and f.claim(3).leader == 2
    assert f.claim(1).bundle == Bundle(1, (), agreed=True, left=(2, 3))

    f.host.pulls[100] = replace(f.host.pulls[100], merged=True, state="closed", merge_sha="5afe")
    f.later()
    assert sorted(f.host.closed) == [2, 3] and f.claim(1).step == "train"


@pytest.mark.parametrize("order", ["weight", "fewest-issues"])
def test_without_a_train_separate_pull_requests_are_merged_without_another_agent_run(
    tmp_path: Path, order: FleetOrder
) -> None:
    f = BundleFixture(tmp_path)
    f.manager.order = order
    f.apart(i1="a", i2="b", i3="c")
    f.three()
    for _ in range(3):
        f.later()
    assert f.runs_of("understand") == f.runs_of("implement") == [1] and f.verified == 1
    assert sorted(f.host.closed) == [1, 2, 3] and len(f.host.merged) == 3
    assert {f.claim(n).state for n in (1, 2, 3)} == {ClaimState.DONE}


def test_a_restart_sees_shipped_pull_requests_through(tmp_path: Path) -> None:
    f = BundleFixture(tmp_path)
    f.apart(i1="a", i2="b", i3="c")
    f.manager.stopping = lambda: f.runs_of("implement") == [1]
    f.three()
    assert f.host.closed == [1] and f.claim(2).step == f.claim(3).step == "shipped"
    assert f.host.worker_label[2] == "worker:queued"

    f.manager = replace(another_manager(f), manager_id=ME, workers=[slot("claude")])
    for _ in range(3):
        f.later()
    assert sorted(f.host.closed) == [1, 2, 3] and f.runs_of("implement") == [1]


def test_a_separated_pull_request_in_trouble_is_repaired_on_its_own(tmp_path: Path) -> None:
    f = BundleFixture(tmp_path, method="train")
    f.apart(i1="a", i2="b", i3="c")
    f.three()
    head = f.host.head_of[f.claim(2).branch]
    f.host.checks_of[head] = [Check("test", "completed", "failure", "boom")]
    f.implement = lambda number: f.commits(number, 2)
    f.later()
    assert f.runs_of("implement") == [1, 2] and "boom" in f.prompts[-1][2]
    assert "Also worked in this run" not in f.prompts[-1][2]
    assert f.host.worker_label[2] == "worker:train" and len(f.host.pulls) == 3


def test_commits_that_do_not_apply_alone_stay_in_one_pull_request(tmp_path: Path) -> None:
    f = BundleFixture(tmp_path, method="train")
    f.apart(i1="a", i2="b", i3="c")
    f.workspace.inseparable = {3}
    f.three()
    assert closes(f) == [["Closes #1", "Closes #2", "Closes #3"]] and f.workspace.removed == [2]
    assert f.claim(1).companions == (2, 3)


def test_what_was_said_before_the_work_is_not_new_to_a_separated_issue(tmp_path: Path) -> None:
    f = BundleFixture(tmp_path, method="train")
    f.apart(i1="a", i2="b", i3="c")
    f.new_issues(*(issue(n, minutes=n) for n in (1, 2, 3)))
    f.say(2, 5, "Mind the tabs.")
    f.manager.tick()
    f.later()
    assert f.runs_of("implement") == [1]
    f.say(2, 70, "And the spaces.")
    f.later()
    assert f.runs_of("implement") == [1, 2] and "And the spaces." in f.prompts[-1][2]


def test_a_crash_between_two_pull_requests_neither_repeats_nor_loses_one(tmp_path: Path) -> None:
    f = BundleFixture(tmp_path, method="train")
    f.apart(i1="a", i2="b", i3="c")
    create, failed = f.host.create_pull_request, []

    def once(branch: str, base: str, title: str, body: str) -> PullRequest:
        if "#3" in body and not failed:
            failed.append(branch)
            raise GitHubError(502, "bad gateway")
        return create(branch, base, title, body)

    f.host.create_pull_request = once  # type: ignore[method-assign]
    f.three()
    assert failed and f.claim(2).step == "train" and f.claim(1).companions == (3,)

    def take_out(number: int) -> None:
        tree = f.workspace.trees[number]
        tree[:] = [commit for commit in tree if "#2" not in commit.message]

    f.implement = take_out
    f.later()
    f.later()
    assert sorted(closes(f)) == [["Closes #1"], ["Closes #2"], ["Closes #3"]]
    assert {f.claim(n).step for n in (1, 2, 3)} == {"train"}


def test_every_pull_request_has_the_scenarios_of_its_own_issues(tmp_path: Path) -> None:
    f = BundleFixture(tmp_path, method="train")
    f.apart(i1="a", i2="b", i3="c")
    commit = f.implement

    def report(number: int) -> RunReport:
        commit(number)
        said = ("#1: given a", "#2: given b", "given all")
        return RunReport("s", Outcome("done", "ok", scenarios=said))

    f.implement = report
    f.three()
    body = f.host.pulls[100].body
    assert "- #2: given b" in body and "- given all" in body and "given a\n" not in body
    assert "- #1: given a\n" in f.host.pulls[102].body and "#2" not in f.host.pulls[102].body


def statistics(f: BundleFixture, records: list[RunRecord]) -> tuple[LedgerRow, int]:
    """What the cockpit makes of the claims and of the local history, which must agree."""
    shared = fleet_records(f.watch.name, [f.claim(n) for n in sorted(f.store.issues())])
    found = []
    for runs in (merged_history([], shared), merged_history(records, shared)):
        (row,) = model_ledger(runs)
        found.append((row, kpis(runs, f.clock.now()).total))
    assert found[0] == found[1]
    return found[0]


@pytest.mark.parametrize("method", ["squash", "train"])
def test_a_run_of_three_issues_adds_three_merges_and_its_time_and_cost_once(
    tmp_path: Path, method: str
) -> None:
    f = BundleFixture(tmp_path, method=method)
    records: list[RunRecord] = []
    f.manager.on_finished = records.append

    def spend(number: int) -> None:
        f.clock.advance(timedelta(minutes=30))
        f.manager.workers[0].cost_usd = 1.5

    f.implement = spend
    f.three()
    took = timedelta(minutes=30)
    if method == "train":
        assert [r.verdict for r in records] == ["handed-over"] * 3
        f.host.pulls[100] = replace(f.host.pulls[100], merged=True, state="closed", merge_sha="5a")
        f.later(timedelta(minutes=6))
        took += timedelta(minutes=6)  # the merge is credited to the run that handed it over
    for number in (1, 2, 3):
        (run,) = f.claim(number).runs
        assert (run.verdict, run.issues, run.cost_usd) == ("merged", (1, 2, 3), 1.5)
    merges = [r for r in records if r.verdict == "merged"]
    assert sorted(r.issue for r in merges) == [1, 2, 3]
    assert {(r.issues, r.cost_usd) for r in merges} == {((1, 2, 3), 1.5)}
    row, total = statistics(f, merges)
    assert total == 3 and (row.runs, row.merged, row.merge_share) == (1, 3, 1.0)
    assert row.work_time == took and row.cost_usd == pytest.approx(1.5)


def test_the_issues_left_after_one_left_the_bundle_are_shipped_apart(tmp_path: Path) -> None:
    # F4.10 with F4.9: 2 cannot be done, its commit goes into no pull request.
    f = BundleFixture(tmp_path, method="train")
    f.apart(i1="a", i2="b", i3="c")
    commit = f.implement

    def work(number: int) -> RunReport | None:
        if not f.workspace.trees[number]:
            commit(number)
            return leaves(2)
        take_out(f, number, 2)
        return None

    f.implement = work
    f.three()
    assert closes(f) == [["Closes #3"], ["Closes #1"]] and f.verified == 1
    assert f.claim(2).step == "failed" and f.host.worker_label[2] == "worker:failed"
    assert [(run.verdict, run.issues) for run in f.claim(3).runs] == [("handed-over", (1, 3))]


def test_the_issues_that_go_on_without_the_first_are_shipped_apart(tmp_path: Path) -> None:
    f = BundleFixture(tmp_path, method="train")
    f.apart(i2="b", i3="c")
    commit = f.implement
    f.implement = lambda number: ASKS if number == 1 else commit(number)
    f.three()
    f.later()
    assert f.runs_of("implement") == [1, 2] and closes(f) == [["Closes #3"], ["Closes #2"]]
    assert f.claim(1).step == "needs-input"
    assert {f.claim(n).step for n in (2, 3)} == {"train"}


def test_issues_shipped_apart_count_as_merged_and_share_the_run(tmp_path: Path) -> None:
    # F4.11 with F4.10: 2 leads a pull request with 3, both without a run of their own.
    f = BundleFixture(tmp_path, method="train")
    records: list[RunRecord] = []
    f.manager.on_finished = records.append
    f.apart(i1="a", i2="bc", i3="c")
    commit = f.implement

    def spend(number: int) -> None:
        commit(number)
        f.clock.advance(timedelta(minutes=30))
        f.manager.workers[0].cost_usd = 1.5

    f.implement = spend
    f.three()
    assert {(r.issue, r.verdict, r.issues) for r in records} == {
        (n, "handed-over", (1, 2, 3)) for n in (1, 2, 3)
    }
    f.host.pulls = {
        n: replace(pull, merged=True, state="closed", merge_sha="5a")
        for n, pull in f.host.pulls.items()
    }
    f.later()
    merges = [r for r in records if r.verdict == "merged"]
    assert sorted(r.issue for r in merges) == [1, 2, 3]
    row, total = statistics(f, merges)
    assert total == 3 and (row.runs, row.merged) == (1, 3)
    assert row.cost_usd == pytest.approx(1.5)


def test_issues_shipped_apart_are_handed_over_whatever_becomes_of_the_first(tmp_path: Path) -> None:
    f = BundleFixture(tmp_path)
    f.apart(i1="a", i2="b", i3="c")
    f.manager.stopping = lambda: f.runs_of("implement") == [1]
    f.three()
    runs = {n: [(run.verdict, run.issues) for run in f.claim(n).runs] for n in (1, 2, 3)}
    assert runs == {
        1: [("merged", (1, 2, 3))],
        2: [("handed-over", (1, 2, 3))],
        3: [("handed-over", (1, 2, 3))],
    }


def test_a_run_that_crashes_after_a_pull_request_counts_for_the_issue_shipped_with_it(
    tmp_path: Path,
) -> None:
    f = BundleFixture(tmp_path, method="train")
    f.apart(i1="a", i2="b", i3="c")
    create = f.host.create_pull_request

    def fails(branch: str, base: str, title: str, body: str) -> PullRequest:
        if "#3" in body:
            raise GitHubError(502, "bad gateway")
        return create(branch, base, title, body)

    f.host.create_pull_request = fails  # type: ignore[method-assign]
    f.three()
    runs = {n: [(run.verdict, run.issues) for run in f.claim(n).runs] for n in (1, 2, 3)}
    assert runs == {
        1: [("crashed", (1, 3, 2))],
        2: [("handed-over", (1, 3, 2))],
        3: [("crashed", (1, 3, 2))],
    }


def test_only_the_issues_still_in_the_bundle_share_its_run(tmp_path: Path) -> None:
    f = BundleFixture(tmp_path)
    f.unfit = {2}
    f.three()
    assert f.claim(1).runs[0].issues == f.claim(3).runs[0].issues == (1, 3)
    (alone,) = f.claim(2).runs  # its own, right after
    assert alone.issues == () and f.runs_of("implement") == [1, 2]


@pytest.mark.parametrize("agreed", [False, True])
def test_a_crashed_run_counts_for_the_issues_that_were_agreed_on(
    tmp_path: Path, agreed: bool
) -> None:
    f = BundleFixture(tmp_path)

    def crash(anything: object) -> RunReport:
        raise RuntimeError("power cut")

    if agreed:
        f.implement = crash
    else:
        f.understand = crash
    f.three()
    recorded = {n: [run.verdict for run in f.claim(n).runs] for n in (1, 2, 3)}
    assert recorded == {1: ["crashed"], 2: ["crashed"] * agreed, 3: ["crashed"] * agreed}
    assert f.claim(1).runs[0].issues == ((1, 2, 3) if agreed else ())


def test_a_claim_that_cannot_be_written_keeps_the_run_from_no_other_issue(tmp_path: Path) -> None:
    f = BundleFixture(tmp_path)
    records: list[RunRecord] = []
    f.manager.on_finished = records.append

    def fails(issue: int, entry: RunEntry, attempts: int = 5) -> None:
        if issue == 2:
            raise GitHubError(502, "bad gateway")
        f.coordinator.record_run(issue, entry, attempts)

    f.watch.coordinator = _Racing(f, record_run=fails)  # type: ignore[assignment]
    f.three()
    assert [len(f.claim(n).runs) for n in (1, 2, 3)] == [1, 0, 1]
    assert [r.issue for r in records] == [1, 2, 3]


def test_given_fewest_issues_first_when_bundled_then_the_others_no_longer_wait(
    tmp_path: Path,
) -> None:
    # F3.10, F3.11: they were offered in the same pass as the issue that took them along.
    f = BundleFixture(tmp_path, most=2)
    f.manager.order = "fewest-issues"
    jobs: list[Callable[[], None]] = []
    f.manager.spawn = jobs.append
    f.three()
    assert len(jobs) == 1
    assert f.claim(1).companions == (2,)
    assert [(place.number, place.position) for place in f.manager.places] == [(3, 1)]
    assert f.host.worker_label.get(2) != "worker:queued"
    assert f.host.worker_label[3] == "worker:queued"


def test_given_a_backlog_filter_when_bundled_then_an_issue_left_out_is_not_taken_along(
    tmp_path: Path,
) -> None:
    # F2.9: it was edited, so the poll reports it, but its label keeps it out of the backlog.
    f = BundleFixture(tmp_path)
    f.watch.backlog = BacklogFilter.of([], ["roadmap"])
    backlog(f, old(1), old(2, "roadmap"))
    changed(f, old(2, "roadmap"))
    f.manager.tick()
    assert f.runs_of("implement") == [1]
    assert f.store.current(2) is None and f.host.closed == [1]


def test_given_a_new_issue_leads_when_bundled_then_the_backlog_is_taken_along(
    tmp_path: Path,
) -> None:
    f = BundleFixture(tmp_path)
    jobs: list[Callable[[], None]] = []
    f.manager.spawn = jobs.append
    backlog(f, old(1, "priority:low"))
    f.new_issues(issue(9))
    f.manager.tick()
    assert len(jobs) == 1
    assert f.claim(9).companions == (1,)


def test_given_a_backlog_limit_when_bundled_then_every_issue_of_the_bundle_counts(
    tmp_path: Path,
) -> None:
    f = BundleFixture(tmp_path)
    jobs: list[Callable[[], None]] = []
    f.manager.spawn = jobs.append
    f.watch.backlog = BacklogFilter(limit=2)
    backlog(f, *(old(n) for n in range(1, 5)))
    for _ in range(4):
        f.manager.tick()
    assert f.claim(1).companions == (2,)
    assert not {3, 4} & set(f.host.worker_label)
    jobs.pop()()
    f.manager.tick()
    assert f.claim(3).state.holds


def test_given_a_backlog_limit_when_issues_are_shipped_apart_then_each_counts_until_merged(
    tmp_path: Path,
) -> None:
    # F2.9 with F4.10: 2 has its own pull request and waits for a worker to see it through.
    f = BundleFixture(tmp_path)
    jobs: list[Callable[[], None]] = []
    f.manager.spawn = jobs.append
    f.watch.backlog = BacklogFilter(limit=2)
    f.apart(i1="a", i2="b")
    backlog(f, *(old(n) for n in range(1, 5)))
    f.manager.tick()
    jobs.pop()()
    assert f.host.closed == [1] and f.claim(2).step == "shipped"
    f.manager.tick()
    assert 4 not in f.manager._pending[f.watch.name] and 4 not in f.host.worker_label
    while jobs:
        jobs.pop()()
        f.later()
    assert sorted(f.host.closed) == [1, 2, 3, 4]


def test_given_a_backlog_limit_when_the_first_issue_leaves_then_the_others_still_count(
    tmp_path: Path,
) -> None:
    f = BundleFixture(tmp_path)
    f.watch.backlog = BacklogFilter(limit=3)
    backlog(f, *(old(n) for n in range(1, 7)))

    def ask(number: int) -> RunReport:
        f.manager.workers[0].enabled = False  # the others wait for a worker
        return ASKS

    f.implement = ask
    for _ in range(4):
        f.later()
    assert f.claim(2).companions == (3,) and f.claim(2).state is ClaimState.RELEASED
    assert 4 in f.host.worker_label  # the place of the first one, which waits for an answer
    assert not {5, 6} & set(f.host.worker_label)


def test_given_low_space_when_an_issue_would_fail_then_the_bundle_is_paused_together(
    tmp_path: Path,
) -> None:
    f = BundleFixture(tmp_path)
    f.shortage = "1.0 GB free, 5 GB needed"
    f.implement = lambda number: leaves(2)
    f.three()
    assert {f.claim(n).state for n in (1, 2, 3)} == {ClaimState.PAUSED}
    assert f.host.worker_label[2] == "worker:paused" and "I gave up" not in f.told(2)

    f.shortage, f.implement = "", lambda number: None
    f.later(timedelta(hours=2))
    f.later()
    assert sorted(f.host.closed) == [1, 2, 3]
