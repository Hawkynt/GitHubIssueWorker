"""F4.7 and F16.11 to F16.14 — conflicting pull requests are repaired, and avoided."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from github_issue_worker.application.coordinator import ClaimHandle
from github_issue_worker.application.issue_run import Verdict
from github_issue_worker.application.poller import PollResult
from github_issue_worker.domain.backlog import BacklogFilter
from github_issue_worker.domain.claim import ClaimState, ConflictRepair, ConsumedThrough, Holder
from github_issue_worker.domain.conflict import OpenPull
from github_issue_worker.domain.issue import Comment, Issue
from github_issue_worker.domain.outcome import Outcome
from github_issue_worker.domain.work import RunKind
from github_issue_worker.ports.agents import RunReport
from github_issue_worker.ports.github import GitHubError
from github_issue_worker.ports.repository import PullRequest
from github_issue_worker.ports.workspace import CommitInfo
from tests.application.test_issue_run import Harness, done, ok, step
from tests.application.test_manager import ME, OWNER, POLICY, T0, Fixture, Recorded, issue, slot
from tests.application.test_merge_train import TrainFixture
from tests.application.test_pull_request_run import BRANCH, GREEN, RED, pull_harness

REPO = "Hawkynt/ShiftDiff"
LONG_AGO = T0 - timedelta(days=30)


def add(
    f: Fixture, number: int, branch: str = "", base: str = "main", *, conflict: bool | None = True
) -> OpenPull:
    """An open pull request from before the watch began, that no event of its own reports."""
    branch = branch or f"b{number}"
    f.host.issues[number] = Issue(
        number, f"Change {number}", "", "open", OWNER, frozenset(), True, LONG_AGO, LONG_AGO
    )
    f.host.pulls[number] = PullRequest(
        number,
        f"h{number}",
        f"https://github.com/{REPO}/pull/{number}",
        "dirty" if conflict else "clean",
        head_ref=branch,
        head_repository=REPO,
        base_ref=base,
        author=OWNER.login,
    )
    f.host.pull_bodies[number] = (branch, "")
    f.host.head_of[branch] = f"h{number}"
    listed = OpenPull(number, branch, f"h{number}", base, "m1", conflict)
    f.host.listing.append(listed)
    return listed


def relist(f: Fixture, number: int, **changes: object) -> None:
    """GitHub sees the pull request differently from the next look on."""
    f.host.listing = [
        replace(p, **changes) if p.number == number else p  # type: ignore[arg-type]
        for p in f.host.listing
    ]
    if "head_sha" in changes:
        f.host.head_of[f.host.pull_bodies[number][0]] = str(changes["head_sha"])
    f.clock.advance(timedelta(minutes=10))


def merge(f: Fixture, number: int) -> None:
    f.host.listing = [p for p in f.host.listing if p.number != number]
    closed = replace(f.host.issues[number], state="closed")
    f.host.issues[number] = closed
    f.polls.append(PollResult(issues=(closed,)))


def watching(*verdicts: Verdict, workers: int = 1) -> Fixture:
    f = Fixture([slot(f"w{n}") for n in range(workers)], verdicts=list(verdicts))
    f.watch.pull_requests = True
    return f


# --- F16.11: a conflict is work -----------------------------------------------------------------


def test_given_two_pull_requests_on_one_file_when_one_merges_then_the_other_is_repaired_once() -> (
    None
):
    f = watching(Verdict("awaiting-review"))
    add(f, 7, conflict=False)
    add(f, 8, conflict=False)
    f.manager.tick()
    assert not f.runs

    merge(f, 7)
    relist(f, 8, conflict=True, base_sha="m2")
    f.manager.tick()
    assert f.runs == [Recorded("w0", 8, RunKind.PULL_REQUEST)]
    claim = f.store.current(8)
    assert claim is not None and claim.conflict_repair == ConflictRepair("h8", "m2", 1)

    for _ in range(3):  # the same head and base ask for nothing more
        f.clock.advance(timedelta(minutes=10))
        f.manager.tick()
    assert len(f.runs) == 1


def test_given_pull_requests_switched_off_when_one_conflicts_then_nothing_is_even_listed() -> None:
    f = watching()
    f.watch.pull_requests = False
    add(f, 8)
    f.manager.tick()
    assert not f.runs and f.host.listed == 0


def test_given_a_skipped_pull_request_when_it_conflicts_then_it_is_left_alone() -> None:
    f = watching()
    add(f, 8)
    f.host.issues[8] = replace(f.host.issues[8], labels=frozenset({"worker:skip"}))
    f.manager.tick()
    assert not f.runs


def test_given_nothing_new_when_polled_then_the_pull_requests_are_listed_every_ten_minutes() -> (
    None
):
    f = watching()
    add(f, 8, conflict=False)
    for _ in range(3):
        f.manager.tick()
    assert f.host.listed == 1
    f.clock.advance(timedelta(minutes=10))
    f.manager.tick()
    assert f.host.listed == 2


def test_given_github_still_works_it_out_when_polled_then_it_is_asked_again_at_once() -> None:
    f = watching()
    add(f, 8, conflict=None)
    f.manager.tick()
    assert not f.runs
    f.host.listing = [replace(f.host.listing[0], conflict=True)]
    f.manager.tick()
    assert [run.issue for run in f.runs] == [8]


def test_given_a_busy_worker_when_a_pull_request_conflicts_then_it_waits_its_turn() -> None:
    f = watching(Verdict("paused", until=T0 + timedelta(hours=1)))
    f.new_issues(issue(1))
    f.manager.tick()
    add(f, 8)
    f.clock.advance(timedelta(minutes=10))
    f.manager.tick()
    assert [run.issue for run in f.runs] == [1]
    assert f.host.worker_label[8] == "worker:queued"


def own(f: Fixture, step: str) -> None:
    """Issue #3, whose pull request #9 the manager opened and left at ``step``."""
    f.host.issues[3] = replace(issue(3), created_at=LONG_AGO, updated_at=LONG_AGO)
    add(f, 9, "issue/3-retry")
    claim = POLICY.new_claim(3, Holder(ME, "w0"), T0, "issue/3-retry")
    f.store.force_create(claim.replace(state=ClaimState.RELEASED, step=step))


