"""In-memory host, workspace and agent for issue-run tests."""

from __future__ import annotations

import itertools
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path

from github_issue_worker.adapters.workspace import CommitInfo, PushRejected
from github_issue_worker.domain.conflict import OpenPull
from github_issue_worker.domain.issue import Actor, Comment, Issue
from github_issue_worker.ports.agents import JOURNAL_FILE, AgentRun, RunReport
from github_issue_worker.ports.repository import (
    Check,
    PullRequest,
    RepositoryInfo,
    ReviewState,
    TrainStatus,
    WaitingRun,
)

NOW = datetime(2026, 10, 30, 12, 0, tzinfo=UTC)


@dataclass
class FakeHost:
    repository: str = "Hawkynt/ShiftDiff"
    issues: dict[int, Issue] = field(default_factory=dict)
    issue_comments: list[Comment] = field(default_factory=list)
    repo_labels: set[str] = field(default_factory=lambda: {"bug", "enhancement"})
    worker_label: dict[int, str | None] = field(default_factory=dict)
    added_labels: dict[int, list[str]] = field(default_factory=dict)
    created_labels: list[str] = field(default_factory=list)
    posted: list[tuple[int, str]] = field(default_factory=list)
    pulls: dict[int, PullRequest] = field(default_factory=dict)
    reviews: dict[int, ReviewState] = field(default_factory=dict)
    listing: list[OpenPull] = field(default_factory=list)
    """The open pull requests as ``open_pulls`` lists them."""
    listed: int = 0
    job_logs: dict[int, str] = field(default_factory=dict)
    thread_replies: list[tuple[str, str]] = field(default_factory=list)
    resolved_threads: list[str] = field(default_factory=list)
    review_requests: list[tuple[int, tuple[str, ...]]] = field(default_factory=list)
    pull_bodies: dict[int, tuple[str, str]] = field(default_factory=dict)
    states: list[str] = field(default_factory=lambda: ["clean"])
    """mergeable_state returned by successive pull_request() calls; the last one repeats."""
    check_results: list[list[Check]] = field(default_factory=lambda: [[]])
    merged: list[tuple[int, str, str]] = field(default_factory=list)
    merge_messages: list[tuple[str, str]] = field(default_factory=list)
    deleted_branches: list[str] = field(default_factory=list)
    closed: list[int] = field(default_factory=list)
    head_of: dict[str, str] = field(default_factory=dict)
    children: dict[int, list[int]] = field(default_factory=dict)
    remote_branches: list[str] = field(default_factory=list)
    branch_pulls: dict[str, list[PullRequest]] = field(default_factory=dict)
    approvals: list[list[WaitingRun]] = field(default_factory=lambda: [[]])
    """Runs waiting for approval in successive calls; the last answer repeats."""
    approved: list[int] = field(default_factory=list)
    """Sub-issue numbers per parent, in the order they were attached."""
    links: dict[int, list[str]] = field(default_factory=dict)
    """The branches in each issue's Development panel."""
    open_count: int | None = None
    """What GitHub counts as open; None counts ``issues``."""
    counted: int = 0
    """How often GitHub answered that count."""
    count_errors: list[Exception] = field(default_factory=list)
    """Raised by the next counts, one each."""
    link_calls: list[tuple[int, str, str]] = field(default_factory=list)
    link_errors: list[Exception] = field(default_factory=list)
    """Raised by the next ``link_branch`` calls, one each, before anything is linked."""
    train: bool = False
    """The default branch has a merge train."""
    batches: list[frozenset[int]] = field(default_factory=lambda: [frozenset()])
    """What successive looks find in the running batch; the last answer repeats."""
    train_statuses: dict[str, TrainStatus] = field(default_factory=dict)
    run_jobs: dict[str, list[Check]] = field(default_factory=dict)
    checks_of: dict[str, list[Check]] = field(default_factory=dict)
    """Checks by head commit; a head without an entry has those of ``check_results``."""
    outdated: set[str] = field(default_factory=set)
    """Heads whose base has commits they lack."""
    retargeted: list[tuple[int, str]] = field(default_factory=list)
    link_listener: Callable[[str, str], None] | None = None
    """Told the branch and commit ``createLinkedBranch`` created on the remote."""

    def info(self) -> RepositoryInfo:
        return RepositoryInfo("main", True, ("squash", "merge"))

    def role(self, login: str) -> str | None:
        return "admin"

    def issue(self, number: int) -> Issue:
        issue = self.issues[number]
        if number in self.closed:
            return replace(issue, state="closed", state_reason="completed")
        return issue

    def open_issues(self, *, pull_requests: bool = False) -> list[Issue]:
        return [
            issue
            for number, issue in self.issues.items()
            if number not in self.closed and (pull_requests or not issue.is_pull_request)
        ]

    def open_issue_count(self) -> int:
        if self.count_errors:
            raise self.count_errors.pop(0)
        self.counted += 1
        if self.open_count is not None:
            return self.open_count
        return sum("worker:skip" not in issue.labels for issue in self.open_issues())

    def comments(self, number: int) -> list[Comment]:
        return [comment for comment in self.issue_comments if comment.issue == number]

    def label_names(self) -> set[str]:
        return set(self.repo_labels)

    def ensure_worker_labels(self) -> None:
        pass

    def set_worker_label(self, issue: int, label: str | None) -> None:
        self.worker_label[issue] = label

    def add_labels(self, issue: int, labels: list[str]) -> None:
        self.added_labels.setdefault(issue, []).extend(labels)

    def create_label(self, name: str) -> None:
        self.created_labels.append(name)
        self.repo_labels.add(name)

    def comment(self, issue: int, body: str) -> None:
        self.posted.append((issue, body))

    def find_pull_request(self, branch: str) -> PullRequest | None:
        for pull in self.pulls.values():
            if (
                pull.state == "open"
                and pull.number in self.pull_bodies
                and self.pull_bodies[pull.number][0] == branch
            ):
                return self.pull_request(pull.number)
        return None

    def create_pull_request(self, branch: str, base: str, title: str, body: str) -> PullRequest:
        number = len(self.pulls) + 100
        self.pulls[number] = PullRequest(
            number,
            self.head_of[branch],
            f"https://x/pull/{number}",
            "unknown",
            title=title,
            body=body,
        )
        self.pull_bodies[number] = (branch, f"{title}\n{body}")
        return self.pulls[number]

    def pull_request(self, number: int) -> PullRequest:
        state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        branch = self.pull_bodies[number][0]
        return replace(self.pulls[number], mergeable_state=state, head_sha=self.head_of[branch])

    def open_pulls(self) -> list[OpenPull]:
        self.listed += 1
        return list(self.listing)

    def review_state(self, number: int) -> ReviewState:
        return self.reviews.get(number, ReviewState(""))

    def reply_to_thread(self, thread: str, body: str) -> None:
        self.thread_replies.append((thread, body))

    def resolve_thread(self, thread: str) -> None:
        self.resolved_threads.append(thread)

    def request_reviewers(self, number: int, reviewers: tuple[str, ...]) -> None:
        self.review_requests.append((number, reviewers))

    def job_log(self, job: int) -> str:
        return self.job_logs.get(job, "")

    def checks(self, sha: str) -> list[Check]:
        if sha in self.checks_of:
            return self.checks_of[sha]
        return self.check_results.pop(0) if len(self.check_results) > 1 else self.check_results[0]

    def merge(self, number: int, method: str, sha: str, title: str = "", message: str = "") -> str:
        self.merged.append((number, method, sha))
        self.merge_messages.append((title, message))
        return "merge-sha"

    def delete_branch(self, branch: str) -> None:
        self.deleted_branches.append(branch)
        if branch in self.remote_branches:
            self.remote_branches.remove(branch)

    def waiting_for_approval(self, sha: str) -> list[WaitingRun]:
        return self.approvals.pop(0) if len(self.approvals) > 1 else self.approvals[0]

    def approve_run(self, run: int) -> None:
        self.approved.append(run)

    def branches(self, prefix: str) -> list[str]:
        return [branch for branch in self.remote_branches if branch.startswith(prefix)]

    def pull_requests_for(self, branch: str) -> list[PullRequest]:
        return [
            *self.branch_pulls.get(branch, []),
            *(self.pulls[n] for n, (head, _) in self.pull_bodies.items() if head == branch),
        ]

    def has_merge_train(self) -> bool:
        return self.train

    def labelled(self, label: str) -> list[Issue]:
        return [self.issue(n) for n, worn in self.worker_label.items() if worn == label]

    def train_batch(self) -> frozenset[int]:
        return self.batches.pop(0) if len(self.batches) > 1 else self.batches[0]

    def train_status(self, sha: str) -> TrainStatus | None:
        return self.train_statuses.get(sha)

    def failed_jobs(self, run_url: str) -> list[Check]:
        return self.run_jobs.get(run_url, [])

    def behind(self, base: str, sha: str) -> bool:
        return sha in self.outdated

    def retarget(self, number: int, base: str) -> None:
        self.retargeted.append((number, base))
        self.pulls[number] = replace(self.pulls[number], base_ref=base)

    def set_body(self, number: int, body: str) -> None:
        self.pulls[number] = replace(self.pulls[number], body=body)

    def close_issue(self, issue: int) -> None:
        self.closed.append(issue)

    def create_sub_issue(self, parent: int, title: str, body: str, labels: list[str]) -> int:
        number = max([*self.issues, 0]) + 1
        author = self.issues[parent].author if parent in self.issues else Actor("Hawkynt")
        self.issues[number] = Issue(
            number, title, body, "open", author, frozenset(labels), False, NOW, NOW
        )
        self.children.setdefault(parent, []).append(number)
        return number

    def sub_issues(self, parent: int) -> list[Issue]:
        return [self.issue(number) for number in self.children.get(parent, [])]

    def linked_branches(self, issue: int) -> list[str]:
        return list(self.links.get(issue, []))

    def link_branch(self, issue: int, branch: str, oid: str) -> None:
        self.link_calls.append((issue, branch, oid))
        if self.link_errors:
            raise self.link_errors.pop(0)
        self.links.setdefault(issue, []).append(branch)
        if branch not in self.remote_branches:
            self.remote_branches.append(branch)
        if self.link_listener:
            self.link_listener(branch, oid)


