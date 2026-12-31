"""One worker's run on one claimed issue, from the first agent step to a verdict (F2.7, F6-F9).

The agent works; this module checks and ships. Nothing reaches GitHub before the claim has been
fenced, the work verified and every commit passed the commit gate.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Iterable, MutableMapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any, Literal

from github_issue_worker.application.coordinator import ClaimHandle, ClaimLost, Coordinator
from github_issue_worker.application.merge_train import Diagnosis, diagnose, finish_companion
from github_issue_worker.application.prompt import Companion, build_prompt
from github_issue_worker.domain.area import Area, areas_of
from github_issue_worker.domain.bundle import (
    Bundle,
    commit_problem,
    foreign_commits,
    own_labels,
    separate,
    without_closing,
)
from github_issue_worker.domain.claim import RunEntry
from github_issue_worker.domain.commit_message import CommitGate, change_lines
from github_issue_worker.domain.conflict import MAX_CONFLICT_ATTEMPTS, OpenPull
from github_issue_worker.domain.issue import Comment, Issue
from github_issue_worker.domain.merge_train import HANDED_OVER, TRAIN_LABEL, TRAIN_STEP
from github_issue_worker.domain.model_name import display_model
from github_issue_worker.domain.outcome import BundleAnswer, Outcome, Question
from github_issue_worker.domain.pull_request import (
    FAILED_CONCLUSIONS,
    changes_requested_by,
    fresh_reviews,
)
from github_issue_worker.domain.run_limit import park_comment
from github_issue_worker.domain.split import (
    SPLIT_LABEL,
    SPLIT_STEP,
    inherited_labels,
    missing_sub_issues,
    parent_of,
    sub_issue_body,
)
from github_issue_worker.domain.work import SHIPPED_STEP, SKIP_LABEL, WAIT_STEP, RunKind
from github_issue_worker.ports.agents import AgentRun, RunReport
from github_issue_worker.ports.clock import Clock
from github_issue_worker.ports.github import GitHubError, RateLimited
from github_issue_worker.ports.repository import (
    Blocker,
    Check,
    PullRequest,
    RepositoryHost,
    RepositorySuspended,
    ReviewState,
    ReviewThread,
    WaitingRun,
)
from github_issue_worker.ports.workspace import WorkspacePort
from github_issue_worker.product import MARKER_PREFIX

log = logging.getLogger(__name__)

VerdictKind = Literal[
    "merged",
    "needs-input",
    "awaiting-review",
    "paused",
    "blocked",
    "auth-blocked",
    "failed",
    "lost",
    "stopped",
    "skipped",
    "split",
    "suspended",
    "handed-over",
    "waiting",
]


def blocked_retry(runs: tuple[RunEntry, ...], first: timedelta, longest: timedelta) -> timedelta:
    """How long a blocked run waits: ``first``, doubled for every blocked run right before it,
    at most ``longest``."""
    before = 0
    for entry in reversed(runs):
        if entry.verdict != "blocked":
            break
        before += 1
    return min(first * (1 << min(before, 30)), longest)


def checkpoint_and_release(
    host: RepositoryHost,
    workspace: WorkspacePort,
    coordinator: Coordinator,
    handle: ClaimHandle,
    repository: str,
    base: str,
) -> None:
    """The shipping path for removal: checkpoint before freeing a stopped run (F1.4)."""
    handle = coordinator.fence(handle)
    claim = handle.claim
    if claim.leader is None:  # the others of a bundle are worked in the leader's worktree
        workspace.checkpoint(repository, claim.issue, claim.branch, base)
    handle = coordinator.fence(handle)
    host.set_worker_label(claim.issue, "worker:queued")
    coordinator.release(handle, step="released")


class RepositoryRemoved(Exception):
    """The run stops; its manager checkpoints and releases after the run has exited."""


class RunStopped(Exception):
    """The maintainer stopped the agent (UI: stop & release). Not a failure to retry."""


LOG_TAIL_LINES = 120
"""How much of a failed job's log reaches the run: its end, where the failure usually is."""
_MERGEABLE = frozenset({"clean", "unstable", "has_hooks"})
UNDERSTANDING_MARKER = f"{MARKER_PREFIX}understanding -->"
_UNDERSTANDING_HEADER = "**How I understand this issue**"
_UNDERSTANDING_FOOTER = (
    "This is what the work will be measured against. If it is not what you meant, say so in a "
    "comment and the work adapts."
)


def _understanding_comment(text: str) -> str:
    return f"{_UNDERSTANDING_HEADER}\n\n{text}\n\n{_UNDERSTANDING_FOOTER}\n\n{UNDERSTANDING_MARKER}"


LINK_MARKER = f"{MARKER_PREFIX}link -->"


def understanding_in(comments: list[Comment]) -> str | None:
    """The latest restatement a manager posted to the issue, without its frame."""
    for comment in reversed(comments):
        if UNDERSTANDING_MARKER in comment.body:
            text = comment.body.replace(UNDERSTANDING_MARKER, "")
            text = text.replace(_UNDERSTANDING_HEADER, "").replace(_UNDERSTANDING_FOOTER, "")
            return text.strip() or None
    return None


QUESTION_MARKER = f"{MARKER_PREFIX}question -->"
_QUESTION_FOOTER = "Answer in a comment and the work continues."


def _question_comment(summary: str, questions: Iterable[Question]) -> str:
    lines = [summary, ""]
    for number, question in enumerate(questions, start=1):
        lines.append(f"**{number}. {question.text}**")
        lines += [f"- {option}" for option in question.options]
        if question.recommendation:
            lines.append(f"\nRecommendation: {question.recommendation}")
        lines.append("")
    return "\n".join([*lines, _QUESTION_FOOTER, "", QUESTION_MARKER])


def open_questions(comments: Iterable[Comment], consumed: int | None) -> list[Comment]:
    """The questions a manager posted that no run has had an answer to yet, without their frame:
    every run that ends reads the comments up to ``consumed``."""
    return [
        replace(
            comment,
            body=comment.body.partition(QUESTION_MARKER)[0].replace(_QUESTION_FOOTER, "").strip(),
        )
        for comment in comments
        if QUESTION_MARKER in comment.body and (consumed is None or comment.id > consumed)
    ]


_LABEL_AT = {
    WAIT_STEP: "worker:queued",
    "needs-input": "worker:needs-input",
    "failed": "worker:failed",
}
"""The label of an issue that left its bundle, by the step it is released at."""

_REBASE = frozenset({"dirty", "behind"})
_FAILED = frozenset({"failure", "timed_out", "cancelled", "action_required", "startup_failure"})
_NOT_STARTED = ("job was not started", "spending limit", "billing")
"""Signs that CI never ran the job, which no change to the code can repair (seen live)."""


def _described(run: WaitingRun) -> str:
    """ "CI's pull request run": which of the workflow's runs waits, by what started it."""
    kind = {"pull_request": "pull request", "workflow_dispatch": "dispatched", "push": "push"}
    return f"{run.name}'s {kind.get(run.event, run.event or 'held')} run"


def _never_started(check: Check) -> bool:
    text = " ".join(check.annotations).lower()
    return any(sign in text for sign in _NOT_STARTED)


@dataclass(frozen=True, slots=True)
class Verdict:
    kind: VerdictKind
    until: datetime | None = None
    detail: str = ""
    companions: tuple[int, ...] = ()
    """The other issues of the bundle the run worked, as far as they were still in it (F4.11)."""
    shipped: tuple[int, ...] = ()
    """The issues it opened a pull request of their own for, which then left it (F4.10)."""


@dataclass(frozen=True, slots=True)
class RunSettings:
    worker: str = "codex"
    model: str | None = None
    merge_method: str = "squash"
    """``train`` hands the pull request to the repository's merge train instead (F7.9)."""
    base_branch: str | None = None
    ci_repair_attempts: int = 3
    corrections: int = 2
    """Rounds of feedback for failed verification, the commit gate or missing commits."""
    checks_timeout: timedelta = timedelta(hours=2)
    check_interval: timedelta = timedelta(seconds=30)
    limit_probe: timedelta = timedelta(minutes=5)
    environment_retry: timedelta = timedelta(hours=1)
    """How long a run the machine blocked waits before it tries again; doubled for each blocked
    run before it in a row (F8.5)."""
    environment_retry_max: timedelta = timedelta(days=1)
    """The longest a blocked run waits."""
    understand_first: bool = True
    """First and reopen runs start with a run that restates the issue and posts it (F4.5)."""
    split_issues: bool = True
    """The understanding run may split a large issue with independent parts (F4.6)."""
    create_missing_labels: bool = False
    """Triage may create a label the repository does not have (F4.2); off, they are dropped."""
    gate: CommitGate = field(default_factory=CommitGate)
    areas: tuple[Area, ...] = ()
    """The repository's areas; the brief carries those the issue belongs to (F3.12)."""