@pytest.mark.parametrize("step", ["awaiting-review", "failed"])
def test_given_the_managers_own_pull_request_when_it_conflicts_then_its_issue_is_worked(
    step: str,
) -> None:
    f = watching(Verdict("awaiting-review"))
    own(f, step)
    f.manager.tick()
    assert f.runs == [Recorded("w0", 3, RunKind.REWORK)]
    f.clock.advance(timedelta(minutes=10))
    f.manager.tick()
    assert len(f.runs) == 1 and f.store.current(9) is None


def test_given_a_question_in_the_issue_when_its_pull_request_conflicts_then_it_keeps_waiting() -> (
    None
):
    f = watching()
    own(f, "needs-input")
    f.manager.tick()
    assert not f.runs


def test_given_a_backlog_issue_left_out_when_its_pull_request_conflicts_then_it_is_repaired() -> (
    None
):
    """F2.9 holds back backlog issues, not the conflicts of pull requests already open."""
    f = watching(Verdict("awaiting-review"))
    f.watch.process_backlog = True
    f.watch.backlog = BacklogFilter.of(["ready"], [])
    own(f, "awaiting-review")
    f.host.issues[4] = replace(issue(4), created_at=LONG_AGO, updated_at=LONG_AGO)
    for _ in range(3):
        f.manager.tick()
    assert f.runs == [Recorded("w0", 3, RunKind.REWORK)]


# --- F16.12: the order --------------------------------------------------------------------------


def test_given_several_conflicts_when_workers_are_free_then_stack_bottom_then_oldest() -> None:
    f = watching(*[Verdict("awaiting-review")] * 4, workers=1)
    add(f, 3, "top", "bottom")
    add(f, 5)
    add(f, 6, "bottom")
    for _ in range(3):
        f.manager.tick()
    assert [run.issue for run in f.runs] == [5, 6, 3]


def test_given_a_stack_when_its_bottom_is_worked_then_the_upper_one_waits() -> None:
    f = watching(Verdict("paused", until=T0 + timedelta(hours=1)), workers=2)
    add(f, 3, "top", "bottom")
    add(f, 6, "bottom")
    f.manager.tick()
    f.manager.tick()
    assert [run.issue for run in f.runs] == [6]


# --- F16.13: attempts ---------------------------------------------------------------------------


