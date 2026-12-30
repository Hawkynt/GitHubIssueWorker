"""One watched repository on GitHub, as the issue run needs it."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from github_issue_worker.domain.conflict import OpenPull
from github_issue_worker.domain.issue import Comment, Issue
from github_issue_worker.domain.pull_request import ReviewActivity

WORKER_LABELS = {
    "worker:queued": ("ededed", "Waiting for an idle worker"),
    "worker:working": ("1d76db", "A worker is on it"),
    "worker:paused": ("fbca04", "Paused until the agent's usage limit resets"),
    "worker:needs-input": ("d93f0b", "A question is in the issue"),
    "worker:awaiting-review": ("5319e7", "The pull request waits for a review or required checks"),
    "worker:train": ("bfd4f2", "The pull request is with the merge train"),
    "worker:failed": ("b60205", "The worker gave up; the last comment says why"),
    "worker:split": ("0e8a16", "Split into sub-issues; closed once every one is completed"),
    "worker:unserved": ("c5def5", "No worker can serve this issue's routing labels"),
    "worker:skip": ("000000", "Never worked by the issue worker"),
}

CREATED_LABEL_COLOR = "ededed"
"""The neutral colour a triage-created label gets; the specification fixes no colour for them."""


class RepositorySuspended(Exception):
    """Repository work must wait for push access to be confirmed again (F1.5)."""


@dataclass(frozen=True, slots=True)
class RepositoryInfo:
    default_branch: str
    can_push: bool
    merge_methods: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PullRequest:
    number: int
    head_sha: str
    url: str
    mergeable_state: str
    """GitHub's view: clean, unstable, blocked, behind, dirty, unknown, ..."""
    merged: bool = False
    title: str = ""
    state: str = "open"
    """``open`` or ``closed``; a merged pull request is closed."""
    head_ref: str = ""
    head_repository: str = ""
    """``owner/name`` of the branch's repository; empty when its fork was deleted."""
    base_ref: str = ""
    draft: bool = False
    maintainer_can_modify: bool = False
    author: str = ""
    body: str = ""
    labels: frozenset[str] = frozenset()
    merge_sha: str = ""
    """The commit it was merged as; empty while it is not merged."""

    def same_repository(self, repository: str) -> bool:
        """Whether its branch lives in ``repository`` itself rather than in a fork."""
        return self.head_repository.casefold() == repository.casefold()


@dataclass(frozen=True, slots=True)
class ReviewThread:
    """An unresolved review thread: where it is and what its first comment asks."""

    id: str
    path: str
    line: int | None
    author: str
    body: str
    answered: bool = False
    """Its latest comment is a manager's reply: it waits for the reviewer, not for a worker."""


@dataclass(frozen=True, slots=True)
class ReviewState:
    decision: str
    """``APPROVED``, ``CHANGES_REQUESTED``, ``REVIEW_REQUIRED``, or empty when none is required."""
    threads: tuple[ReviewThread, ...] = ()
    """Only the unresolved ones."""
    activity: tuple[ReviewActivity, ...] = ()
    """Every review, and the latest comment of each unresolved thread (F16.2)."""

    @property
    def newest(self) -> int | None:
        return max((item.id for item in self.activity), default=None)


@dataclass(frozen=True, slots=True)
class TrainStatus:
    """The merge train's verdict on a head commit: its newest ``train/full`` status."""

    state: str
    """``pending``, ``success``, ``failure`` or ``error``."""
    description: str = ""
    url: str = ""
    """The workflow run that tested the batch."""


@dataclass(frozen=True, slots=True)
class WaitingRun:
    """A workflow run GitHub holds back until someone with write access approves it."""

    id: int
    name: str
    url: str
    event: str = ""
    """What started it: ``pull_request`` is the run branch protection waits for."""
    own: bool = False
    """Its branch lives in this repository, not a fork: only people who can push started it."""


@dataclass(frozen=True, slots=True)
class Blocker:
    """Why a run cannot go on by itself, and what would unblock it."""

    reason: str
    url: str = ""
    approvals: tuple[int, ...] = ()
    """Workflow runs whose approval would unblock it."""


@dataclass(frozen=True, slots=True)
class Check:
    name: str
    status: str
    conclusion: str | None
    summary: str = ""
    annotations: tuple[str, ...] = ()
    """Failure annotations of a failed run, e.g. why GitHub never started the job."""
    id: int = 0
    """The check run's id; for GitHub Actions also the job's, whose log it names (F16.5)."""