class _Stop(Exception):
    def __init__(self, verdict: Verdict) -> None:
        self.verdict = verdict


def _conflict_brief(base: str, rebase: bool = False) -> str:
    """How to resolve a conflict with the base (F16.6, F16.14)."""
    how = (
        f"rebase onto origin/{base}."
        if rebase
        else f"merge origin/{base} into it and resolve the conflicts. Do not rebase. The merge "
        "commit follows the commit rules like any other."
    )
    return (
        f"The branch conflicts with `{base}`: {how} Keep what both sides meant to do. Never merge "
        "a generated file by hand (a lock file, a snapshot, a screenshot, generated code or "
        "documentation): take either side, resolve everything else, then run the repository's own "
        "command that generates it and commit what it writes."
    )


def _conflict_unresolved(base: str, attempts: int) -> Outcome:
    """The question a conflict ends with that could not be resolved (F16.13)."""
    return _repairs_exhausted(
        attempts,
        "Resolving it needs somebody who knows what both sides are meant to do.",
        f"The branch still conflicts with `{base}` after {attempts} attempts to repair it.",
    )


def _repairs_exhausted(rounds: int, detail: str, summary: str = "") -> Outcome:
    """The question red checks end with once ``ciRepairAttempts`` rounds did not make them pass
    (F7.4, F16.7): a person knows what the worker could not find out."""
    return Outcome(
        "needs-input",
        f"{summary or f'The checks still fail after {rounds} repair rounds.'}\n\n{detail}",
        questions=(
            Question(
                "How should the work go on?",
                (
                    "Repair once more, looking where the comment points",
                    "Leave the branch to a person",
                ),
                "Repair once more, looking where the comment points",
            ),
        ),
    )


def _merge_message(base: str) -> str:
    """A merge commit that passes the commit gate (F7.1)."""
    return f"* {base} merged into the branch\n\n* takes up what {base} gained meanwhile"