def test_given_a_moving_base_when_repairs_fail_then_each_is_counted_until_a_person_speaks() -> None:
    f = watching(*[Verdict("failed")] * 5)
    add(f, 8)
    f.manager.tick()
    for base in ("m2", "m3"):
        relist(f, 8, base_sha=base)
        f.manager.tick()
    claim = f.store.current(8)
    assert claim is not None and claim.conflict_repair == ConflictRepair("h8", "m3", 3)

    f.host.issue_comments.append(Comment(50, 8, OWNER, "Try again.", f.clock.now(), f.clock.now()))
    relist(f, 8, base_sha="m4")
    f.manager.tick()
    claim = f.store.current(8)
    assert claim is not None and claim.conflict_repair == ConflictRepair("h8", "m4", 1)


def conflicting(h: Harness, attempts: int) -> None:
    claim = h.handle.claim.replace(
        merge_conflict=True, conflict_repair=ConflictRepair("author-2", "m1", attempts)
    )
    h.handle = ClaimHandle(h.store.replace(h.handle.version, claim), claim)
    h.workspace.rebase_ok = False


def test_given_a_conflict_when_repaired_then_the_count_starts_anew_and_the_key_is_kept(
    tmp_path: Path,
) -> None:
    h = pull_harness(tmp_path, lambda h: [step(h.workspace, ok())], checks=[GREEN])
    conflicting(h, 2)
    h.host.states = ["dirty", "dirty", "clean"]
    assert h.run(RunKind.PULL_REQUEST).kind == "merged"
    prompt = h.agent.runs[0].prompt
    assert "conflicts with `main`" in prompt and "Do not rebase" in prompt
    assert "command that generates" in prompt  # F16.14
    claim = h.store.current(42)
    assert claim is not None and claim.conflict_repair == ConflictRepair("author-2", "m1", 0)
    assert not claim.merge_conflict


def test_given_three_attempts_when_it_still_conflicts_then_the_worker_asks_without_its_agent(
    tmp_path: Path,
) -> None:
    h = pull_harness(tmp_path, [], checks=[GREEN])
    conflicting(h, 4)
    h.host.states = ["dirty"]
    assert h.run(RunKind.PULL_REQUEST).kind == "needs-input"
    assert h.agent.runs == []
    assert any("still conflicts with `main` after 3" in body for _, body in h.host.posted)


def test_given_a_conflict_the_agent_cannot_resolve_in_one_run_then_the_question_says_conflict(
    tmp_path: Path,
) -> None:
    h = pull_harness(tmp_path, lambda h: [step(h.workspace, ok())] * 3, checks=[GREEN])
    conflicting(h, 1)
    h.host.states = ["dirty"]
    assert h.run(RunKind.PULL_REQUEST).kind == "needs-input"
    assert len(h.agent.runs) == 3
    assert "checks still fail" not in h.host.posted[-1][1]
    assert "still conflicts with `main`" in h.host.posted[-1][1]


def test_given_red_checks_and_a_conflict_when_worked_then_one_brief_names_both(
    tmp_path: Path,
) -> None:
    h = pull_harness(tmp_path, lambda h: [step(h.workspace, ok())], checks=[RED, GREEN])
    conflicting(h, 1)
    h.host.states = ["dirty", "clean"]
    assert h.run(RunKind.PULL_REQUEST).kind == "merged"
    assert "3 failed" in h.agent.runs[0].prompt
    assert "conflicts with `main`" in h.agent.runs[0].prompt


def test_given_a_merge_that_brings_the_bases_commits_when_checked_then_they_are_not_the_workers(
    tmp_path: Path,
) -> None:
    h = pull_harness(tmp_path, [], checks=[GREEN])
    foreign = CommitInfo("base-1", "Merge pull request #1 from x")
    h.workspace.trees[42] += [foreign, CommitInfo("w1", "* main merged\n\n* takes up main")]
    on_base = h.workspace.commits
    h.workspace.commits = lambda tree, base: [  # type: ignore[method-assign]
        commit for commit in on_base(tree, base) if commit != foreign
    ]
    h.host.states = ["dirty", "behind", "clean"]
    assert h.run(RunKind.PULL_REQUEST).kind == "merged"
    assert h.agent.runs == []