class RepositoryHost(Protocol):
    repository: str

    def info(self) -> RepositoryInfo: ...
    def role(self, login: str) -> str | None: ...
    def issue(self, number: int) -> Issue: ...
    def comments(self, number: int) -> list[Comment]: ...
    def open_issues(self, *, pull_requests: bool = False) -> list[Issue]: ...
    def open_issue_count(self) -> int:
        """How many issues are open, without pull requests and ``worker:skip`` (F3.10)."""
        ...

    def label_names(self) -> set[str]: ...
    def ensure_worker_labels(self) -> None: ...
    def set_worker_label(self, issue: int, label: str | None) -> None: ...
    def add_labels(self, issue: int, labels: list[str]) -> None: ...
    def create_label(self, name: str) -> None: ...
    def comment(self, issue: int, body: str) -> None: ...
    def find_pull_request(self, branch: str) -> PullRequest | None: ...
    def create_pull_request(self, branch: str, base: str, title: str, body: str) -> PullRequest: ...
    def pull_request(self, number: int) -> PullRequest: ...
    def open_pulls(self) -> list[OpenPull]:
        """Every open pull request, oldest first: whether it conflicts and what it changes."""
        ...

    def review_state(self, number: int) -> ReviewState: ...
    def checks(self, sha: str) -> list[Check]: ...
    def reply_to_thread(self, thread: str, body: str) -> None:
        """Answer a review thread, with the marker that makes it the manager's own (F16.8)."""
        ...

    def resolve_thread(self, thread: str) -> None: ...
    def request_reviewers(self, number: int, reviewers: tuple[str, ...]) -> None:
        """Ask ``reviewers`` to review the pull request again (F16.8)."""
        ...

    def job_log(self, job: int) -> str:
        """A GitHub Actions job's log; empty when the check is no Actions job (F16.5)."""
        ...

    def merge(self, number: int, method: str, sha: str, title: str = "", message: str = "") -> str:
        """Merge at the expected head; ``title`` and ``message`` become the squash commit's."""
        ...

    def delete_branch(self, branch: str) -> None: ...
    def branches(self, prefix: str) -> list[str]:
        """Names of the remote branches that start with ``prefix``."""
        ...

    def waiting_for_approval(self, sha: str) -> list[WaitingRun]:
        """Workflow runs for ``sha`` held back until someone approves them."""
        ...

    def approve_run(self, run: int) -> None: ...

    def pull_requests_for(self, branch: str) -> list[PullRequest]:
        """Every pull request, open or closed, whose head is ``branch``."""
        ...

    def has_merge_train(self) -> bool:
        """Whether the default branch has a merge train's workflow (F7.9)."""
        ...

    def labelled(self, label: str) -> list[Issue]:
        """Every issue and pull request with ``label``, open or closed."""
        ...

    def train_batch(self) -> frozenset[int]:
        """The pull requests the running batch of the merge train contains (F7.10)."""
        ...

    def train_status(self, sha: str) -> TrainStatus | None: ...
    def failed_jobs(self, run_url: str) -> list[Check]:
        """The failed jobs of the workflow run behind ``run_url``; empty when it is none."""
        ...

    def behind(self, base: str, sha: str) -> bool:
        """Whether ``base`` has commits ``sha`` lacks."""
        ...

    def retarget(self, number: int, base: str) -> None:
        """Let the pull request go into ``base`` instead (F7.11)."""
        ...

    def set_body(self, number: int, body: str) -> None:
        """Replace the pull request's description."""
        ...

    def close_issue(self, issue: int) -> None: ...
    def create_sub_issue(self, parent: int, title: str, body: str, labels: list[str]) -> int:
        """Open an issue and attach it to ``parent`` as a sub-issue; returns its number."""
        ...

    def sub_issues(self, parent: int) -> list[Issue]: ...
    def linked_branches(self, issue: int) -> list[str]:
        """Names of the branches in the issue's *Development* panel (F5.3)."""
        ...

    def link_branch(self, issue: int, branch: str, oid: str) -> None:
        """Create ``branch`` at ``oid`` as a branch linked to the issue (``createLinkedBranch``)."""
        ...