@dataclass
class IssueRun:
    host: RepositoryHost
    workspace: WorkspacePort
    coordinator: Coordinator
    agent: Callable[[AgentRun], RunReport]
    verify: Callable[[Path], tuple[bool, str]]
    sessions: MutableMapping[tuple[int, str], str]
    clock: Clock
    sleep: Callable[[float], None]
    settings: RunSettings
    progress: Callable[[str], None] = lambda step: None
    """Told each step the run enters: understand, implement, verify, push, checks, merge."""
    blocked: Callable[[Blocker | None], None] = lambda blocker: None
    """Told when the run waits on something only a person can do, and when that is over."""

    conflict_changed: Callable[[bool], None] = lambda conflict: None
    cancelled: Callable[[], bool] = lambda: False
    trusted: Callable[[str], bool] = lambda login: False
    """Whether a login's reviews on a pull request are input to act on (F2.4, F16.2)."""
    disk_shortage: Callable[[], str] = lambda: ""
    """The free and the needed space while the disk has too little (F10.13), else empty."""

    def run(
        self, handle: ClaimHandle, issue: Issue, comments: tuple[Comment, ...], kind: RunKind
    ) -> Verdict:
        self._handle = handle
        self._issue = issue
        self._labels = issue.labels
        """The issue's labels, with those this run gave it."""
        self.conflict_changed(handle.claim.merge_conflict)
        self._consumed = max((comment.id for comment in comments), default=None)
        self._given = comments
        self._threads: tuple[ReviewThread, ...] = ()
        """The unresolved review threads this run answers (F16.8)."""
        self._review = ReviewState("")
        self._seen: dict[str, Any] = {}
        """A pull request's newest review and head this run saw; the claim keeps them (F16.2)."""
        self._understanding: str | None = None
        self._linked = False
        self._open_pulls: tuple[OpenPull, ...] = ()
        """What an issue that is started has to know about the work of others (F4.7)."""
        self._train = self.settings.merge_method == "train"
        self._pushed = False
        """This run pushed: whatever failed before, failed on an older head."""
        self._companions: dict[int, ClaimHandle] = {}
        """The issues worked together with this one, by their claims (F4.8)."""
        self._others: dict[int, Companion] = {}
        self._asked: list[Comment] = []
        """The questions the comments of this run answer (F4.9)."""
        self._before: list[Comment] = []
        """What was said before such a question on an issue nobody has started on."""
        self._gone: set[int] = set()
        """Candidates this run let go: what was said on them is no longer its business."""
        self._shipped: list[int] = []
        """Those it opened a pull request of their own for (F4.10)."""
        verdict = self._concluded(issue, comments, kind)
        bundle = self._handle.claim.bundle
        agreed = bundle is not None and bundle.agreed
        return replace(
            verdict,
            companions=tuple(self._companions) if agreed else (),
            shipped=tuple(self._shipped),
        )

    def _concluded(self, issue: Issue, comments: tuple[Comment, ...], kind: RunKind) -> Verdict:
        try:
            return self._run(issue, comments, kind)
        except RepositorySuspended as suspended:
            return Verdict("suspended", detail=str(suspended))
        except ClaimLost as lost:
            return Verdict("lost", detail=str(lost))
        except RepositoryRemoved:
            return Verdict("stopped", detail="repository removed")
        except RunStopped as stopped:
            if self.cancelled():
                return Verdict("stopped", detail="repository removed")
            self._release("worker:queued", "stopped", consumed=False)
            return Verdict("stopped", detail=str(stopped))
        except _Stop as stop:
            return stop.verdict

    def _check_cancelled(self) -> None:
        if self.cancelled():
            raise RepositoryRemoved

    def _progress(self, step: str) -> None:
        self._check_cancelled()
        self._handle = self.coordinator.renew(self._handle, step=step)
        self.progress(step)

    # --- the run ---------------------------------------------------------------------------------

    def _run(self, issue: Issue, comments: tuple[Comment, ...], kind: RunKind) -> Verdict:
        repo = self.host.repository
        branch = self._handle.claim.branch
        self._take_companions()
        self._fenced(lambda: self._label("worker:working"))
        pr_mode = kind is RunKind.PULL_REQUEST
        opened = self.host.pull_request(issue.number) if pr_mode else None
        base = (
            (opened.base_ref if opened else None)
            or self.settings.base_branch
            or self.host.info().default_branch
        )
        fork = opened is not None and not opened.same_repository(repo)
        # A fork's pull request is pushed back to the fork's own branch (F16.5).
        self._target = (
            (opened.head_repository, opened.head_ref) if opened and fork else (repo, branch)
        )
        if fork:
            tree = self.workspace.fork_worktree(repo, issue.number, base)
        else:
            tree = self.workspace.worktree(
                repo, issue.number, branch, base, resume=kind not in (RunKind.FIRST, RunKind.REOPEN)
            )
        label_choices = None
        if not pr_mode and not {name for name in issue.labels if not name.startswith("worker")}:
            label_choices = self.host.label_names() - {
                n for n in self.host.label_names() if n.startswith("worker")
            }

        if kind in (RunKind.FIRST, RunKind.REOPEN):
            self._open_pulls = self._pulls_of_others(branch)
        said = self.host.comments(issue.number)
        self._understanding = understanding_in(said)
        if comments:
            self._recall(issue, said, comments)
        if (
            self._understanding is None
            and self.settings.understand_first
            and kind in (RunKind.FIRST, RunKind.REOPEN)
        ):
            self._checkpoint("understand")
            verdict = self._understand(tree, base, issue, comments, kind, branch, label_choices)
            if verdict is not None:
                return verdict
            label_choices = None
        bundle = self._handle.claim.bundle
        if bundle is not None and not bundle.agreed:
            self._let_go(self._companions)  # nobody said yet that they fit

        if self._train and not fork:
            self.workspace.take_up(tree, branch)
        pushed = self.workspace.remote_head(*self._target)
        # A pull request's own commits are its author's: the gate checks only what this run adds.
        self._gate_from = pushed if pr_mode else None
        if pr_mode:
            self._seen["head"] = pushed
        corrections = errors = repairs = 0
        outcome: Outcome | None = None
        pull: PullRequest | None = opened
        waiting = opened
        """The open pull request the train may have, also while the agent runs for new input."""
        failure: str | None = None
        if self._train:
            if kind in (RunKind.REWORK, RunKind.CONTINUATION):
                waiting = self.host.find_pull_request(branch)
                pull = None if comments else waiting
            if waiting is not None:
                state, detail = self._look(waiting)
                failure = detail if state == "ci" else ""
                if not self._asked_again(comments):
                    repairs = self._handle.claim.repairs
            self._handle = self.coordinator.set_repairs(self._handle, repairs)
            if failure:
                repairs += 1
                if repairs > self.settings.ci_repair_attempts:
                    return self._ask(issue, _repairs_exhausted(repairs - 1, failure))
                self._handle = self.coordinator.set_repairs(self._handle, repairs)
        elif kind is RunKind.REWORK and not comments:
            # Nobody asked for anything: its pull request conflicts with the base (F16.11).
            pull = self.host.find_pull_request(branch)
        feedback = (
            self._pull_brief(opened, comments, tree, base, failure) if opened else failure or None
        )
        foreign = self._foreign(tree, base)
        if foreign:
            feedback = "\n\n".join(part for part in (foreign, feedback) if part)

        while True:
            if pull is None or feedback is not None:
                self._checkpoint("implement")
                report = self._agent(tree, issue, comments, kind, branch, label_choices, feedback)
                if report.limit is not None:
                    return self._pause(issue, report)
                if report.cut_off is not None:
                    return self._park(issue, tree, base, report)
                if report.outcome is None:
                    errors += 1
                    if errors > 1:
                        return self._fail(issue, report.error or "the agent produced no outcome")
                    feedback = f"The run ended without a usable outcome: {report.error}"
                    continue
                outcome = report.outcome
                if label_choices and outcome.labels:
                    self._apply_labels(issue, outcome.labels, label_choices)
                    label_choices = None
                if outcome.kind == "blocked":
                    return self._blocked(issue, outcome)
                leaving = self._leaving(outcome)
                for answer in leaving:
                    if not answer.questions and (held := self._no_room(issue, answer.reason)):
                        return held
                foreign = self._part_with(leaving, tree, base)
                if outcome.kind != "done":
                    if self._companions and self.host.find_pull_request(branch) is None:
                        self._hand_on()
                    return self._ask(issue, outcome)
                if foreign:
                    feedback = foreign
                    continue
                unanswered = self._unanswered(outcome)
                if unanswered:
                    corrections += 1
                    if corrections > self.settings.corrections:
                        return self._fail(issue, f"review threads left unanswered: {unanswered}")
                    feedback = (
                        "Answer every unresolved review thread in `threads` of the outcome, by "
                        f"its id; these have no answer: {unanswered}"
                    )
                    continue

                self._checkpoint("verify")
                problem = self._check(tree, base)
                if problem:
                    corrections += 1
                    if corrections > self.settings.corrections:
                        return self._fail(issue, problem)
                    feedback = problem
                    continue

                self._checkpoint("push")
                landed = self._wait_for_batch(waiting)
                if landed is not None and pr_mode:
                    text = (
                        f"{landed.url} was merged before the last changes for it were pushed, so "
                        "they are not in it. Open an issue for what is still missing."
                    )
                    self._fenced(partial(self.host.comment, issue.number, text))
                    return self._merge_pull(issue, landed, branch)
                if landed is not None:
                    # What is left of the work goes into a pull request of its own.
                    pull = waiting = None
                    if self.workspace.rebase(tree, base):
                        if not self.workspace.commits(tree, base):
                            return self._merge(issue, landed, branch, tree, base)
                        feedback = self._check(tree, base)
                    else:
                        feedback = (
                            f"{landed.url} was merged meanwhile, as one squashed commit. Rebase "
                            f"onto origin/{base}, dropping the commits that are already in it."
                        )
                    if feedback:
                        corrections += 1
                        if corrections > self.settings.corrections:
                            return self._fail(issue, feedback)
                        continue
                    pushed = self.workspace.remote_head(repo, branch)
                if self._separate(tree, base, branch, outcome):
                    feedback = self._foreign(tree, base)
                    if feedback:
                        continue
                if pr_mode:
                    pushed = self._push_on_top(tree)
                    self._answer_threads(issue.number, outcome, opened)
                else:
                    if not self._linked:
                        pushed = self._link(issue, tree, branch, base, pushed)
                        self._linked = True
                    pushed = self._push(tree, branch, pushed)
                if pull is None:
                    pull = self.host.find_pull_request(branch) or self._open(
                        issue, tree, base, branch, outcome
                    )
                self._keep_open(pull)
                feedback = None

            self._checkpoint("checks")
            state, detail = self._look(pull) if self._train else self._await(pull, issue)
            if state == "train":
                return self._hand_over(issue, pull)
            conflict = False
            if state == "merge":
                self._checkpoint("merge")
                if pr_mode:
                    return self._merge_pull(issue, pull, branch)
                return self._merge(issue, pull, branch, tree, base)
            if state == "rebase" and pr_mode:
                # Never rebase an author's branch: the moved base is merged in (F16.6).
                if self.workspace.merge_in(tree, base, _merge_message(base)):
                    problem = self._check(tree, base)
                    if not problem:
                        if self._in_batch(pull):
                            return self._hand_over(issue, pull)
                        pushed = self._push_on_top(tree)
                        continue
                    detail = problem
                else:
                    conflict = True
                    detail = _conflict_brief(base)
            elif state == "rebase":
                if self.workspace.rebase(tree, base):
                    problem = self._check(tree, base)
                    if not problem:
                        if self._in_batch(pull):
                            return self._hand_over(issue, pull)
                        pushed = self._push(tree, branch, pushed, force=True)
                        continue
                    detail = problem
                else:
                    conflict = True
                    detail = _conflict_brief(base, rebase=True)
            if conflict:
                self._conflict(True)
                if self._attempts_exhausted():
                    return self._ask(issue, _conflict_unresolved(base, MAX_CONFLICT_ATTEMPTS))
            if state == "timeout":
                return self._awaiting(issue, pull)
            if state == "blocked":
                return self._awaiting(issue, pull, reason=detail)
            repairs += 1
            if repairs > self.settings.ci_repair_attempts:
                rounds = repairs - 1
                return self._ask(
                    issue,
                    _conflict_unresolved(base, rounds)
                    if conflict
                    else _repairs_exhausted(rounds, detail),
                )
            if self._train:
                self._handle = self.coordinator.set_repairs(self._handle, repairs)
            feedback = detail

    # --- the merge train -------------------------------------------------------------------------

    def _look(self, pull: PullRequest) -> tuple[str, str]:
        """One look at a pull request the merge train is to merge, in the words of `_await`;
        ``train`` when nothing keeps the train from it (F7.9)."""
        if self._pushed:
            return "train", ""
        current = self.host.pull_request(pull.number)
        if current.merged:
            return "merge", ""
        found = diagnose(self.host, current)
        self._conflict(current.mergeable_state == "dirty")
        if found.trouble is None or self._in_batch(pull):
            return "train", ""
        if found.trouble == "conflict":
            return "rebase", ""
        if found.trouble == "train-failed":
            return "ci", self._train_failure(found)
        return self._failing([c for c in found.checks if c.conclusion in _FAILED])

    def _train_failure(self, found: Diagnosis) -> str:
        assert found.status is not None
        jobs = self.host.failed_jobs(found.status.url)
        return (
            "The merge train rejected the pull request: "
            f"{found.status.description or 'its full battery failed'}\n{found.status.url}\n\n"
            + "\n".join(f"- {job.name}: {job.conclusion}{self._log_tail(job)}" for job in jobs)
        ).strip()

    def _asked_again(self, comments: tuple[Comment, ...]) -> bool:
        """Whether a person said something since the last run, which starts the count of repair
        rounds anew."""
        seen = self._handle.claim.consumed_through.review
        if comments or not self._issue.is_pull_request:
            return bool(comments)
        activity = self.host.review_state(self._issue.number).activity
        return bool(fresh_reviews(activity, seen, self.trusted))

    def _in_batch(self, pull: PullRequest) -> bool:
        """Whether a push would discard the running batch (F7.10)."""
        return self._train and pull.number in self.host.train_batch()

    def _wait_for_batch(self, pull: PullRequest | None) -> PullRequest | None:
        """Wait until no running batch contains the pull request; the pull request when it was
        merged meanwhile."""
        if not self._train or pull is None:
            return None
        while self._in_batch(pull):
            self.sleep(self.settings.check_interval.total_seconds())
            self._checkpoint()
        current = self.host.pull_request(pull.number)
        return current if current.merged else None

    def _hand_over(self, issue: Issue, pull: PullRequest) -> Verdict:
        """Leave the pull request to the merge train and free the worker (F7.9)."""
        if issue.is_pull_request:
            held = self._merge_held(self.host.pull_request(pull.number))
            if held:
                return self._awaiting(issue, pull, note=held)
        self._checkpoint()
        self._handle = self.coordinator.fence(self._handle)
        self._release(TRAIN_LABEL, TRAIN_STEP)
        return Verdict(HANDED_OVER, detail=pull.url)

    # --- several issues in one run ---------------------------------------------------------------

    def _take_companions(self) -> None:
        """Whoever holds the leader's claim takes the whole bundle, also from a lost holder."""
        lead = self._handle.claim
        if not lead.companions:
            return
        found = self.coordinator.companions(lead)
        lost = [number for number in lead.companions if number not in found]
        if lost and lead.bundle:
            # Merged or let go right before a crash, which kept the leader's claim from saying so.
            bundle = lead.bundle.without(lost)
            merged = {number for number in lost if self.coordinator.is_done(number)}
            if bundle is not None:
                bundle = replace(bundle, left=tuple(n for n in bundle.left if n not in merged))
            self._handle = self.coordinator.set_bundle(self._handle, bundle)
        for number, handle in found.items():
            self._companions[number] = self.coordinator.follow(handle, self._handle.claim)
            self._others[number] = Companion(
                self.host.issue(number), understanding_in(self.host.comments(number))
            )

    def _label(self, label: str | None) -> None:
        """One label for all issues of the run."""
        for number in (*self._companions, self._issue.number):
            self.host.set_worker_label(number, label)

    def _release(self, label: str | None, step: str, consumed: bool = True) -> None:
        """End the run at ``step`` for all its issues; the leader's claim goes last, so a crash in
        between leaves the bundle with this worker."""
        self._label(label)
        for number, handle in self._companions.items():
            self._companions[number] = self.coordinator.release(handle, step=step)
        if consumed:
            self._handle = self.coordinator.release(
                self._handle, step=step, consumed=self._consumed, **self._seen
            )
        else:
            self._handle = self.coordinator.release(self._handle, step=step)

    def _hold(self, until: datetime | None, reason: str) -> None:
        """Pause all issues of the run; they stay with this worker."""
        for number, handle in self._companions.items():
            self._companions[number] = self.coordinator.pause(handle, until=until, reason=reason)
        self._handle = self.coordinator.pause(self._handle, until=until, reason=reason)
        self._label("worker:paused")

    def _let_go(
        self, numbers: Iterable[int], step: str = WAIT_STEP, consumed: int | None = None
    ) -> None:
        """Take issues out of the bundle and give them back at once: to the queue, where they are
        started like new ones, or at another ``step``, where they wait for a comment after
        ``consumed``."""
        numbers = tuple(numbers)
        if not numbers:
            return
        self._handle = self.coordinator.fence(self._handle)
        for number in numbers:
            self.coordinator.leave(self._companions.pop(number), step, consumed)
            self.host.set_worker_label(number, _LABEL_AT.get(step))
            self._others.pop(number, None)
            self._gone.add(number)
            log.info("%s#%d: no longer worked with #%d", *self._where(number))
        bundle = self._handle.claim.bundle
        if bundle is not None:
            self._handle = self.coordinator.set_bundle(self._handle, bundle.without(numbers))

    def _dismiss(self, answer: BundleAnswer) -> None:
        """Let one issue leave with its questions, or the reason why it cannot be done, posted on
        it; whoever takes it after the answer need not be this worker (F4.9)."""
        number = answer.issue
        if answer.questions:
            step, text = "needs-input", _question_comment(answer.reason, answer.questions)
        else:
            reason = answer.reason or "no reason given"
            step, text = "failed", f"I gave up on this issue: {reason}"
        self._fenced(partial(self.host.comment, number, text))
        if number in self._companions:  # not labelled worker:skip just now
            # Until now the leader's claim counted what was read here; what came since is new.
            self._let_go([number], step, self._seen_on([number]))

    def _seen_on(self, numbers: Collection[int]) -> int | None:
        """The newest comment that this run or one before it read on these issues."""
        before = self._handle.claim.consumed_through.comment
        read = [comment.id for comment in self._given if comment.issue in numbers]
        return max(read if before is None else [*read, before], default=None)

    def _leaving(self, outcome: Outcome) -> list[BundleAnswer]:
        """The issues of the bundle that the agent could not finish."""
        return [
            answer
            for answer in {answer.issue: answer for answer in outcome.bundle}.values()
            if not answer.fits and answer.issue in self._companions
        ]

    def _part_with(self, leaving: list[BundleAnswer], tree: Path, base: str) -> str | None:
        """Let the issues go that could not be finished; what to do about their commits."""
        for answer in leaving:
            if answer.issue in self._companions:
                self._dismiss(answer)
        return self._foreign(tree, base) if leaving else None

    def _hand_on(self) -> None:
        """The first issue leaves before anything of the bundle has a pull request: the others
        return to the queue together, led by the next of them, on a branch of its own (F4.9)."""
        lead, *rest = self._companions
        self._handle = self.coordinator.fence(self._handle)
        # The followers first: until the new leader names them, they are only freed one by one.
        for number in rest:
            self.coordinator.leave(self._companions[number], WAIT_STEP, bundle=Bundle(lead))
        self.coordinator.leave(
            self._companions[lead], WAIT_STEP, bundle=Bundle(lead, tuple(rest), agreed=True)
        )
        bundle = self._handle.claim.bundle
        if bundle is not None:
            self._handle = self.coordinator.set_bundle(self._handle, bundle.without((lead, *rest)))
        for number in (lead, *rest):
            self.host.set_worker_label(number, "worker:queued")
            log.info("%s#%d: goes on without #%d", *self._where(number))
        self._companions.clear()
        self._others.clear()

    def _recall(self, issue: Issue, said: list[Comment], comments: tuple[Comment, ...]) -> None:
        """Find the questions that ``comments`` answer. On an issue without a restatement nobody
        has started, and whoever does now was not told what was said before the question."""
        consumed = self._handle.claim.consumed_through.comment
        self._asked = open_questions(said, consumed)
        if self._asked and self._understanding is None:
            given = {comment.id for comment in comments}
            self._before = [
                comment
                for comment in said
                if comment.id < self._asked[0].id
                and comment.id not in given
                and not comment.is_own_output
                and self.trusted(comment.author.login)
            ]

    def _where(self, number: int) -> tuple[str, int, int]:
        return self.host.repository, number, self._issue.number

    def _tell_companions(self, what: str) -> None:
        for number in tuple(self._companions):
            text = f"Worked together with #{self._issue.number}, which {what}"
            self._fenced(partial(self.host.comment, number, text))

    def _agree(self, outcome: Outcome) -> str:
        """Keep the candidates that fit, restated on their own issues, and let the others go;
        returns what the leader's restatement says about it."""
        if not self._companions:
            return ""
        answers = {answer.issue: answer for answer in outcome.bundle}
        fitting, lines = [], []
        for number in self._companions:
            answer = answers.get(number)
            fits = answer is not None and answer.fits and bool(answer.restatement)
            if fits:
                fitting.append(number)
            reason = answer.reason if answer and answer.reason else "no reason given"
            asks = answer is not None and bool(answer.questions)
            how = "fits" if fits else "waits for an answer" if asks else "is worked on its own"
            lines.append(f"- #{number} {how}: {reason}")
        for answer in answers.values():
            if answer.questions and answer.issue in self._companions:
                self._dismiss(answer)
        self._let_go([number for number in self._companions if number not in fitting])
        choices = {name for name in self.host.label_names() if not name.startswith("worker")}
        for number in fitting:
            other, answer = self._others[number], answers[number]
            if answer.labels and not own_labels(other.issue):
                self._apply_labels(other.issue, answer.labels, choices)
            if number not in self._companions:
                continue  # labelled worker:skip just now
            self._others[number] = Companion(other.issue, answer.restatement)
            if other.understanding is None:
                text = f"Worked together with #{self._issue.number}.\n\n{answer.restatement}"
                self._fenced(partial(self.host.comment, number, _understanding_comment(text)))
        return "\n\nWorked in the same run:\n\n" + "\n".join(lines)

    def _separate(self, tree: Path, base: str, branch: str, outcome: Outcome) -> bool:
        """Ship the issues that have no file in common with this one with pull requests of their
        own, from the commits just verified together (F4.10). Nothing goes out before every
        branch is cut; when one cannot be, all stay in one pull request."""
        if not self._companions or self.host.find_pull_request(branch) is not None:
            return False
        repo = self.host.repository
        commits = [
            (commit.sha, commit.message.partition("\n")[0])
            for commit in self.workspace.commits(tree, base)
        ]
        groups = separate(
            [(subject, self.workspace.files(tree, sha)) for sha, subject in commits],
            (self._issue.number, *self._companions),
        )
        if len(groups) < 2:
            return False

        def of(group: tuple[int, ...]) -> list[str]:
            return [sha for sha, subject in commits if foreign_commits([subject], group)]

        own, *others = groups  # this issue is the first one, and so is its group
        trees: list[Path] = []
        for group in others:
            part = self._companions[group[0]].claim.branch
            cut = self.workspace.cut(repo, tree, group[0], part, base, of(group))
            if cut is None:
                for done, _ in zip(others, trees, strict=False):
                    self.workspace.remove(repo, done[0], self._companions[done[0]].claim.branch)
                return False
            trees.append(cut)
        for group, cut in zip(others, trees, strict=True):
            self._ship(group, cut, base, outcome)
        self.workspace.retain(tree, base, of(own))
        return True

    def _ship(self, group: tuple[int, ...], tree: Path, base: str, outcome: Outcome) -> None:
        """Open the pull request of ``group``, led by its first issue, and let the group go. That
        claim is written first and names the rest: until it is, a crash repeats these steps."""
        first, *rest = group
        issue, branch = self._others[first].issue, self._companions[first].claim.branch
        pushed = self.workspace.remote_head(self.host.repository, branch)
        self._push(tree, branch, self._link(issue, tree, branch, base, pushed))
        pull = self.host.find_pull_request(branch) or self._open(
            issue, tree, base, branch, outcome, rest
        )
        self._handle = self.coordinator.fence(self._handle)
        step, label = (TRAIN_STEP, TRAIN_LABEL) if self._train else (SHIPPED_STEP, "worker:queued")
        consumed = self._seen_on(group)
        for number in group:
            self.host.set_worker_label(number, label)
            bundle = Bundle(first, tuple(rest) if number == first else (), agreed=number == first)
            self.coordinator.leave(
                self._companions.pop(number), step, consumed, bundle if rest else None
            )
            self._shipped.append(number)
            self._others.pop(number)
            self._gone.add(number)
            log.info("%s#%d: shipped apart from #%d: %s", *self._where(number), pull.url)
        whole = self._handle.claim.bundle
        if whole is not None:
            self._handle = self.coordinator.set_bundle(self._handle, whole.without(group))

    def _foreign(self, tree: Path, base: str) -> str | None:
        """What to do about commits of issues that left the bundle, or None."""
        bundle = self._handle.claim.bundle
        if bundle is None or not bundle.left:
            return None
        found = foreign_commits(
            [commit.message.partition("\n")[0] for commit in self.workspace.commits(tree, base)],
            bundle.left,
        )
        if not found:
            return None
        return (
            "These commits belong to issues that are no longer part of this run. Take them out of "
            "the branch (an interactive-free `git rebase --onto`), keep the others and make the "
            "build and the tests pass without them:\n\n" + "\n".join(f"- {s}" for s in found)
        )

    def _keep_open(self, pull: PullRequest) -> None:
        """The pull request must not close an issue that left the bundle."""
        bundle = self._handle.claim.bundle
        if bundle is None or not bundle.left:
            return
        body = without_closing(pull.body, bundle.left)
        if body != "\n".join(pull.body.splitlines()):
            self._fenced(partial(self.host.set_body, pull.number, body))

    # --- steps -----------------------------------------------------------------------------------

    def _pulls_of_others(self, branch: str) -> tuple[OpenPull, ...]:
        """The open pull requests an issue may collide with (F4.7), by people who may push here
        or are trusted: their titles go into the prompt. Without an answer the work starts too."""
        try:
            pulls = self.host.open_pulls()
        except RateLimited:
            raise
        except GitHubError as error:
            log.warning("%s: pull requests not listed: %s", self.host.repository, error)
            return ()
        return tuple(
            pull
            for pull in pulls
            if pull.head_ref != branch and (pull.same_repository or self.trusted(pull.author))
        )

    def _attempts_exhausted(self) -> bool:
        """Whether this conflict had its attempts already, in the runs before this one."""
        repair = self._handle.claim.conflict_repair
        return repair is not None and repair.attempts > MAX_CONFLICT_ATTEMPTS

    def _apply_labels(self, issue: Issue, proposed: tuple[str, ...], choices: set[str]) -> None:
        """Apply the labels the run chose. With ``createMissingLabels`` on, a label the
        repository lacks is created first; off, it is dropped (F4.2). The ``worker:*``
        namespace stays the manager's own and is never created from an outcome."""
        chosen = [label for label in proposed if label in choices]
        if self.settings.create_missing_labels:
            for label in proposed:
                if label in choices or label.startswith("worker:"):
                    continue
                self._fenced(partial(self.host.create_label, label))
                chosen.append(label)
        if chosen:
            self._fenced(partial(self.host.add_labels, issue.number, chosen))
            self._labels |= frozenset(chosen)

    def _understand(
        self,
        tree: Path,
        base: str,
        issue: Issue,
        comments: tuple[Comment, ...],
        kind: RunKind,
        branch: str,
        label_choices: set[str] | None,
    ) -> Verdict | None:
        """Restate the issue before any work, apply the labels, post the restatement (F4.5), and
        split it into sub-issues when the agent found independent parts (F4.6)."""
        may_split = self.settings.split_issues and parent_of(issue) is None
        may_wait = kind is RunKind.FIRST and bool(self._open_pulls)
        feedback: str | None = None
        for _ in range(2):
            report = self._agent(
                tree,
                issue,
                comments,
                kind,
                branch,
                label_choices,
                feedback,
                phase="understand",
                may_split=may_split,
                may_wait=may_wait,
            )
            outcome = report.outcome
            if (
                report.limit is not None
                or report.cut_off is not None
                or (outcome is not None and outcome.kind != "done")
            ):
                self._let_go(self._companions)  # nobody has started on them
            if report.limit is not None:
                return self._pause(issue, report)
            if report.cut_off is not None:
                return self._park(issue, tree, base, report)
            if outcome is not None and outcome.kind != "done":
                return self._ask(issue, outcome)
            if outcome is not None and outcome.wait_for and may_wait:
                if outcome.wait_for in {pull.number for pull in self._open_pulls}:
                    self._let_go(self._companions)
                    return self._wait_for(issue, branch, outcome.wait_for, outcome.summary)
                feedback = (
                    f"#{outcome.wait_for} is none of the open pull requests listed above. Name one "
                    "of them in `waitFor`, or 0 and the issue is worked now."
                )
                continue
            parts = outcome.sub_issues if outcome is not None and may_split else ()
            if outcome is not None and outcome.restatement and len(parts) == 1:
                feedback = (
                    "A split needs at least two independent parts. Either name every part in "
                    "`subIssues`, or leave `subIssues` empty and the issue is worked as a whole."
                )
                continue
            if outcome is not None and outcome.restatement:
                if parts:
                    self._let_go(self._companions)
                    self._create_sub_issues(issue, outcome)
                if label_choices and outcome.labels:
                    self._apply_labels(issue, outcome.labels, label_choices)
                together = self._agree(outcome)
                body = _understanding_comment(outcome.restatement + together)
                self._fenced(partial(self.host.comment, issue.number, body))
                self._understanding = outcome.restatement
                bundle = self._handle.claim.bundle
                if bundle is not None:
                    self._handle = self.coordinator.set_bundle(
                        self._handle, replace(bundle, agreed=True)
                    )
                return self._split(issue, branch) if parts else None
            reason = report.error if outcome is None else "the outcome has no restatement"
            feedback = (
                f"The understanding run is not usable: {reason}. Write `.ghiw/outcome.json` with "
                "a `restatement` of the issue as described below."
            )
        self._let_go(self._companions)
        return self._fail(issue, f"the issue could not be restated: {feedback}")

    def _agent(
        self,
        tree: Path,
        issue: Issue,
        comments: tuple[Comment, ...],
        kind: RunKind,
        branch: str,
        label_choices: set[str] | None,
        feedback: str | None,
        phase: str = "implement",
        may_split: bool = False,
        may_wait: bool = False,
    ) -> RunReport:
        self._check_cancelled()
        key = (issue.number, self.settings.worker)
        others = tuple(self._others.values())
        bare = phase == "understand" and any(not own_labels(other.issue) for other in others)
        prompt = build_prompt(
            self.host.repository,
            branch,
            issue,
            [
                *self._before,
                *(comment for comment in comments if comment.issue not in self._gone),
            ],
            kind,
            label_choices,
            feedback,
            understanding=self._understanding,
            phase=phase,
            may_split=may_split,
            open_pulls=self._open_pulls,
            may_wait=may_wait,
            areas=areas_of(
                self.settings.areas, self._labels.union(*(other.issue.labels for other in others))
            ),
            companions=others,
            bundle_labels=(
                {name for name in self.host.label_names() if not name.startswith("worker")}
                if bare
                else ()
            ),
            asked=self._asked,
        )
        report = self.agent(
            AgentRun(
                worktree=tree,
                prompt=prompt,
                session=self.sessions.get(key),
                model=self.settings.model,
            )
        )
        self._check_cancelled()
        if report.session:
            self.sessions[key] = report.session
        self._handle = self.coordinator.renew(
            self._handle, model=display_model(report.model) if report.model else None
        )
        self._checkpoint()
        if report.authentication:
            self._hold(None, report.authentication)
            raise _Stop(Verdict("auth-blocked", detail=report.authentication))
        return report

    def _check(self, tree: Path, base: str) -> str | None:
        """Why the work is not done yet, or None: verification, then commits, then the gate."""
        self._check_cancelled()
        ok, output = self.verify(tree)
        self._checkpoint()
        if not ok:
            return "The build or tests fail:\n\n" + output[-6000:]
        gate_from = getattr(self, "_gate_from", None)
        commits = (
            self.workspace.commits_since(tree, gate_from)
            if gate_from
            else self.workspace.commits(tree, base)
        )
        if gate_from:
            # A merged base brings its own commits along; they are not this run's to reword.
            own = {commit.sha for commit in self.workspace.commits(tree, base)}
            commits = [commit for commit in commits if commit.sha in own]
        if not commits:
            return "There is no commit on the branch yet. Commit the work following the rules."
        problems = []
        for commit in commits:
            for violation in self.settings.gate.check(commit.message):
                where = f"{commit.sha[:10]} line {violation.line}"
                problems.append(f"- {where}: {violation.rule}, {violation.detail}")
        if problems:
            return (
                "These commits break the commit rules. Rewrite them (for example with an "
                "interactive-free `git rebase` and `git commit --amend`) and keep the work:\n\n"
                + "\n".join(problems)
            )
        foreign = self._foreign(tree, base)
        if foreign or not self._companions:
            return foreign
        subjects = [commit.message.partition("\n")[0] for commit in commits]
        return commit_problem(subjects, (self._issue.number, *self._companions))

    def _link(
        self, issue: Issue, tree: Path, branch: str, base: str, pushed: str | None
    ) -> str | None:
        """Link the branch to the issue before its first push (F5.3); returns the remote head the
        push leases against. ``createLinkedBranch`` only creates a branch, so a new one is created
        linked at the base commit and the push fast-forwards it; an existing unlinked one is kept
        and linking it by hand is asked for once."""
        if branch in self.host.linked_branches(issue.number):
            return pushed
        if pushed is None:
            oid = self.workspace.fork_point(tree, base)
            try:
                self._fenced(partial(self.host.link_branch, issue.number, branch, oid))
            except RateLimited:
                raise
            except GitHubError as error:
                if error.status >= 500:
                    raise  # GitHub's trouble, not the issue's: the run is retried
                reason = f"the branch `{branch}` could not be linked to the issue: {error}"
                raise _Stop(self._fail(self._issue, reason)) from error
            return oid
        if not any(LINK_MARKER in comment.body for comment in self.host.comments(issue.number)):
            text = (
                f"The branch `{branch}` existed before it could be linked to this issue, and "
                "GitHub links only a branch it creates itself, so it is kept as it is. Link it by "
                "hand in the issue's *Development* panel to see it there; the work goes on "
                f"meanwhile.\n\n{LINK_MARKER}"
            )
            self._fenced(partial(self.host.comment, issue.number, text))
        return pushed

    def _push_on_top(self, tree: Path) -> str:
        """Push a pull request's branch fast-forward only, on top of its author's commits, to the
        repository its branch lives in: this one, or the fork it came from (F16.5)."""
        self._checkpoint()
        self._handle = self.coordinator.fence(self._handle)
        repository, branch = self._target
        head = self.workspace.push_fast_forward(repository, tree, branch)
        self._seen["head"] = head
        self._pushed = True
        return head

    def _pull_brief(
        self,
        pull: PullRequest,
        comments: tuple[Comment, ...],
        tree: Path,
        base: str,
        failure: str | None = None,
    ) -> str | None:
        """What the pull request asks for, as the run's first instructions; None when nothing but
        merging is left (F16.5). ``failure`` is what was already found to fail, empty for nothing;
        None looks at the checks here."""
        review = self.host.review_state(pull.number)
        self._seen["review"] = review.newest
        self._review = review
        # A thread the manager answered waits for its reviewer (F16.8).
        self._threads = tuple(thread for thread in review.threads if not thread.answered)
        failed = (
            [c for c in self.host.checks(pull.head_sha) if c.conclusion in FAILED_CONCLUSIONS]
            if failure is None
            else []
        )
        parts = [failure] if failure else []
        if failed:
            parts.append(
                "These checks fail on the pull request's head; make them pass:\n"
                + "\n".join(
                    f"- {check.name}: {check.summary or check.conclusion}"
                    + "".join(f"\n  {note}" for note in check.annotations)
                    + self._log_tail(check)
                    for check in failed
                )
            )
        if review.decision == "CHANGES_REQUESTED":
            parts.append("A review requested changes; make them.")
        if self._threads:
            parts.append(
                "Unresolved review threads; address each one and answer it in `threads` of the "
                "outcome, by its id:\n"
                + "\n".join(
                    f"- [{thread.id}] {thread.path}:{thread.line} by {thread.author}: {thread.body}"
                    for thread in self._threads
                )
            )
        seen = self._handle.claim.consumed_through.review
        asked = [r for r in fresh_reviews(review.activity, seen, self.trusted) if r.asks]
        if asked:
            parts.append(
                "New reviews and review comments; address each one:\n"
                + "\n".join(f"- by {item.author}: {item.body.strip()}" for item in asked)
            )
        read = self._handle.claim.consumed_through.comment
        fresh = [
            comment
            for comment in comments
            if (read is None or comment.id > read)
            and not comment.is_own_output
            and self.trusted(comment.author.login)
        ]
        if fresh:
            parts.append(
                "New comments on the pull request; address each one:\n"
                + "\n".join(f"- by {c.author.login}: {c.body.strip()}" for c in fresh)
            )
        if not parts:
            return None
        if pull.mergeable_state == "dirty" and not self._attempts_exhausted():
            parts.append(_conflict_brief(base))
        head = f"Pull request #{pull.number}: {pull.title} ({pull.head_ref} into {pull.base_ref})"
        change = f"The change against {base}:\n```diff\n{self.workspace.change(tree, base)}\n```"
        return "\n\n".join([head, pull.body, change, *parts]).strip()

    def _unanswered(self, outcome: Outcome) -> str:
        """The ids of the given review threads the outcome has no answer for, comma-separated."""
        answered = {answer.id for answer in outcome.threads}
        return ", ".join(thread.id for thread in self._threads if thread.id not in answered)

    def _answer_threads(self, number: int, outcome: Outcome, pull: PullRequest | None) -> None:
        """Once the change is pushed: answer each given review thread, resolve the ones it
        settles, and ask the reviewers who requested changes to review again (F16.8)."""
        given = {thread.id for thread in self._threads}
        for answer in outcome.threads:
            if answer.id not in given:
                continue
            self._fenced(partial(self.host.reply_to_thread, answer.id, answer.reply))
            if answer.resolved:
                self._fenced(partial(self.host.resolve_thread, answer.id))
        self._threads = ()
        author = pull.author if pull else ""
        again = tuple(
            login for login in changes_requested_by(self._review.activity) if login != author
        )
        if again:
            self._fenced(partial(self.host.request_reviewers, number, again))
        self._review = ReviewState("")

    def _log_tail(self, check: Check) -> str:
        """The end of a failed Actions job's log, where the failure usually is (F16.5)."""
        log = self.host.job_log(check.id) if check.id else ""
        lines = log.replace("\r\n", "\n").rstrip().splitlines()[-LOG_TAIL_LINES:]
        if not lines:
            return ""
        return (
            "\n  The end of its log:\n  ```\n"
            + "\n".join(f"  {line}" for line in lines)
            + "\n  ```"
        )

    def _merge_pull(self, issue: Issue, pull: PullRequest, branch: str) -> Verdict:
        """Merge a pull request somebody else opened; its own closing keywords close its issues,
        and its branch is its author's to delete (F16.9)."""
        current = self.host.pull_request(pull.number)
        if not current.merged:
            held = self._merge_held(current)
            if held:
                return self._awaiting(issue, pull, note=held)
        self._check_cancelled()
        self._handle = self.coordinator.fence(self._handle)
        if not current.merged:
            self.host.merge(pull.number, self.settings.merge_method, current.head_sha)
        self.host.set_worker_label(issue.number, None)
        self.coordinator.complete(self._handle, consumed=self._consumed, **self._seen)
        self.workspace.remove(self.host.repository, issue.number, branch)
        return Verdict("merged", detail=current.url)

    def _merge_held(self, current: PullRequest) -> str | None:
        """Why a pull request somebody else opened must not merge yet, though its checks are green
        and the branch rules allow it (F16.9): a draft, or a review that requests changes."""
        if current.draft:
            return (
                f"{current.url} is ready, but it is a draft, and a draft is never merged. Mark it "
                "ready for review and comment here, and it merges."
            )
        if self.host.review_state(current.number).decision == "CHANGES_REQUESTED":
            return (
                f"{current.url} is ready, but a review still requests changes. It merges once the "
                "reviewers who asked for them approve it, or their review is dismissed."
            )
        return None

    def _push(self, tree: Path, branch: str, expected: str | None, force: bool = False) -> str:
        self._checkpoint()
        self._handle = self.coordinator.fence(self._handle)
        head = self.workspace.push(self.host.repository, tree, branch, expected)
        self._pushed = True
        return head

    def _open(
        self,
        issue: Issue,
        tree: Path,
        base: str,
        branch: str,
        outcome: Outcome,
        others: Iterable[int] | None = None,
    ) -> PullRequest:
        """``others`` are the issues it closes besides ``issue``: by default, all of the run."""
        together = tuple(self._companions if others is None else others)
        bundle = self._handle.claim.bundle
        apart = (
            {bundle.id, *bundle.issues, *bundle.left} - {issue.number, *together}
            if bundle
            else set()
        )
        scenarios = "\n".join(
            f"- {scenario}"
            for scenario in outcome.scenarios
            if not foreign_commits([scenario.partition(":")[0]], tuple(apart))
        )
        body = "\n".join(self._changes(tree, base))
        if scenarios:
            body += f"\n\nScenarios:\n{scenarios}"
        body += "\n"
        for number in (issue.number, *together):
            body += f"\nCloses #{number}"
        title = self._subject(issue, tree, base, together)
        if issue.number == self._issue.number:
            self._title = title
        self._checkpoint()
        self._handle = self.coordinator.fence(self._handle)
        return self.host.create_pull_request(branch, base, title, body)

    def _subject(self, issue: Issue, tree: Path, base: str, together: Iterable[int]) -> str:
        """The issue's title behind the prefix of the branch's first commit."""
        commits = self.workspace.commits(tree, base)
        prefix = commits[0].message[:1] if commits else "*"
        others = ", ".join(f"#{number}" for number in together)
        return f"{prefix} {issue.title}" + (f" (with {others})" if others else "")

    def _changes(self, tree: Path, base: str) -> list[str]:
        """The branch's change lines, oldest commit first: what the PR, the squash commit and the
        closing comment say, instead of prose."""
        found: list[str] = []
        for commit in self.workspace.commits(tree, base):
            found += [line for line in change_lines(commit.message) if line not in found]
        return found

    def _await(self, pull: PullRequest, issue: Issue) -> tuple[str, str]:
        """Wait until the pull request can merge, needs a rebase, fails its checks or times out."""
        try:
            return self._await_checks(pull)
        finally:
            self.blocked(None)

    def _await_checks(self, pull: PullRequest) -> tuple[str, str]:
        deadline = self.clock.now() + self.settings.checks_timeout
        while True:
            self._handle = self.coordinator.fence(self._handle)
            self._checkpoint()
            current = self.host.pull_request(pull.number)
            if current.mergeable_state == "dirty":
                self._conflict(True)
            elif (
                current.merged
                or current.mergeable_state in _MERGEABLE
                or current.mergeable_state in ("behind", "blocked")
            ):
                self._conflict(False)
            if current.merged or current.mergeable_state in _MERGEABLE:
                return "merge", ""
            if current.mergeable_state in _REBASE:
                return "rebase", ""
            failing = [c for c in self.host.checks(current.head_sha) if c.conclusion in _FAILED]
            if failing:
                return self._failing(failing)
            if self.clock.now() >= deadline:
                return "timeout", ""
            waiting = self._report_approvals(current)
            # Someone may approve any moment: look again soon, so the blocker goes as soon as
            # the runs start.
            interval = self.settings.check_interval.total_seconds()
            self.sleep(min(interval, 10.0) if waiting else interval)

    def _failing(self, failing: list[Check]) -> tuple[str, str]:
        """What failed checks ask for: a repair, or a person when CI never ran them."""
        if all(_never_started(check) for check in failing):
            return "blocked", failing[0].annotations[0]
        lines = [
            f"- {check.name}: {check.conclusion}\n{check.summary}" + self._log_tail(check)
            for check in failing
        ]
        return "ci", "The pull request's checks fail:\n\n" + "\n".join(lines)

    def _conflict(self, conflict: bool) -> None:
        self._check_cancelled()
        self._handle = self.coordinator.set_merge_conflict(self._handle, conflict)
        self.conflict_changed(conflict)

    def _report_approvals(self, current: PullRequest) -> bool:
        """CI that GitHub holds back for approval would wait silently; say so where it shows."""
        waiting = self.host.waiting_for_approval(current.head_sha)
        # Runs of this repository's own branch (the manager's pushes, the screenshot bot) are
        # approved here; only a fork's need a person.
        for run in waiting:
            if run.own:
                self._fenced(partial(self.host.approve_run, run.id))
        waiting = [run for run in waiting if not run.own]
        if not waiting:
            self.blocked(None)
            return False
        names = ", ".join(sorted({_described(run) for run in waiting}))
        self.blocked(
            Blocker(
                reason=f"{names} {'waits' if len(waiting) == 1 else 'wait'} for approval to run; "
                "the merge needs it, whatever else already runs",
                url=waiting[0].url or current.url,
                approvals=tuple(run.id for run in waiting),
            )
        )
        return True

    def _merge(
        self, issue: Issue, pull: PullRequest, branch: str, tree: Path, base: str
    ) -> Verdict:
        current = self.host.pull_request(pull.number)
        if current.mergeable_state == "dirty":
            self._conflict(True)
        changes = "\n".join(self._changes(tree, base))
        # The PR's own title carries the change-line prefix, also when another run opened it.
        subject = (
            current.title
            or getattr(self, "_title", "")
            or self._subject(issue, tree, base, self._companions)
        )
        title = f"{subject} (#{pull.number})"
        self._check_cancelled()
        self._handle = self.coordinator.fence(self._handle)
        merge_sha = (
            ""
            if current.merged
            else self.host.merge(
                pull.number, self.settings.merge_method, current.head_sha, title, changes
            )
        )
        self.host.delete_branch(branch)
        said = f"Merged in {current.url}"
        text = f"{said} ({merge_sha or 'already merged'}).\n\n{changes}"
        for number, handle in self._companions.items():
            finish_companion(self.host, self.coordinator, handle, said, text, self._consumed)
            log.info("%s#%d: merged with #%d", *self._where(number))
        if self.host.issue(issue.number).state != "closed":
            self.host.close_issue(issue.number)
        self.host.comment(issue.number, text)
        self.host.set_worker_label(issue.number, None)
        self.coordinator.complete(self._handle, consumed=self._consumed, **self._seen)
        self.workspace.remove(self.host.repository, issue.number, branch)
        return Verdict("merged", detail=current.url)

    def _ask(self, issue: Issue, outcome: Outcome) -> Verdict:
        text = _question_comment(outcome.summary, outcome.questions)
        self._fenced(lambda: self.host.comment(issue.number, text))
        self._tell_companions("waits for an answer there. A comment here continues the work too.")
        self._release("worker:needs-input", "needs-input")
        return Verdict(
            outcome.kind if outcome.kind == "needs-input" else "needs-input", detail=outcome.summary
        )

    def _park(self, issue: Issue, tree: Path, base: str, report: RunReport) -> Verdict:
        """The run hit `runTimeout` or its budget (F6.7): another run would spend the same limit
        again, so the issue waits for a person, told what was finished and what was not."""
        assert report.cut_off is not None
        subjects = [
            (commit.message.splitlines() or [""])[0]
            for commit in self.workspace.commits(tree, base)
        ]
        body = park_comment(
            report.cut_off,
            commits=[subject for subject in subjects if subject.strip()],
            journal=self.workspace.journal(tree),
            cost_usd=report.usage.cost_usd if report.usage else None,
        )
        self._fenced(lambda: self.host.comment(issue.number, body))
        self._tell_companions("waits for an answer there. A comment here continues the work too.")
        self._release("worker:needs-input", "needs-input")
        return Verdict("needs-input", detail=body.splitlines()[0])

    def _create_sub_issues(self, issue: Issue, outcome: Outcome) -> None:
        """One queued sub-issue per part. Parts that already exist, from a run that crashed half
        way, are reused by title, so a retry creates no twin."""
        labels = [*inherited_labels(issue.labels, self.settings.areas), "worker:queued"]
        existing = self.host.sub_issues(issue.number)
        for part in missing_sub_issues(outcome.sub_issues, existing):
            body = sub_issue_body(issue.number, part)
            self._fenced(
                partial(self.host.create_sub_issue, issue.number, part.title, body, labels)
            )

    def _split(self, issue: Issue, branch: str) -> Verdict:
        """The parent waits for its sub-issues and holds nothing; nothing is implemented on it."""
        children = self.host.sub_issues(issue.number)
        lines = ["Split into sub-issues that are worked on their own:", ""]
        lines += [f"- #{child.number} {child.title}" for child in children]
        self._fenced(partial(self.host.comment, issue.number, "\n".join(lines)))
        self.host.set_worker_label(issue.number, SPLIT_LABEL)
        self.coordinator.release(
            self._handle, step=SPLIT_STEP, consumed=self._consumed, **self._seen
        )
        self.workspace.remove(self.host.repository, issue.number, branch)
        return Verdict("split", detail=", ".join(f"#{child.number}" for child in children))

    def _wait_for(self, issue: Issue, branch: str, number: int, reason: str) -> Verdict:
        """Put the issue back into the queue until pull request ``number`` is closed (F4.7). Its
        comments stay unread, so the first run that follows is told all of them."""
        text = f"This issue waits until #{number} is closed, to avoid a conflict: {reason}"
        self._fenced(partial(self.host.comment, issue.number, text))
        self.host.set_worker_label(issue.number, "worker:queued")
        self.coordinator.release(self._handle, step=WAIT_STEP, wait_for=number)
        self.workspace.remove(self.host.repository, issue.number, branch)
        return Verdict("waiting", detail=f"#{number}")

    def _pause(self, issue: Issue, report: RunReport) -> Verdict:
        assert report.limit is not None
        until = report.limit.reset_at or self.clock.now() + self.settings.limit_probe
        self._hold(until, report.limit.message)
        return Verdict("paused", until=until, detail=report.limit.message)

    def _blocked(self, issue: Issue, outcome: Outcome) -> Verdict:
        """The machine stops the work, not the issue: the operator sees it in the log and the UI,
        the issue only gets the paused label, and the run tries again later, each time a while
        longer, since every try is a whole agent run (F8.5). The account is not limited by it."""
        until = self.clock.now() + blocked_retry(
            self._handle.claim.runs,
            self.settings.environment_retry,
            self.settings.environment_retry_max,
        )
        reason = f"blocked on this machine: {outcome.summary}"
        self._hold(until, reason)
        return Verdict("blocked", until=until, detail=reason)

    def _awaiting(
        self, issue: Issue, pull: PullRequest, reason: str | None = None, note: str | None = None
    ) -> Verdict:
        if note:
            text = note
        elif reason:
            text = (
                f"{pull.url} is ready, but CI could not run, so nothing in the code can fix it: "
                f"{reason}\n\nOnce CI runs again, comment here and the work continues."
            )
        else:
            text = (
                f"{pull.url} is ready, but the repository's rules block the merge (a required "
                "review or required checks). It merges once they are satisfied and the issue "
                "gets a new comment or approval."
            )
        self._fenced(lambda: self.host.comment(issue.number, text))
        self._tell_companions(f"waits at {pull.url}. A comment here continues the work too.")
        self._release("worker:awaiting-review", "awaiting-review")
        return Verdict("awaiting-review", detail=pull.url)

    def _no_room(self, issue: Issue, reason: str) -> Verdict | None:
        """Pause instead of failing while the disk has too little space: a full disk fails any
        build, so it says nothing about the issue (F10.13)."""
        shortage = self.disk_shortage()
        if not shortage:
            return None
        log.info("%s#%d: %s", self.host.repository, issue.number, reason)
        return self._blocked(issue, Outcome("blocked", f"low disk space, {shortage}"))

    def _fail(self, issue: Issue, reason: str) -> Verdict:
        if held := self._no_room(issue, reason):
            return held
        self._fenced(lambda: self.host.comment(issue.number, f"I gave up on this issue: {reason}"))
        self._tell_companions("failed; see there. A comment here starts the work again.")
        self._release("worker:failed", "failed")
        return Verdict("failed", detail=reason)

    def _checkpoint(self, step: str | None = None) -> None:
        """Stop at a checkpoint for repository removal or ``worker:skip`` (F1.4, F2.7)."""
        self._check_cancelled()
        issue = self._issue.number
        if SKIP_LABEL in self._issue.labels or SKIP_LABEL in self.host.issue(issue).labels:
            self._let_go(self._companions)
            self.host.set_worker_label(issue, None)
            self._handle = self.coordinator.release(self._handle, step="skipped")
            raise _Stop(Verdict("skipped", detail="labelled worker:skip"))
        skipped = [n for n in self._companions if SKIP_LABEL in self.host.issue(n).labels]
        if skipped:
            self._let_go(skipped, step="skipped")
            bundle = self._handle.claim.bundle
            if bundle is not None and bundle.agreed:
                # The next run starts by taking its commits out.
                self._release("worker:queued", "stopped", consumed=False)
                listed = ", ".join(f"#{number}" for number in skipped)
                raise _Stop(Verdict("stopped", detail=f"{listed} labelled worker:skip"))
        if step is not None:
            self._progress(step)

    def _fenced(self, write: Callable[[], object]) -> None:
        self._checkpoint()
        self._handle = self.coordinator.fence(self._handle)
        write()