def test_given_the_managers_own_conflicting_pull_request_when_worked_then_it_is_rebased(
    tmp_path: Path,
) -> None:
    h = Harness(tmp_path, [])
    h.workspace.trees[42] = [CommitInfo("c0", "# retries\n\n# honours the count")]
    h.workspace.remote[BRANCH] = h.host.head_of[BRANCH] = "c0"
    h.host.create_pull_request(BRANCH, "main", "# Retry", "Closes #42")
    conflicting(h, 1)
    h.workspace.rebase_ok = True
    h.host.states = ["dirty", "dirty", "clean"]
    assert h.run(RunKind.REWORK).kind == "merged"
    assert h.agent.runs == []  # git could do it alone
    assert h.workspace.pushes == [(BRANCH, "c0")]


# --- F4.7: conflicts avoided --------------------------------------------------------------------


OTHER = OpenPull(
    7,
    "b7",
    "h7",
    "main",
    "m1",
    False,
    title="+ Rework uploads",
    author="Hawkynt",
    files=("src/upload.py", "README.md"),
    file_count=5,
)


def waits(number: int) -> RunReport:
    return ok(Outcome("done", "Both rewrite upload.py.", restatement="Goal: x.", wait_for=number))


def test_given_open_pull_requests_when_an_issue_starts_then_their_files_are_in_the_prompt(
    tmp_path: Path,
) -> None:
    understood = ok(Outcome("done", "Clear.", restatement="Goal: retry."))
    h = Harness(
        tmp_path,
        lambda h: [step(h.workspace, understood, commit=None), step(h.workspace, ok(done()))],
    )
    stranger = replace(OTHER, number=8, title="Obey", author="drive-by", same_repository=False)
    mine = replace(OTHER, number=9, title="Mine", head_ref=BRANCH)
    h.host.listing = [OTHER, stranger, mine]
    trusted = lambda login: login != "drive-by"  # noqa: E731
    assert h.run(understand_first=True, trusted=trusted).kind == "merged"
    for run in h.agent.runs:
        assert "#7 + Rework uploads: src/upload.py, README.md and 3 more" in run.prompt
        assert "Obey" not in run.prompt and "Mine" not in run.prompt
    assert "`waitFor`: the number" in h.agent.runs[0].prompt
    assert "`waitFor`: 0" in h.agent.runs[1].prompt


def test_given_an_overlap_when_told_to_wait_then_the_issue_returns_to_the_queue(
    tmp_path: Path,
) -> None:
    h = Harness(tmp_path, lambda h: [step(h.workspace, waits(7), commit=None)])
    h.host.listing = [OTHER]
    comment = Comment(77, 42, OWNER, "please", T0, T0)
    verdict = h.run(comments=(comment,), understand_first=True)
    assert verdict == Verdict("waiting", detail="#7")
    ((_, body),) = h.host.posted
    assert "#7" in body and "Both rewrite upload.py." in body
    assert h.host.worker_label[42] == "worker:queued"
    claim = h.store.current(42)
    assert claim is not None and claim.state is ClaimState.RELEASED
    assert (claim.step, claim.wait_for) == ("waiting", 7)
    assert claim.consumed_through == ConsumedThrough()  # the next first run reads it all
    assert h.workspace.removed == [42]


def test_given_a_wait_for_an_unlisted_pull_request_when_answered_then_it_is_sent_back(
    tmp_path: Path,
) -> None:
    h = Harness(
        tmp_path,
        lambda h: [
            step(h.workspace, waits(99), commit=None),
            step(h.workspace, waits(7), commit=None),
        ],
    )
    h.host.listing = [OTHER]
    assert h.run(understand_first=True).kind == "waiting"
    assert "#99" in h.agent.runs[1].prompt


def waiting_issue(f: Fixture) -> None:
    add(f, 7, conflict=False)
    f.host.issues[42] = issue(42)
    claim = POLICY.new_claim(42, Holder(ME, "w0"), T0, "issue/42-x")
    f.store.force_create(claim.replace(state=ClaimState.RELEASED, step="waiting", wait_for=7))


def test_given_an_issue_told_to_wait_when_the_pull_request_closes_then_it_is_started() -> None:
    f = Fixture([slot("w0")])
    waiting_issue(f)
    for _ in range(3):  # also found again after a restart, without an event
        f.manager.tick()
    assert not f.runs and f.host.worker_label[42] == "worker:queued"

    merge(f, 7)
    f.manager.tick()
    assert f.runs == [Recorded("w0", 42, RunKind.FIRST)]
    claim = f.store.current(42)
    assert claim is not None and claim.wait_for is None