@dataclass
class FakeWorkspace:
    root: Path
    trees: dict[int, list[CommitInfo]] = field(default_factory=dict)
    remote: dict[str, str] = field(default_factory=dict)
    pushes: list[tuple[str, str | None]] = field(default_factory=list)
    removed: list[int] = field(default_factory=list)
    local: dict[int, str] = field(default_factory=dict)
    """Worktrees on this machine: issue to branch."""
    rebase_ok: bool = True
    taken_up: list[str] = field(default_factory=list)
    merged_in: list[str] = field(default_factory=list)
    ff_pushes: list[str] = field(default_factory=list)
    ff_targets: list[str] = field(default_factory=list)
    """``owner/name:branch`` of every fast-forward push."""
    forks: list[int] = field(default_factory=list)
    """Pull requests checked out from a fork's pull head."""
    shas: itertools.count[int] = field(default_factory=lambda: itertools.count(1))
    head_listener: Callable[[str, str], None] | None = None
    touched: dict[str, frozenset[str]] = field(default_factory=dict)
    """The files each commit changes, by its sha; one without an entry changes ``shared.py``."""
    inseparable: set[int] = field(default_factory=set)
    """Issues whose commits do not apply without the others."""
    cloned: set[str] | None = None
    """Repositories with a local clone; ``None`` means every one."""

    def has_clone(self, repository: str) -> bool:
        return self.cloned is None or repository in self.cloned

    def worktree(
        self, repository: str, issue: int, branch: str, base: str, resume: bool = True
    ) -> Path:
        path = self.root / str(issue)
        path.mkdir(parents=True, exist_ok=True)
        self.trees.setdefault(issue, [])
        return path

    def fork_worktree(self, repository: str, issue: int, base: str) -> Path:
        self.forks.append(issue)
        return self.worktree(repository, issue, f"pull/{issue}", base)

    def change(self, worktree: Path, base: str, limit: int = 20_000) -> str:
        return f" upload.py | 3 ++-\n\n+retry = 3 (against {base})"

    def checkpoint(self, repository: str, issue: int, branch: str, base: str) -> str:
        return f"checkpoint-{issue}"

    def add_commit(self, issue: int, message: str, *files: str) -> None:
        sha = f"c{next(self.shas)}"
        self.trees[issue].append(CommitInfo(sha, message))
        if files:
            self.touched[sha] = frozenset(files)

    def files(self, worktree: Path, sha: str) -> frozenset[str]:
        return self.touched.get(sha, frozenset({"shared.py"}))

    def cut(
        self,
        repository: str,
        source: Path,
        issue: int,
        branch: str,
        base: str,
        commits: Sequence[str],
    ) -> Path | None:
        if issue in self.inseparable:
            return None
        path = self.worktree(repository, issue, branch, base)
        self.trees[issue] = [c for c in self.trees[int(source.name)] if c.sha in commits]
        self.local[issue] = branch
        return path

    def retain(self, worktree: Path, base: str, commits: Sequence[str]) -> bool:
        tree = self.trees[int(worktree.name)]
        tree[:] = [commit for commit in tree if commit.sha in commits]
        return True

    def commits(self, worktree: Path, base: str) -> list[CommitInfo]:
        return list(self.trees[int(worktree.name)])

    def head(self, worktree: Path) -> str:
        commits = self.trees[int(worktree.name)]
        return commits[-1].sha if commits else "base"

    def fork_point(self, worktree: Path, base: str) -> str:
        return "base"

    def take_up(self, worktree: Path, branch: str) -> None:
        self.taken_up.append(branch)

    def rebase(self, worktree: Path, base: str) -> bool:
        return self.rebase_ok

    def merge_in(self, worktree: Path, base: str, message: str) -> bool:
        if self.rebase_ok:
            self.merged_in.append(base)
            self.add_commit(int(worktree.name), message)
        return self.rebase_ok

    def commits_since(self, worktree: Path, revision: str) -> list[CommitInfo]:
        tree = self.trees[int(worktree.name)]
        shas = [commit.sha for commit in tree]
        return tree[shas.index(revision) + 1 :] if revision in shas else list(tree)

    def push_fast_forward(self, repository: str, worktree: Path, branch: str) -> str:
        head = self.head(worktree)
        self.ff_pushes.append(branch)
        self.ff_targets.append(f"{repository}:{branch}")
        self.remote[branch] = head
        if self.head_listener:
            self.head_listener(branch, head)
        return head

    def push(self, repository: str, worktree: Path, branch: str, expected: str | None) -> str:
        if self.remote.get(branch) != expected:
            raise PushRejected(branch)
        head = self.head(worktree)
        self.remote[branch] = head
        self.pushes.append((branch, expected))
        if self.head_listener:
            self.head_listener(branch, head)
        return head

    def remote_head(self, repository: str, branch: str) -> str | None:
        return self.remote.get(branch)

    def remove(self, repository: str, issue: int, branch: str) -> None:
        self.removed.append(issue)
        self.local.pop(issue, None)

    def journal(self, worktree: Path) -> str | None:
        path = worktree / JOURNAL_FILE
        return path.read_text(encoding="utf-8") if path.exists() else None

    def worktrees(self, repository: str) -> dict[int, str]:
        return dict(self.local)


@dataclass
class ScriptedAgent:
    """Each call runs the next step: it may change the workspace, and returns the report."""

    steps: list[Callable[[AgentRun], RunReport]]
    runs: list[AgentRun] = field(default_factory=list)

    def __call__(self, run: AgentRun) -> RunReport:
        self.runs.append(run)
        return self.steps.pop(0)(run)
