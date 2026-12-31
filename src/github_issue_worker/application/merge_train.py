"""What becomes of a pull request the merge train has (F7.9 to F7.12)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace

from github_issue_worker.application.coordinator import ClaimHandle, Coordinator
from github_issue_worker.domain.claim import RunEntry
from github_issue_worker.domain.commit_message import change_lines
from github_issue_worker.domain.issue import Issue
from github_issue_worker.domain.merge_train import REBASE_LABEL, AtTrain, Trouble, credited, trouble
from github_issue_worker.ports.clock import Clock
from github_issue_worker.ports.repository import Check, PullRequest, RepositoryHost, TrainStatus


@dataclass(frozen=True, slots=True)
class Diagnosis:
    trouble: Trouble | None
    checks: tuple[Check, ...] = ()
    """The newest run of each check of the head."""
    status: TrainStatus | None = None


def diagnose(host: RepositoryHost, pull: PullRequest) -> Diagnosis:
    """Whether an open pull request can go on by itself, from what GitHub says about its head."""
    marked = REBASE_LABEL in pull.labels and pull.mergeable_state != "dirty"
    newest: dict[str, Check] = {}
    for check in host.checks(pull.head_sha):
        if check.name not in newest or check.id >= newest[check.name].id:
            newest[check.name] = check
    checks = tuple(newest.values())
    status = host.train_status(pull.head_sha)
    found = trouble(
        AtTrain(
            pull.mergeable_state,
            marked and host.behind(pull.base_ref, pull.head_sha),
            tuple(check.conclusion for check in checks),
            status.state if status else "",
        )
    )
    return Diagnosis(found, checks, status)


def base_has_landed(host: RepositoryHost, pull: PullRequest) -> bool:
    """Whether the branch a stacked pull request goes into was itself merged (F7.11)."""
    below = host.pull_requests_for(pull.base_ref)
    return any(p.merged for p in below) and not any(p.state == "open" for p in below)


def pull_of(host: RepositoryHost, issue: Issue, branch: str) -> PullRequest | None:
    """The pull request handed over for ``issue``: itself, or the newest one of its branch."""
    if issue.is_pull_request:
        return host.pull_request(issue.number)
    pulls = host.pull_requests_for(branch)
    if not pulls:
        return None
    return host.pull_request(max(pulls, key=lambda p: (p.state == "open", p.number)).number)


def _changes(pull: PullRequest) -> str:
    """The change lines the manager opened the pull request with, without its scenarios."""
    lines = pull.body.replace("\r\n", "\n").split("\nScenarios:\n", 1)[0]
    return "\n".join(change_lines(lines))


def finish_companion(
    host: RepositoryHost,
    coordinator: Coordinator,
    handle: ClaimHandle,
    said: str,
    text: str,
    consumed: int | None,
) -> None:
    """Close an issue that was merged with the one leading its bundle (F4.8). Every step may be
    repeated; ``said`` is how an earlier attempt's comment is recognised."""
    number = handle.claim.issue
    if host.issue(number).state != "closed":
        host.close_issue(number)
    if not any(c.is_own_output and said in c.body for c in host.comments(number)):
        host.comment(number, text)
    host.set_worker_label(number, None)
    coordinator.complete(handle, consumed=consumed)


def finish(
    host: RepositoryHost,
    coordinator: Coordinator,
    clock: Clock,
    handle: ClaimHandle,
    issue: Issue,
    pull: PullRequest,
    clean: Callable[[], None],
) -> dict[int, RunEntry]:
    """Everything a merge by the manager itself does after it, for one the train made (F7.12).
    Every step may be repeated: a crash before the last one leaves the claim at the train. Returns
    the run the merge is credited to, for each issue it closed."""
    now, merged = clock.now(), {}
    if not issue.is_pull_request:
        said = f"Merged in {pull.url}"
        text = f"{said} ({pull.merge_sha or 'by the merge train'}).\n\n{_changes(pull)}".strip()
        for companion in coordinator.companions(handle.claim).values():
            companion = coordinator.follow(companion, handle.claim)
            runs, run = credited(companion.claim.runs, now)
            companion = replace(companion, claim=companion.claim.replace(runs=runs))
            consumed = handle.claim.consumed_through.comment
            finish_companion(host, coordinator, companion, said, text, consumed)
            if run is not None:
                merged[companion.claim.issue] = run
        host.delete_branch(handle.claim.branch)
        if host.issue(issue.number).state != "closed":
            host.close_issue(issue.number)
        if not any(c.is_own_output and said in c.body for c in host.comments(issue.number)):
            host.comment(issue.number, text)
    clean()
    runs, run = credited(handle.claim.runs, now)
    handle = coordinator.fence(handle)
    coordinator.complete(replace(handle, claim=handle.claim.replace(runs=runs, repairs=0)))
    host.set_worker_label(issue.number, None)
    if run is not None:
        merged[issue.number] = run
    return merged