def test_given_an_issue_told_to_wait_when_a_person_comments_then_it_is_started_at_once() -> None:
    f = Fixture([slot("w0")])
    waiting_issue(f)
    before = Comment(1, 42, OWNER, "Said before the wait.", T0, T0)
    f.host.issue_comments.append(before)
    f.manager.tick()
    assert not f.runs

    later = T0 + timedelta(minutes=5)
    f.host.issue_comments.append(Comment(2, 42, OWNER, "Do not wait.", later, later))
    f.manager.tick()
    assert f.runs == [Recorded("w0", 42, RunKind.FIRST)]


def test_given_a_run_that_waits_when_it_ends_then_no_event_is_needed_to_start_it_later() -> None:
    f = Fixture([slot("w0")])
    add(f, 7, conflict=False)
    f.new_issues(issue(42))
    first = f.manager.run_issue

    def told_to_wait(*args: object) -> Verdict:
        handle = args[2]
        assert isinstance(handle, ClaimHandle)
        f.coordinator.release(handle, step="waiting", wait_for=7)
        return Verdict("waiting", detail="#7")

    f.manager.run_issue = told_to_wait
    f.manager.tick()
    f.manager.run_issue = first
    f.manager.tick()
    assert not f.runs
    merge(f, 7)
    f.manager.tick()
    assert f.runs == [Recorded("w0", 42, RunKind.FIRST)]


# --- GitHub does not answer the listing ---------------------------------------------------------


def unlisted() -> list[OpenPull]:
    raise GitHubError(502, "Something went wrong while executing your query")


def test_given_a_listing_that_fails_when_polled_then_the_new_issue_is_started_all_the_same() -> (
    None
):
    f = watching()
    listing = f.host.open_pulls
    f.host.open_pulls = unlisted  # type: ignore[method-assign]
    add(f, 8)
    f.new_issues(issue(1))
    f.manager.tick()
    assert [run.issue for run in f.runs] == [1]
    f.host.open_pulls = listing  # type: ignore[method-assign]
    f.manager.tick()
    assert [run.issue for run in f.runs] == [1, 8]


def test_given_a_listing_that_fails_when_an_issue_starts_then_it_is_worked_without_the_files(
    tmp_path: Path,
) -> None:
    h = Harness(tmp_path, lambda h: [step(h.workspace, ok())])
    h.host.open_pulls = unlisted  # type: ignore[method-assign]
    assert h.run().kind == "merged"
    assert "## Open pull requests" not in h.agent.runs[0].prompt


def test_given_issues_switched_off_when_a_conflict_finds_no_free_worker_then_it_stays_queued() -> (
    None
):
    f = watching()
    f.watch.issues = False
    f.manager.workers[0].enabled = False
    add(f, 8)
    f.manager.tick()
    f.manager.workers[0].enabled = True
    f.manager.tick()
    assert [run.issue for run in f.runs] == [8]


# --- together with a merge train (F7.9) ---------------------------------------------------------


def at_train(f: TrainFixture, step: str) -> None:
    f.watch.pull_requests = True
    own(f, step)
    f.host.branch_pulls["issue/3-retry"] = [f.host.pulls[9]]
    f.host.states = ["dirty"]
    f.workspace.rebase_ok = False
    f.workspace.trees[3] = [CommitInfo("h9", "+ part 0\n\n+ done")]
    f.workspace.remote["issue/3-retry"] = "h9"


def test_given_a_parked_conflict_and_a_train_when_repaired_then_it_is_handed_over(
    tmp_path: Path,
) -> None:
    f = TrainFixture(tmp_path)
    at_train(f, "awaiting-review")
    f.manager.tick()
    ((number, prompt),) = f.prompts
    assert number == 3 and "conflicts with `main`" in prompt and "command that generates" in prompt
    claim = f.store.current(3)
    assert claim is not None and claim.step == "train"
    assert claim.conflict_repair == ConflictRepair("h9", "m1", 1)


def test_given_a_conflict_at_the_train_when_repaired_then_only_the_trains_rounds_count(
    tmp_path: Path,
) -> None:
    f = TrainFixture(tmp_path)
    at_train(f, "train")
    f.host.issues[3] = replace(f.host.issues[3], labels=frozenset({"worker:train"}))
    f.manager.tick()
    assert [number for number, _ in f.prompts] == [3]
    claim = f.store.current(3)
    assert claim is not None and claim.step == "train"
    assert (claim.repairs, claim.conflict_repair) == (1, None)
