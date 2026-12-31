"""The manager loop: poll, decide, claim, hand issues to idle workers (F2.7, F3, F11.8, F13).

Each worker slot holds at most one claim, and claims only when it is idle, eligible for the issue,
its account is not limited and below its concurrency cap, so nothing is reserved by a worker that
cannot start it. A configured worker runs as several slots, its instances, when its account allows
several runs at once. A worker
whose run was paused by a usage limit keeps its issue and continues it once the reset has passed.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable, MutableMapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Literal, Protocol

from github_issue_worker.application.coordinator import ClaimHandle, ClaimLost, Coordinator
from github_issue_worker.application.history import RunRecord
from github_issue_worker.application.issue_run import Verdict
from github_issue_worker.application.merge_train import (
    base_has_landed,
    diagnose,
    finish,
    pull_of,
)
from github_issue_worker.application.poller import PollResult, PollState
from github_issue_worker.domain.area import Area, areas_of
from github_issue_worker.domain.backlog import BacklogFilter
from github_issue_worker.domain.bundle import Bundle, candidates, may_join
from github_issue_worker.domain.claim import (
    Claim,
    ClaimState,
    Holder,
    RunEntry,
    takeover_evidence,
)
from github_issue_worker.domain.conflict import OpenPull, below, repair_order, wants_repair
from github_issue_worker.domain.issue import Actor, Comment, Issue, branch_name
from github_issue_worker.domain.merge_train import HANDED_OVER, TRAIN_LABEL, TRAIN_STEP
from github_issue_worker.domain.model_name import display_model
from github_issue_worker.domain.pull_request import (
    PullRequestFacts,
    ReviewFacts,
    eligibility,
    fresh_reviews,
    wake,
    wanted_work,
)
from github_issue_worker.domain.queue import (
    FleetOrder,
    QueuePlace,
    Waiting,
    in_order,
    queue_key,
    queue_rank,
    reason,
)
from github_issue_worker.domain.split import (
    SPLIT_LABEL,
    merged_pull,
    parent_of,
    split_finished,
    split_summary,
)
from github_issue_worker.domain.trust import is_trusted
from github_issue_worker.domain.work import (
    OPT_IN_LABEL,
    SHIPPED_STEP,
    SKIP_LABEL,
    WAIT_STEP,
    WAITING_STEPS,
    RunKind,
    WorkContext,
    new_input,
    pending_run,
)
from github_issue_worker.ports.claims import ClaimStore, ClaimStoreError
from github_issue_worker.ports.clock import Clock
from github_issue_worker.ports.github import GhUnavailable, GitHubError, RateLimited
from github_issue_worker.ports.presence import PresenceStore
from github_issue_worker.ports.repository import (
    Blocker,
    PullRequest,
    RepositoryHost,
    RepositorySuspended,
)

log = logging.getLogger(__name__)


def transient(error: BaseException) -> bool:
    """GitHub or the network failed for a while, not the manager: the next poll tries again."""
    if isinstance(error, RateLimited):
        return False
    if isinstance(error, GitHubError):
        return error.status >= 500
    return isinstance(error, (GhUnavailable, ClaimStoreError))


def first_line(error: BaseException) -> str:
    return (str(error).strip().splitlines() or [type(error).__name__])[0]


class Limits(Protocol):
    def limited_until(self, account: str) -> datetime | None: ...
    def set_limited(self, account: str, until: datetime | None) -> None: ...


MANAGER_BRANCH_PREFIX = "issue/"
"""The manager's own branches; their pull requests are worked through their issue."""
UNSERVED_LABEL = "worker:unserved"
NEEDS_REPAIR = frozenset({"conflict", "checks-failed", "changes-requested", "review-threads"})
"""What a pull request asks for that makes it more urgent than an issue (F3.10)."""

PULLS_EVERY = timedelta(minutes=10)
"""How often the open pull requests are looked at when no event asks for it: a push to the base
is none, and may put any of them in conflict (F16.11)."""

BACKLOG_SINCE = datetime.min.replace(tzinfo=UTC)
"""An issue taken up from the backlog counts as new, however old it is (F2.5)."""


@dataclass
class WorkerSlot:
    name: str
    """The worker's name; each configured worker is one slot that runs one issue at a time."""
    agent: str
    account: str
    priority: int = 100
    tags: frozenset[str] = frozenset()
    model: str | None = None
    available: bool = True
    observed_model: str | None = None
    """The model the worker's last run reported, which may differ from the configured one."""
    version: str = ""
    """What the installation answered ``--version`` with (F15.9); empty when not asked."""
    reason: str = ""
    busy: bool = False
    current: tuple[str, int] | None = None
    enabled: bool = True
    """False while paused from the UI: the worker finishes nothing new and claims nothing."""
    merge_conflict: bool = False
    step: str | None = None
    issue_title: str | None = None
    started_at: datetime | None = None
    branch: str | None = None
    log_path: Path | None = None
    """Where the current (or last) agent run of this worker writes its output."""
    worker: str = ""
    """The configured worker this slot runs; empty means the slot's own name."""
    blocker: Blocker | None = None
    """What the current run waits on that only a person can do, such as approving CI."""
    worked: bool | None = None
    """Actual activity in this issue run; False while an observable invocation is only probing."""
    models: list[str] = field(default_factory=list)
    cost_usd: float | None = None
    """What the agent said the current run cost so far."""
    auth_error: str | None = None
    """An installation needing sign-in keeps its issues and takes no new work."""
    login_ends: datetime | None = None
    """When the installation's login ends, once that is within a week (F12.14)."""

    @property
    def group(self) -> str:
        return self.worker or self.name


@dataclass
class RepositoryWatch:
    name: str
    host: RepositoryHost
    coordinator: Coordinator
    store: ClaimStore
    mode: Literal["all", "labeled"] = "all"
    process_backlog: bool = False
    presence: PresenceStore | None = None
    """Where the managers of this repository show themselves to each other (F11.10)."""
    backlog: BacklogFilter = field(default_factory=BacklogFilter)
    """Which of the backlog's issues are taken up, and how many at once (F2.9)."""
    issues: bool = True
    """False: issue events are ignored, nothing is labelled or claimed; held work finishes."""
    pull_requests: bool = False
    """Work open pull requests the manager did not open (F16)."""
    stopping: threading.Event = field(default_factory=threading.Event)
    settings: object = None
    """Whatever the run factory needs for this repository (merge method, commands, ...)."""
    suspension_reason: str = ""
    """Empty while enabled; a denial or a failed access query blocks further work."""
    max_active_issues_per_repository: int = 4
    priority: int = 1
    """This repository's share of the workers while several repositories wait for one (F3.9):
    priority 2 gets twice the running issues of priority 1."""

    merge_train: bool = False
    """``mergeMethod`` is ``train`` or ``auto``: pull requests may wait at a merge train (F7.9)."""
    max_bundle: int = 1
    """How many issues one run may work together (F4.8); 1: each on its own."""
    base_branch: str | None = None
    """The configured base; a pull request into it is not stacked, whatever was merged from it."""
    areas: tuple[Area, ...] = ()
    """Labels that bring a preferred worker, a limit and instructions of their own (F3.12)."""

    def require_access(self) -> None:
        """Stop a running job before its next outward write, keeping its checkpoint."""
        if self.suspension_reason:
            raise RepositorySuspended(f"{self.name}: {self.suspension_reason}")


RunIssue = Callable[
    [RepositoryWatch, WorkerSlot, ClaimHandle, Issue, tuple[Comment, ...], RunKind], Verdict
]
Poll = Callable[[str, PollState], tuple[PollResult, PollState]]


@dataclass(frozen=True, slots=True)
class _Offer:
    """A waiting item of this pass and what starting it takes (F3.10)."""

    watch: RepositoryWatch
    item: Waiting
    eligible: tuple[WorkerSlot, ...]
    since: datetime
    """From when on the repository's issues count as new, for looking at it once more."""
    label: bool = True
    """False at the merge train, where the item is found again by the label it has (F7.9)."""


def _by_urgency(offers: list[_Offer], now: datetime) -> list[_Offer]:
    offer_of = {(offer.item.repository, offer.item.issue.number): offer for offer in offers}
    items = in_order((offer.item for offer in offers), now)
    return [offer_of[(item.repository, item.issue.number)] for item in items]


def _model_of(slot: WorkerSlot) -> str:
    """The model a worker runs, normalised; empty while nobody knows it yet."""
    known = slot.observed_model or slot.model
    return display_model(known) if known else ""


@dataclass
class Manager:
    manager_id: str
    manager_tags: frozenset[str]
    repositories: list[RepositoryWatch]
    workers: list[WorkerSlot]
    poll: Poll
    poll_states: MutableMapping[str, PollState]
    limits: Limits
    clock: Clock
    trusted_users: tuple[str, ...]
    run_issue: RunIssue
    spawn: Callable[[Callable[[], None]], None]
    on_finished: Callable[[RunRecord], None] | None = None
    """Told about every finished run, for the long-term history the cockpit draws."""
    sweep: Callable[[RepositoryWatch, set[int], set[int]], None] | None = None
    """Removes finished branches and worktrees, given the issues held here and held anywhere."""
    sweep_every: timedelta = timedelta(hours=1)
    clean: Callable[[RepositoryWatch, int, str], None] = lambda watch, issue, branch: None
    """Removes the worktree and local branch of an issue the merge train finished (F7.12)."""
    train_every: timedelta = timedelta(minutes=5)
    """How often the pull requests at a merge train are looked at."""
    stopping: Callable[[], bool] = lambda: False
    """A graceful shutdown stops scheduling, while existing jobs keep their claims and finish."""
    drain: Callable[[], None] = lambda: None
    """Begins that shutdown; the process ends once the last job has finished (F10.11)."""
    paused: Callable[[], bool] = lambda: False
    """While paused the manager polls and shows, but claims, labels and starts nothing; what it
    saw waits until it is resumed (F10.10). A run already going finishes."""
    refresh_workers: Callable[[], None] | None = None
    refresh_repositories: Callable[[], None] | None = None
    """Follows the owners whose repositories are all watched (F1.7)."""
    disk_shortage: Callable[[], str] = lambda: ""
    """The free and the needed space while the disk has too little (F10.13), else empty."""
    clear_every: timedelta = timedelta(minutes=10)
    """How often low space brings the sweep forward."""
    low_disk: str = field(default="", init=False)
    """The shortage this pass was left with; while there is one, no run starts or continues."""
    worker_limit: Callable[[str], int | None] = lambda account: None
    """How many workers of an account may run here at once (F13.8); None for all of them."""
    refresh_accounts: Callable[[list[RepositoryWatch]], None] | None = None
    """Exchanges presence through the repositories with confirmed access, then paces (F13.11)."""
    reserve: Callable[[str], bool] = lambda account: True
    """Take one of the workers an account shares with other managers, just before a start."""
    memory_low: Callable[[], bool] = lambda: False
    """Too little memory is available for another run (F13.10); running work goes on."""
    order: FleetOrder = "weight"
    places: tuple[QueuePlace, ...] = field(default=(), init=False)
    """The queue as the last pass left it, replaced as a whole, so the UI reads it unlocked."""
    _lock: threading.RLock = field(default_factory=threading.RLock)
    _known: dict[tuple[str, int], Issue] = field(default_factory=dict)
    _pending: dict[str, set[int]] = field(default_factory=dict)
    _own: dict[tuple[str, int], str] = field(default_factory=dict)
    _labelled: dict[tuple[str, int], str] = field(default_factory=dict)
    _adopted: set[str] = field(default_factory=set)
    _untrusted_issues: set[tuple[str, int]] = field(default_factory=set)
    _untrusted_comments: set[tuple[str, int]] = field(default_factory=set)
    _swept: dict[str, datetime] = field(default_factory=dict)
    _cleared: datetime | None = field(default=None, init=False)
    """When low space last brought the sweep forward."""
    _train_seen: dict[str, datetime] = field(default_factory=dict, init=False)
    _access_checked: dict[str, tuple[RepositoryWatch, datetime]] = field(
        default_factory=dict, init=False
    )
    _initialized: set[str] = field(default_factory=set, init=False)
    _backlog_listed: dict[str, BacklogFilter] = field(default_factory=dict, init=False)
    """Repositories whose open issues were listed since the start or since backlog was switched
    on, and with which filter; listed once per filter, so a watched repository costs no more than
    its conditional polls."""
    _backlog: dict[str, set[int]] = field(default_factory=dict, init=False)
    """Per repository, the backlog issues whose turn has not come (F2.9)."""
    _taken_up: dict[str, set[int]] = field(default_factory=dict, init=False)
    """Per repository, the backlog issues whose turn came; they count as new ones."""

    _pulls: dict[str, tuple[datetime, tuple[OpenPull, ...]]] = field(
        default_factory=dict, init=False
    )
    """Per repository, its open pull requests as last listed, and when that was."""

    _jobs: dict[tuple[str, int], tuple[str, threading.Event]] = field(default_factory=dict)
    _waiting: dict[str, set[str]] = field(default_factory=dict, init=False)
    """Per repository, the workers its queued issues could have run on in its last pass (F3.9)."""
    _served: dict[str, int] = field(default_factory=dict, init=False)
    """Per repository, the serial number of the last issue it started; lower waited longer."""
    _passed: set[str] = field(default_factory=set, init=False)
    """Repositories that had a pass; one that had none yet may want work nobody has seen."""
    _turns: dict[str, list[int]] = field(default_factory=dict, init=False)
    """Per repository, everything its current pass considers, in queue order."""
    _first: dict[str, int] = field(default_factory=dict, init=False)
    """Per repository, the first item that waited in its last pass (F3.11)."""
    _offers: list[_Offer] = field(default_factory=list, init=False)
    """With ``fewest-issues``, everything that waits for a worker in this pass."""
    _joined: set[tuple[str, int]] = field(default_factory=set, init=False)
    """What was claimed along with another issue in this pass; it waits no longer (F4.8)."""
    _full: set[str] = field(default_factory=set, init=False)
    """Repositories found at their limit of active issues in this pass."""
    _full_areas: set[tuple[str, Area]] = field(default_factory=set, init=False)
    """Areas found at their limit in this pass, so a long queue in one costs a single look at the
    claims (F3.12)."""
    _open_counts: dict[str, int] = field(default_factory=dict, init=False)
    _counted: set[str] = field(default_factory=set, init=False)
    """Repositories whose open-issue count still holds: no issue changed since."""
    _recount: set[str] = field(default_factory=set, init=False)
    """Repositories GitHub did not count in the last pass: asked again in the next."""
    _serial: int = field(default=0, init=False)
    _rotation: int = field(default=0, init=False)

    def stop_repository(self, watch: RepositoryWatch) -> list[tuple[str, threading.Event]]:
        """Stop scheduling; the caller drains these jobs before checkpointing or releasing."""
        with self._lock:
            watch.stopping.set()
            return [job for (repo, _), job in self._jobs.items() if repo == watch.name]

    def forget_repository(self, watch: RepositoryWatch) -> None:
        with self._lock:
            if watch in self.repositories:
                self.repositories.remove(watch)
            self._adopted.discard(watch.name)
            for key in list(self._own):
                if key[0] == watch.name:
                    del self._own[key]
            self._forget_backlog(watch)

    # --- the loop ------------------------------------------------------------------------------

    def start(self) -> None:
        """Check every watch before startup writes, including ``watch --once`` (F1.5)."""
        if self.refresh_workers is not None:
            self.refresh_workers()
        for watch in self.repositories:
            try:
                self.prepare(watch)
            except Exception:
                log.exception("%s: repository startup failed", watch.name)

    def prepare(self, watch: RepositoryWatch) -> bool:
        """Check access on first use and hourly, even when suspended or idle."""
        now = self.clock.now()
        checked = self._access_checked.get(watch.name)
        last = checked[1] if checked is not None and checked[0] is watch else None
        if last is None:
            self._initialized.discard(watch.name)
        if last is None or now - last >= timedelta(hours=1):
            try:
                allowed = watch.host.info().can_push
            except Exception:
                watch.suspension_reason = "push-access check failed"
                log.exception("%s: push-access check failed; processing suspended", watch.name)
                return False
            self._access_checked[watch.name] = (watch, self.clock.now())
            if not allowed:
                reason = "lost push access"
                if watch.suspension_reason != reason:
                    log.warning("%s: suspended: %s", watch.name, reason)
                watch.suspension_reason = reason
            else:
                if watch.suspension_reason:
                    log.info("%s: push access confirmed; processing resumed", watch.name)
                watch.suspension_reason = ""
        if watch.suspension_reason:
            return False
        if watch.name not in self._initialized and not self.paused():
            watch.host.ensure_worker_labels()
            self._initialized.add(watch.name)
        return True

    def _accessible(self, watch: RepositoryWatch) -> bool:
        checked = self._access_checked.get(watch.name)
        return (
            checked is not None
            and checked[0] is watch
            and not watch.suspension_reason
            and not watch.stopping.is_set()
        )

    def tick(self) -> None:
        if self.stopping():
            return
        if self.refresh_workers is not None:
            self.refresh_workers()
        if self.refresh_repositories is not None:
            self.refresh_repositories()
        watches = list(self.repositories)
        if self.refresh_accounts is not None:
            self.refresh_accounts([w for w in watches if self._accessible(w)])
        if watches:
            # Round robin: each pass starts one repository further, so none is always first.
            start = self._rotation % len(watches)
            watches = watches[start:] + watches[:start]
            self._rotation += 1
        self._make_room(watches)
        self._offers = []
        self._counted -= self._recount
        self._recount.clear()
        self._full.clear()
        self._full_areas.clear()
        self._joined.clear()
        if self.order == "fewest-issues":
            self._start_waiting(watches)
        for watch in watches:
            if self.stopping():
                return
            try:
                with self._lock:
                    if not watch.stopping.is_set():
                        self._tick(watch)
            except Exception as error:
                if transient(error):
                    log.warning(
                        "%s: poll skipped, GitHub unreachable: %s", watch.name, first_line(error)
                    )
                else:
                    log.exception("%s: poll cycle failed", watch.name)
        if self.order == "fewest-issues":
            self._hand_out()
        else:
            self._show_shares()

    def _make_room(self, watches: list[RepositoryWatch]) -> None:
        """With little space left, remove what finished issues left behind; if that is not
        enough, nothing starts until there is room again (F10.13)."""
        shortage = self.disk_shortage()
        now = self.clock.now()
        due = self._cleared is None or now - self._cleared >= self.clear_every
        if shortage and due and not self.paused():
            self._cleared = now
            for watch in watches:
                try:
                    with self._lock:
                        if not (watch.stopping.is_set() or watch.suspension_reason):
                            self._sweep_now(watch)
                except Exception:
                    log.exception("%s: clean-up for low disk space failed", watch.name)
            shortage = self.disk_shortage()
        if shortage and not self.low_disk:
            log.warning("low disk space, nothing new starts: %s", shortage)
        elif self.low_disk and not shortage:
            log.info("enough disk space again; work goes on")
        self.low_disk = shortage

    def show_presence(self) -> None:
        """While the last runs finish without further passes, the other managers still count them,
        and hear when one ends (F13.11). A failure never ends the waiting for them."""
        if self.refresh_accounts is None:
            return
        try:
            self.refresh_accounts([w for w in self.repositories if self._accessible(w)])
        except Exception:
            log.exception("presence not renewed while the last runs finish")

    def _start_waiting(self, watches: list[RepositoryWatch]) -> None:
        """Repositories new to this order start to wait at the same moment, so none is ahead."""
        now = self.clock.now()
        for watch in watches:
            state = self.poll_states.get(watch.name, PollState())
            if state.waiting_since is None:
                self.poll_states[watch.name] = replace(state, waiting_since=now)

    def _hand_out(self) -> None:
        """Give the free workers to the most urgent items of all repositories (F3.10)."""
        offers, self._offers = self._offers, []
        left: list[_Offer] = []
        while offers and not self.stopping():
            with self._lock:
                now = self.clock.now()
                free = {slot.name for slot in self._free(self.workers, now)}
                able = [
                    o
                    for o in offers
                    if any(slot.name in free for slot in o.eligible)
                    and not self._in_full_area(o.watch, o.item.issue)
                ]
                if not able:
                    break
                first = _by_urgency(able, now)[0]
                watch, number = first.watch, first.item.issue.number
                rest = [offer for offer in offers if offer.watch is not watch]
                if watch.stopping.is_set() or watch.suspension_reason:
                    offers = rest
                    continue
                same = [o for o in offers if o.watch is watch and o is not first]
                started = self._serial
                # A fresh look: another manager may have taken it since this pass began.
                deferred = self._attempt(
                    watch, number, partial(self._consider, watch, number, first.since)
                )
                if self._serial != started:
                    offers = rest + [self._renewed(offer) for offer in same]
                elif deferred or watch.name in self._full:
                    left += [first, *same]
                    offers = rest
                else:
                    if number in self._pending.get(watch.name, ()):
                        left.append(first)  # it alone failed; the others need not wait for it
                    offers = rest + same
        now = self.clock.now()
        waiting = [
            offer
            for offer in offers + left
            if (offer.watch.name, offer.item.issue.number) not in self._joined
        ]
        ordered = _by_urgency(waiting, now)
        self.places = tuple(
            QueuePlace(o.item.repository, o.item.issue.number, position, reason(o.item, now))
            for position, o in enumerate(ordered, start=1)
        )
        for offer in ordered:
            if self.stopping():
                return
            if not offer.label:
                continue
            watch, number = offer.watch, offer.item.issue.number
            with self._lock:
                if not (watch.stopping.is_set() or watch.suspension_reason):
                    self._attempt(
                        watch, number, partial(self._label, watch, number, "worker:queued")
                    )

    def _show_shares(self) -> None:
        """Say why each waiting repository's first item stands where it does (F3.11)."""
        waiting = sorted(
            (watch for watch in self.repositories if watch.name in self._first), key=self._share
        )
        self.places = tuple(
            QueuePlace(
                watch.name,
                self._first[watch.name],
                position,
                f"{running} issue{'' if running == 1 else 's'} running here, "
                f"priority {watch.priority}",
            )
            for position, watch in enumerate(waiting, start=1)
            for running in (self._running(watch),)
        )

    def _tick(self, watch: RepositoryWatch) -> None:
        # Recomputed by this pass; a repository whose pass fails waits for nobody.
        self._waiting.pop(watch.name, None)
        self._first.pop(watch.name, None)
        self._passed.add(watch.name)
        if not self.prepare(watch):
            return
        if watch.name not in self._adopted and not self.paused():
            self._adopt(watch)
        state = self.poll_states.get(watch.name, PollState())
        waiting_since = state.waiting_since
        result, state = self.poll(watch.name, state)
        state = replace(state, waiting_since=waiting_since)
        self.poll_states[watch.name] = state
        if result.issues:
            self._counted.discard(watch.name)
        # The streams advance independently; a comment-only update needs fresh issue state.
        for comment in result.comments:
            self._known.pop((watch.name, comment.issue), None)
        for issue in result.issues:
            self._known[(watch.name, issue.number)] = issue

        touched = {issue.number for issue in result.issues} | {c.issue for c in result.comments}
        pending = self._pending.setdefault(watch.name, set())
        if not watch.issues:
            touched = set()  # F16.1: only the work this manager already holds goes on
            pending &= {n for n, pull in self._conflicts(watch).items() if n == pull.number}
        if self.paused():
            pending |= touched
            return
        with self._lock:
            own = {number for (repo, number) in self._own if repo == watch.name}
        watched_since = state.watched_since or self.clock.now()
        if watch.issues and watch.process_backlog:
            self._take_up_backlog(watch, watched_since, result.issues, own)
        else:
            self._forget_backlog(watch)
        considered = (
            touched | pending | own | self._at_train(watch) | self._new_conflicts(watch, result)
        )
        turns = self._turns[watch.name] = self._in_turn(watch, considered)
        for number in turns:
            if self.stopping():
                return
            since = self._since(watch, number)
            self._attempt(
                watch,
                number,
                partial(self._consider, watch, number, since, self.order == "weight"),
            )
        if not self.stopping():
            self._housekeeping(watch)

    def _take_up_backlog(
        self,
        watch: RepositoryWatch,
        watched_since: datetime,
        changed: tuple[Issue, ...],
        own: set[int],
    ) -> None:
        """Queue the backlog issues whose turn it is (F2.5, F2.9). Issues opened after the watch
        began, and pull requests, are no backlog: they are queued without limit or filter."""
        pending = self._pending[watch.name]
        waiting = self._backlog.setdefault(watch.name, set())
        taken = self._taken_up.setdefault(watch.name, set())

        def sort_in(issue: Issue) -> None:
            number = issue.number
            wanted = (
                issue.state == "open"
                and watch.backlog.takes(issue.labels)
                and (watch.mode == "all" or OPT_IN_LABEL in issue.labels)
            )
            if not wanted:
                waiting.discard(number)
                taken.discard(number)
            elif number not in taken:
                waiting.add(number)

        for issue in changed:
            if not issue.is_pull_request and issue.created_at < watched_since:
                sort_in(issue)
        if self._backlog_listed.get(watch.name) != watch.backlog:
            for issue in watch.host.open_issues(pull_requests=watch.pull_requests):
                self._known[(watch.name, issue.number)] = issue
                if issue.is_pull_request or issue.created_at >= watched_since:
                    pending.add(issue.number)
                else:
                    sort_in(issue)
            self._backlog_listed[watch.name] = watch.backlog

        busy = pending | own
        if watch.backlog.limit is not None:
            # A bundle's other issues are in work as well (F4.8), also while the next of them waits
            # for a worker to lead the rest (F4.9).
            for number in own | (taken & pending):
                stored = watch.store.read(number)
                busy.update(stored.claim.companions if stored else ())
        taken |= waiting & busy
        waiting -= busy
        limit = watch.backlog.limit
        room = len(waiting) if limit is None else max(0, limit - len(taken & busy))
        turn = sorted(waiting, key=lambda number: self._queue_key(watch, number))[:room]
        waiting.difference_update(turn)
        taken.update(turn)
        pending.update(turn)

    def _since(self, watch: RepositoryWatch, number: int) -> datetime:
        """From when on an issue counts as new, by itself or taken along by another."""
        if self._counts_as_new(watch, number):
            return BACKLOG_SINCE
        state = self.poll_states.get(watch.name, PollState())
        return state.watched_since or self.clock.now()

    def _counts_as_new(self, watch: RepositoryWatch, number: int) -> bool:
        if number in self._taken_up.get(watch.name, ()):
            return True
        known = self._known.get((watch.name, number))
        return watch.process_backlog and known is not None and known.is_pull_request

    def _forget_backlog(self, watch: RepositoryWatch) -> None:
        self._backlog_listed.pop(watch.name, None)
        self._backlog.pop(watch.name, None)
        self._taken_up.pop(watch.name, None)

    def _attempt(self, watch: RepositoryWatch, number: int, step: Callable[[], object]) -> bool:
        """Do one step for an issue; a failure costs the other issues nothing. True when GitHub
        was unreachable, so the next poll has to try again."""
        try:
            step()
        except Exception as error:
            if transient(error):
                # Kept for the next poll, which no longer reports the event that brought it.
                self._pending.setdefault(watch.name, set()).add(number)
                log.warning(
                    "%s#%d: deferred to the next poll, GitHub unreachable: %s",
                    watch.name,
                    number,
                    first_line(error),
                )
                return True
            log.exception("%s#%d: could not be considered", watch.name, number)
        return False

    def _new_conflicts(self, watch: RepositoryWatch, result: PollResult) -> set[int]:
        """What to work on because of a conflict, when the open pull requests had to be listed
        again (F16.11): one of them changed, GitHub had not worked out all of them, or it is a
        while ago. Whatever is not taken at once is kept pending like any other work."""
        if not watch.pull_requests:
            self._pulls.pop(watch.name, None)
            return set()
        now = self.clock.now()
        if (last := self._pulls.get(watch.name)) is not None:
            listed, pulls = last
            if (
                now - listed < PULLS_EVERY
                and all(pull.conflict is not None for pull in pulls)
                and not any(item.is_pull_request for item in result.issues)
            ):
                return set()
        try:
            self._pulls[watch.name] = (now, tuple(watch.host.open_pulls()))
        except (GitHubError, GhUnavailable) as error:
            # The events of this poll are not lost to it; the next poll asks again.
            self._pulls.pop(watch.name, None)
            log.warning("%s: pull requests not listed: %s", watch.name, first_line(error))
            return set()
        return {
            number
            for number, pull in self._conflicts(watch).items()
            if watch.issues or number == pull.number
        }

    def _conflicts(self, watch: RepositoryWatch) -> dict[int, OpenPull]:
        """The conflicting pull requests, by the number each is worked under."""
        _, pulls = self._pulls.get(watch.name, (None, ()))
        return {pull.work_item: pull for pull in pulls if pull.conflict}

    def _in_turn(self, watch: RepositoryWatch, candidates: set[int]) -> list[int]:
        """The candidates in queue order; the places of conflicting pull requests among them are
        taken bottom of a stack first, then the oldest (F16.12)."""
        ordered = sorted(candidates, key=lambda n: self._queue_key(watch, n))
        conflicts = self._conflicts(watch)
        _, pulls = self._pulls.get(watch.name, (None, ()))
        repairs = iter(
            repair_order(
                [conflicts[number] for number in ordered if number in conflicts],
                pulls,
                lambda pull: self._queue_key(watch, pull.work_item)[0],
            )
        )
        return [next(repairs).work_item if n in conflicts else n for n in ordered]

    def _stacked_on_repair(self, watch: RepositoryWatch, pull: OpenPull) -> bool:
        """Whether a conflicting pull request below this one is queued or worked (F16.12)."""
        _, pulls = self._pulls.get(watch.name, (None, ()))
        for lower in below(pull, pulls):
            if not lower.conflict:
                continue
            if lower.work_item in self._pending.get(watch.name, ()):
                return True
            stored = watch.store.read(lower.work_item)
            if stored and not watch.coordinator.policy.may_claim(stored.claim, self.clock.now()):
                return True
        return False

    def _housekeeping(self, watch: RepositoryWatch) -> None:
        """Every ``sweep_every``, finished issues lose their branch and worktree (F5.5)."""
        now = self.clock.now()
        last = self._swept.get(watch.name)
        if last is None or now - last >= self.sweep_every:
            self._sweep_now(watch)

    def _sweep_now(self, watch: RepositoryWatch) -> None:
        if self.sweep is None:
            return
        self._swept[watch.name] = self.clock.now()
        claimed: set[int] = set()
        mine: set[int] = set()
        for number in watch.store.issues():
            stored = watch.store.read(number)
            if stored and stored.claim.state.holds:
                claimed.add(number)
                if stored.claim.holder.manager == self.manager_id:
                    mine.add(number)
        with self._lock:
            mine |= {number for (repo, number) in self._own if repo == watch.name}
            mine |= {s.current[1] for s in self.workers if s.current and s.current[0] == watch.name}
        try:
            self.sweep(watch, mine, claimed)
        except Exception:
            log.exception("%s: housekeeping failed", watch.name)

    def _at_train(self, watch: RepositoryWatch) -> set[int]:
        """The issues whose pull request the merge train has, every ``train_every``: found by
        their label, open or closed, so any manager finds those of all (F7.9)."""
        now = self.clock.now()
        last = self._train_seen.get(watch.name)
        if not watch.merge_train or (last is not None and now - last < self.train_every):
            return set()
        waiting = watch.host.labelled(TRAIN_LABEL)
        self._train_seen[watch.name] = now
        for item in waiting:
            self._known[(watch.name, item.number)] = item
        return {item.number for item in waiting}

    def _adopt(self, watch: RepositoryWatch) -> None:
        """Claims this manager still holds from before a restart are continued (F3.4), and issues
        that wait for a pull request (F4.7), or whose own only has to be merged (F4.10), are
        remembered."""
        for number in watch.store.issues():
            stored = watch.store.read(number)
            if (
                stored
                and stored.claim.state is ClaimState.RELEASED
                and stored.claim.step in (WAIT_STEP, SHIPPED_STEP)
            ):
                self._pending.setdefault(watch.name, set()).add(number)
            if stored and stored.claim.leader is not None:
                # Its leader takes it along; one whose leader does not know it is freed.
                self._pending.setdefault(watch.name, set()).add(number)
                continue
            if (
                stored
                and stored.claim.state.holds
                and stored.claim.holder.manager == self.manager_id
            ):
                with self._lock:
                    self._own[(watch.name, number)] = stored.claim.holder.worker
        self._adopted.add(watch.name)

    def _queue_key(self, watch: RepositoryWatch, number: int) -> tuple[int, datetime, int]:
        """Priority labels first, then the oldest pending event (F3.1, F3.7)."""
        known = self._known.get((watch.name, number))
        if known is None:
            return queue_rank(frozenset()), self.clock.now(), number
        return queue_key(known)

    def _issue(self, watch: RepositoryWatch, number: int) -> Issue:
        key = (watch.name, number)
        if key not in self._known:
            self._known[key] = watch.host.issue(number)
        return self._known[key]

    # --- one issue -----------------------------------------------------------------------------

    def _consider(
        self, watch: RepositoryWatch, number: int, since: datetime, start: bool = True
    ) -> None:
        """Continue, finish or start the issue; without ``start``, one that wants a worker is
        only offered, to be compared with those of the other repositories (F3.10)."""
        now = self.clock.now()
        issue = self._issue(watch, number)
        parent = parent_of(issue)
        if issue.state == "closed" and parent is not None:
            self._finish_split(watch, parent)
        elif SPLIT_LABEL in issue.labels:
            self._finish_split(watch, number)
            issue = self._issue(watch, number)
        stored = watch.store.read(number)
        claim = stored.claim if stored else None
        if claim and claim.state is ClaimState.DONE and issue.state == "open":
            # Reopened, or seen before whoever finished it closed it: only GitHub knows.
            self._known.pop((watch.name, number), None)
            issue = self._issue(watch, number)

        def trusted(actor: Actor) -> bool:
            return is_trusted(actor, watch.host.role(actor.login), self.trusted_users)

        issue_key = (watch.name, number)
        if not trusted(issue.author) and issue_key not in self._untrusted_issues:
            log.info(
                "%s#%d: ignored issue opened by untrusted author %s",
                watch.name,
                number,
                issue.author.login,
            )
            self._untrusted_issues.add(issue_key)

        comments = tuple(watch.host.comments(number))
        if claim and claim.companions:
            # What is said on any issue of a bundle is said to its run.
            said = [*comments, *(c for n in claim.companions for c in watch.host.comments(n))]
            comments = tuple(sorted(said, key=lambda comment: comment.id))
        for comment in comments:
            comment_key = (watch.name, comment.id)
            if (
                not comment.is_own_output
                and comment_key not in self._untrusted_comments
                and not trusted(comment.author)
            ):
                log.info(
                    "%s#%d: ignored comment %d by untrusted author %s",
                    watch.name,
                    number,
                    comment.id,
                    comment.author.login,
                )
                self._untrusted_comments.add(comment_key)
        context = WorkContext(
            issue,
            claim,
            comments,
            trusted,
            watch.mode,
            since,
            watch.coordinator.policy,
            now,
            watch.merge_train,
        )

        if stored and claim and claim.leader is not None:
            self._consider_companion(watch, ClaimHandle(stored.version, claim), context)
            return
        if (
            stored
            and claim
            and claim.companions
            and claim.step != TRAIN_STEP
            and (issue.state == "closed" or SKIP_LABEL in issue.labels)
            and watch.coordinator.policy.may_claim(claim, now)
        ):
            self._dissolve(watch, ClaimHandle(stored.version, claim))
            stored = watch.store.read(number)
            claim = stored.claim if stored else None

        if stored and claim and claim.state.holds and claim.holder.manager == self.manager_id:
            self._continue_own(watch, issue, ClaimHandle(stored.version, claim), context)
            return

        head_branch: str | None = None
        kind: RunKind | None
        at_train = (
            claim is not None
            and claim.step == TRAIN_STEP
            and watch.coordinator.policy.may_claim(claim, now)
            and SKIP_LABEL not in issue.labels
        )
        needed = repair = False
        if at_train and stored:
            pull = pull_of(watch.host, issue, stored.claim.branch)
            if pull is not None and not issue.is_pull_request:
                # The pull request is worked through its issue, so what is said there counts here.
                said = [*comments, *watch.host.comments(pull.number)]
                context = replace(context, comments=tuple(sorted(said, key=lambda c: c.id)))
            if pull is not None and pull.state != "open":
                self._left_train(watch, issue, ClaimHandle(stored.version, stored.claim), pull)
                return
            needed = pull is None or self._train_needs(watch, pull, context)
            repair = needed and pull is not None and not new_input(context)
        if at_train and claim and (needed or not issue.is_pull_request):
            if not needed or issue.state != "open":
                self._pending[watch.name].discard(number)
                return
            if issue.is_pull_request:
                head_branch, kind = claim.branch, RunKind.PULL_REQUEST
            else:
                kind = RunKind.REWORK if new_input(context) else RunKind.CONTINUATION
        elif issue.is_pull_request:
            work = self._pull_request_work(watch, issue, context, trusted)
            if work is None:
                return
            head_branch, repair = work
            kind = RunKind.PULL_REQUEST
        else:
            kind = pending_run(context)
            if kind is None and self._own_conflict(watch, context):
                kind, repair = RunKind.REWORK, True
        if kind is RunKind.CONTINUATION and claim and watch.coordinator.policy.stalled(claim, now):
            self._give_up(watch, number)
            return
        if kind is None:
            self._pending[watch.name].discard(number)
            if TRAIN_LABEL in issue.labels and claim and claim.state is ClaimState.DONE:
                watch.host.set_worker_label(number, None)  # a crash right after the merge
            if (watch.name, number) in self._labelled or (
                SKIP_LABEL in issue.labels
                and not (claim and claim.state.holds)
                and any(
                    label.startswith("worker:") and label != SKIP_LABEL for label in issue.labels
                )
            ):
                watch.host.set_worker_label(number, None)
                self._labelled.pop((watch.name, number), None)
            return

        conflict = self._conflicts(watch).get(number)
        if conflict and not new_input(context) and self._stacked_on_repair(watch, conflict):
            self._pending[watch.name].add(number)
            if not at_train:
                self._label(watch, number, "worker:queued")
            return
        if claim and self._waits_for_pull(watch, context, claim):
            self._pending[watch.name].add(number)
            self._label(watch, number, "worker:queued")
            return

        eligible = [slot for slot in self.workers if self._serves(slot, issue)]
        if not eligible:
            self._pending[watch.name].discard(number)
            if not at_train:
                self._label(watch, number, "worker:unserved")
            return

        if not start:
            self._offer(watch, context, kind, repair, eligible, label=not at_train)
            return

        if self._in_full_area(watch, issue):
            self._hold_back(watch, number, label=not at_train)
            return

        with self._lock:
            free = self._free(eligible, now)
            if not free or (self.order == "weight" and not self._turn(watch, free)):
                self._wait(watch, number, eligible, label=not at_train)
                return
            active = [
                held.claim
                for other in watch.store.issues()
                if (held := watch.store.read(other)) is not None
                and not watch.coordinator.policy.may_claim(held.claim, now)
            ]
            # A bundle counts as one.
            alone = sum(held.leader is None for held in active)
            if alone >= watch.max_active_issues_per_repository:
                self._full.add(watch.name)
                self._hold_back(watch, number, label=not at_train)
                return
            areas = areas_of(watch.areas, issue.labels)
            self._note_full_areas(watch, areas, active)
            if self._in_full_area(watch, issue):
                self._hold_back(watch, number, label=not at_train)
                return
            if self.stopping():
                return
            preferred = {area.worker for area in areas}
            by_preference = sorted(free, key=lambda one: (one.group not in preferred, one.priority))
            slot = next((s for s in by_preference if self.reserve(s.account)), None)
            if slot is None:
                self._wait(watch, number, eligible, label=not at_train)
                return
            self._serial += 1
            self._served[watch.name] = self._serial
            branch = head_branch or (claim.branch if claim else branch_name(issue))
            handle = watch.coordinator.claim(
                number, Holder(self.manager_id, slot.name), branch, model=_model_of(slot)
            )
            self._pending[watch.name].discard(number)
            if handle is None:
                return
            if conflict and not at_train:  # the train's repair rounds are counted by the run
                answered = claim is not None and claim.step == "needs-input"
                handle = watch.coordinator.begin_repair(
                    handle,
                    conflict.head_sha,
                    conflict.base_sha,
                    anew=answered or bool(new_input(context)),
                )
            comments = new_input(context)
            if kind is RunKind.FIRST:
                handle, said_there = self._gather(watch, slot, handle, context, active, free)
                comments += said_there
            self.poll_states[watch.name] = replace(
                self.poll_states.get(watch.name, PollState()), waiting_since=now
            )
            self._start(watch, slot, handle, issue, comments, kind)

    def _gather(
        self,
        watch: RepositoryWatch,
        slot: WorkerSlot,
        handle: ClaimHandle,
        context: WorkContext,
        active: list[Claim],
        free: list[WorkerSlot],
    ) -> tuple[ClaimHandle, tuple[Comment, ...]]:
        """Claim further queued issues for a run that starts on a new one (F4.8), and return what
        was said on them. Whether they fit is for the understanding run to say. ``active`` are the
        claims that were live before this run, ``free`` the workers it could have gone to."""
        leader = context.issue
        if watch.max_bundle < 2 or not may_join(leader) or handle.claim.bundle is not None:
            return handle, ()
        queued = self._pending.get(watch.name, set()) | set(self._turns.get(watch.name, ()))
        known = [self._known.get((watch.name, n)) for n in self._in_turn(watch, queued)]
        joined: list[int] = []
        said: list[Comment] = []
        entered = set(areas_of(watch.areas, leader.labels))
        try:
            for issue in candidates(leader, [item for item in known if item is not None]):
                if len(joined) + 1 >= watch.max_bundle:
                    break
                number = issue.number
                if not self._serves(slot, issue) or watch.store.read(number) is not None:
                    continue
                areas = areas_of(watch.areas, issue.labels)
                if self._preferred_elsewhere(slot, issue, areas, free):
                    continue
                further = [area for area in areas if area not in entered]
                self._note_full_areas(watch, further, active)
                if any((watch.name, area) in self._full_areas for area in further):
                    continue
                comments = tuple(watch.host.comments(number))
                there = replace(
                    context,
                    issue=issue,
                    claim=None,
                    comments=comments,
                    watched_since=self._since(watch, number),
                )
                if pending_run(there) is not RunKind.FIRST:
                    continue
                holder = handle.claim.holder
                taken = watch.coordinator.join(
                    number, leader.number, holder, branch_name(issue), model=handle.claim.model
                )
                if taken is None:
                    continue  # another manager was faster
                joined.append(number)
                entered.update(areas)
                self._joined.add((watch.name, number))
                said += new_input(there)
                # Looked at once more, should the leader's claim not get to name it.
                self._pending[watch.name].add(number)
                self._labelled.pop((watch.name, number), None)
        except (GitHubError, GhUnavailable, ClaimStoreError) as error:
            log.warning("%s#%d: bundle cut short: %s", watch.name, leader.number, first_line(error))
        if joined:
            handle = watch.coordinator.set_bundle(handle, Bundle(leader.number, tuple(joined)))
            listed = ", ".join(f"#{number}" for number in joined)
            log.info("%s#%d: may be worked with %s", watch.name, leader.number, listed)
        return handle, tuple(said)

    def _preferred_elsewhere(
        self, slot: WorkerSlot, issue: Issue, areas: Iterable[Area], free: list[WorkerSlot]
    ) -> bool:
        """Whether a free worker other than ``slot`` is the one the issue's areas prefer."""
        preferred = {area.worker for area in areas}
        return slot.group not in preferred and any(
            other.group in preferred and self._serves(other, issue) for other in free
        )

    def _consider_companion(
        self, watch: RepositoryWatch, handle: ClaimHandle, context: WorkContext
    ) -> None:
        """An issue of a bundle is worked through its leader; what is said on it wakes that one."""
        number, leader = handle.claim.issue, handle.claim.bundle
        assert leader is not None
        pending = self._pending[watch.name]
        pending.discard(number)
        lead = watch.store.read(leader.id)
        if lead is not None and number in lead.claim.companions:
            seen = lead.claim.consumed_through.comment
            if any(seen is None or comment.id > seen for comment in new_input(context)):
                pending.add(leader.id)
            return
        # A crash came between the claim of the issue and its leader's, or after its release.
        if handle.claim.holder.manager == self.manager_id or watch.coordinator.policy.may_claim(
            handle.claim, context.now
        ):
            self._queue_alone(watch, handle)

    def _queue_alone(self, watch: RepositoryWatch, handle: ClaimHandle) -> None:
        """Queue an issue of a bundle by itself, to be started like a new one."""
        number = handle.claim.issue
        try:
            watch.coordinator.leave(handle, WAIT_STEP)
        except ClaimLost:
            return  # another manager was faster
        self._labelled.pop((watch.name, number), None)
        self._label(watch, number, "worker:queued")
        self._pending[watch.name].add(number)

    def _dissolve(self, watch: RepositoryWatch, handle: ClaimHandle) -> None:
        """The leader is closed or skipped, so the others go on without it (F4.8)."""
        bundle = handle.claim.bundle
        assert bundle is not None
        found = watch.coordinator.companions(handle.claim)
        watch.coordinator.set_bundle(handle, bundle.without(bundle.issues))
        for companion in found.values():
            self._queue_alone(watch, companion)

    def _hold_back(self, watch: RepositoryWatch, number: int, label: bool) -> None:
        """Queue an issue that a limit keeps from starting; it competes for no worker."""
        self._pending[watch.name].add(number)
        if label:
            self._label(watch, number, "worker:queued")

    def _in_full_area(self, watch: RepositoryWatch, issue: Issue) -> bool:
        return any(
            (watch.name, area) in self._full_areas for area in areas_of(watch.areas, issue.labels)
        )

    def _note_full_areas(
        self, watch: RepositoryWatch, areas: Iterable[Area], active: list[Claim]
    ) -> None:
        """Remember which of ``areas`` have their limit of ``active`` claims (F3.12). A bundle
        counts once in every area one of its issues belongs to."""
        for area in areas:
            if area.max_active_issues is None:
                continue
            held = {
                claim.leader or claim.issue
                for claim in active
                if area.has(self._labels_of(watch, claim.issue))
            }
            if len(held) >= area.max_active_issues:
                self._full_areas.add((watch.name, area))

    def _labels_of(self, watch: RepositoryWatch, number: int) -> frozenset[str]:
        """The labels of a claimed issue; none when it was deleted or moved away since."""
        try:
            return self._issue(watch, number).labels
        except GitHubError as error:
            if error.status in (404, 410):
                return frozenset()
            raise

    def _offer(
        self,
        watch: RepositoryWatch,
        context: WorkContext,
        kind: RunKind,
        repair: bool,
        eligible: list[WorkerSlot],
        label: bool = True,
    ) -> None:
        """Let the item compete for a worker once every repository had its pass (F3.10)."""
        issue, claim = context.issue, context.claim
        self._pending[watch.name].add(issue.number)
        answers = [comment.created_at for comment in new_input(context)]
        written = max(answers, default=None)
        if written is None and kind is RunKind.FIRST and parent_of(issue) is None:
            written = issue.created_at
        queued = min(answers, default=claim.renewed_at if claim else issue.created_at)
        item = Waiting(
            watch.name,
            issue,
            max(queued, self._waiting_since(watch)),
            self._open_issues(watch),
            repair,
            written,
        )
        self._offers.append(_Offer(watch, item, tuple(eligible), context.watched_since, label))

    def _renewed(self, offer: _Offer) -> _Offer:
        since = max(offer.item.since, self._waiting_since(offer.watch))
        return replace(offer, item=replace(offer.item, since=since))

    def _waiting_since(self, watch: RepositoryWatch) -> datetime:
        state = self.poll_states.get(watch.name, PollState())
        return state.waiting_since or self.clock.now()

    def _open_issues(self, watch: RepositoryWatch) -> int:
        """The repository's open issues, counted again only after one of them changed."""
        if watch.name not in self._counted:
            self._counted.add(watch.name)  # one attempt per pass, also when it fails
            try:
                self._open_counts[watch.name] = watch.host.open_issue_count()
            except Exception as error:
                self._recount.add(watch.name)
                log.warning(
                    "%s: open issues could not be counted: %s", watch.name, first_line(error)
                )
        return self._open_counts.get(watch.name, len(self._pending[watch.name]))

    def _free(self, slots: Iterable[WorkerSlot], now: datetime) -> list[WorkerSlot]:
        return [
            slot
            for slot in slots
            if slot.enabled
            and not slot.auth_error
            and self._idle(slot)
            and not self._limited(slot, now)
            and self._may_start(slot)
        ]

    def _own_conflict(self, watch: RepositoryWatch, context: WorkContext) -> bool:
        """Whether the pull request the manager opened for the issue conflicts and nothing else
        asks for a run (F16.11)."""
        issue = context.issue
        pull = self._conflicts(watch).get(issue.number)
        return (
            pull is not None
            and context.claim is not None
            and context.claim.branch == pull.head_ref
            and issue.state == "open"
            and SKIP_LABEL not in issue.labels
            and (watch.mode == "all" or OPT_IN_LABEL in issue.labels)
            and context.trusted(issue.author)
            and wants_repair(context.claim, pull)
        )

    def _waits_for_pull(self, watch: RepositoryWatch, context: WorkContext, claim: Claim) -> bool:
        """Whether the pull request the issue was told to wait for is still open (F4.7) and no
        trusted comment came since."""
        if claim.state is not ClaimState.RELEASED or claim.step != WAIT_STEP or not claim.wait_for:
            return False
        if any(comment.created_at > claim.renewed_at for comment in new_input(context)):
            return False
        return self._issue(watch, claim.wait_for).state == "open"

    def _train_needs(self, watch: RepositoryWatch, pull: PullRequest, context: WorkContext) -> bool:
        """Whether an open pull request at the merge train needs a worker (F7.9 to F7.11)."""
        if new_input(context):
            return True
        if pull.draft:
            return False
        host = watch.host
        default = host.info().default_branch
        if pull.base_ref not in ("", default, watch.base_branch) and base_has_landed(host, pull):
            host.retarget(pull.number, default)
            log.info("%s#%d: moved to %s", watch.name, pull.number, default)
            return False  # GitHub works out anew whether it conflicts
        for run in host.waiting_for_approval(pull.head_sha):
            if run.own:
                host.approve_run(run.id)
        # The batch has the last word on what it contains: a push would discard it.
        return diagnose(host, pull).trouble is not None and pull.number not in host.train_batch()

    def _left_train(
        self, watch: RepositoryWatch, issue: Issue, handle: ClaimHandle, pull: PullRequest
    ) -> None:
        """Finish what the train merged, or park what a person closed (F7.12). No worker is
        needed; the claim, taken from exactly the version seen, keeps other managers out."""
        number = issue.number
        self._pending[watch.name].discard(number)
        if (watch.name, number) in self._jobs:
            return
        holder = Holder(self.manager_id, handle.claim.holder.worker)
        try:
            handle = watch.coordinator.move(handle, holder)
            if pull.merged:
                merges = finish(
                    watch.host,
                    watch.coordinator,
                    self.clock,
                    handle,
                    issue,
                    pull,
                    lambda: self.clean(watch, number, handle.claim.branch),
                )
                for merged, run in merges.items():
                    if run.manager == self.manager_id:
                        self._remember(watch, merged, run)
                log.info("%s#%d: merged by the merge train: %s", watch.name, number, pull.url)
                return
            if issue.state == "open" and not issue.is_pull_request:
                text = f"{pull.url} was closed without a merge. Comment here and the work goes on."
                watch.host.comment(number, text)
            parked = issue.state == "open"
            watch.host.set_worker_label(number, "worker:needs-input" if parked else None)
            for companion in watch.coordinator.companions(handle.claim):
                watch.host.set_worker_label(companion, "worker:needs-input" if parked else None)
            watch.coordinator.release(handle, step="needs-input")
            if handle.claim.companions and not parked:
                self._pending[watch.name].add(number)  # the next pass frees the others
        except ClaimLost:
            log.info("%s#%d: another manager finishes it", watch.name, number)

    def _remember(self, watch: RepositoryWatch, number: int, run: RunEntry) -> None:
        """Put a run into the local history; a later line for the same run, with the merge the
        train made, replaces the earlier one."""
        if self.on_finished is None:
            return
        self.on_finished(
            RunRecord(
                repository=watch.name,
                issue=number,
                worker=run.worker,
                agent=run.agent,
                model=run.model,
                kind=run.kind,
                verdict=run.verdict,
                started=run.started,
                finished=run.finished,
                issue_started=run.started,
                manager=run.manager,
                active=run.active,
                models=run.models,
                issues=run.issues,
                cost_usd=run.cost_usd,
            )
        )

    def _wait(
        self,
        watch: RepositoryWatch,
        number: int,
        eligible: list[WorkerSlot],
        label: bool = True,
    ) -> None:
        """Queue an issue that wants a worker, and let the scheduler know whom it could use. One
        at the merge train keeps its label, which is how it is found again."""
        self._waiting.setdefault(watch.name, set()).update(slot.name for slot in eligible)
        self._first.setdefault(watch.name, number)
        self._pending[watch.name].add(number)
        if label:
            self._label(watch, number, "worker:queued")

    def _running(self, watch: RepositoryWatch) -> int:
        return sum(1 for slot in self.workers if slot.current and slot.current[0] == watch.name)

    def _turn(self, watch: RepositoryWatch, free: list[WorkerSlot]) -> bool:
        """Weighted round robin across repositories (F3.9).

        Of the repositories that wait for one of these free workers, the one with the fewest
        running issues per priority goes first; on a tie, the one that started an issue longest
        ago. A repository whose queued issues none of the free workers could take competes for
        nothing, so a worker is never held back for an issue it could not run. One that had no
        pass yet competes too: right after the start, the first repository would take them all.
        """
        names = {slot.name for slot in free}
        contenders = [
            other
            for other in self.repositories
            if other is watch
            or other.name not in self._passed
            or self._waiting.get(other.name, set()) & names
        ]
        return min(contenders, key=self._share) is watch

    def _share(self, watch: RepositoryWatch) -> tuple[float, int]:
        """What a repository has of its share; the smallest goes first (F3.9)."""
        return self._running(watch) / max(watch.priority, 1), self._served.get(watch.name, 0)

    def _pull_request_work(
        self,
        watch: RepositoryWatch,
        issue: Issue,
        context: WorkContext,
        trusted: Callable[[Actor], bool],
    ) -> tuple[str, bool] | None:
        """The branch of an open pull request that asks for work now (F16.3, F16.4) and whether
        it needs repair, or None."""
        number = issue.number
        pending = self._pending.setdefault(watch.name, set())
        if not watch.pull_requests:
            pending.discard(number)
            return None
        pull = watch.host.pull_request(number)
        same = pull.same_repository(watch.name)
        facts = PullRequestFacts(
            number=number,
            state=pull.state,
            draft=pull.draft,
            labels=issue.labels,
            same_repository=same,
            maintainer_can_modify=pull.maintainer_can_modify,
            opened_by_manager=same and pull.head_ref.startswith(MANAGER_BRANCH_PREFIX),
            fork_gone=not pull.head_repository,
        )
        verdict, reason = eligibility(facts, watch.mode, trusted(issue.author))
        if verdict != "work":
            pending.discard(number)
            if verdict == "unserved":
                if UNSERVED_LABEL not in issue.labels and (
                    self._labelled.get((watch.name, number)) != UNSERVED_LABEL
                ):
                    watch.host.comment(number, f"No worker can work this pull request: {reason}.")
                self._label(watch, number, UNSERVED_LABEL)
            return None
        # Claims, takeovers, waiting and new input work as for an issue (F16.4).
        kind = pending_run(replace(context, issue=replace(issue, is_pull_request=False)))
        claim = context.claim
        waits = (
            claim is not None and claim.state is ClaimState.RELEASED and claim.step in WAITING_STEPS
        )
        # A conflict is work of its own, once per head and base (F16.11, F16.13).
        conflict = self._conflicts(watch).get(number)
        if conflict is not None and conflict.head_sha != pull.head_sha:
            conflict = None  # pushed to since; the next listing tells
        repair = conflict is not None and wants_repair(claim, conflict)
        if kind is None and not waits and not repair:
            pending.discard(number)
            return None
        checks = watch.host.checks(pull.head_sha)
        conclusions = tuple(c.conclusion if c.status == "completed" else None for c in checks)
        review = watch.host.review_state(number)
        fresh = fresh_reviews(
            review.activity,
            claim.consumed_through.review if claim else None,
            lambda login: trusted(Actor(login)),
        )
        if kind is None and claim is not None and not repair:
            # A pull request waiting for a person wakes on what a person does there (F16.2).
            seen = claim.consumed_through
            ids = tuple(item.id for item in fresh)
            why = wake(seen.head, seen.review, pull.head_sha, ids, conclusions)
            if why is None:
                pending.discard(number)
                return None
            if why == "checks-running":
                pending.add(number)  # look again once the new head's checks finish
                return None
        wanted = wanted_work(
            conclusions,
            ReviewFacts(review.decision, sum(not t.answered for t in review.threads)),
            new_input=bool(new_input(context)) or any(item.asks for item in fresh),
            conflict=conflict is not None,
        )
        if not wanted:
            pending.add(number)  # its checks still run: look again next poll
            return None
        return pull.head_ref, not NEEDS_REPAIR.isdisjoint(wanted)

    def _give_up(self, watch: RepositoryWatch, number: int) -> None:
        """Mark an issue failed that crashed every holder it met (F11.12)."""
        stalled = watch.coordinator.give_up(number)
        if stalled is None:
            return
        self._pending[watch.name].discard(number)
        policy = watch.coordinator.policy
        watch.host.comment(number, takeover_evidence(stalled, policy.max_takeovers))
        for item in (*stalled.companions, number):
            watch.host.set_worker_label(item, "worker:failed")
        log.warning("%s#%d: failed after %d takeovers", watch.name, number, stalled.takeovers)

    def _continue_own(
        self, watch: RepositoryWatch, issue: Issue, handle: ClaimHandle, context: WorkContext
    ) -> None:
        claim = handle.claim
        with self._lock:
            slot = next((s for s in self.workers if s.name == claim.holder.worker), None)
            if SKIP_LABEL in issue.labels:
                if slot is None or not slot.busy:
                    watch.host.set_worker_label(issue.number, None)
                    watch.coordinator.release(handle, step="skipped")
                    self._own.pop((watch.name, issue.number), None)
                    self._labelled.pop((watch.name, issue.number), None)
                return
            if claim.step == TRAIN_STEP and (watch.name, issue.number) not in self._jobs:
                # A crash while it was taken from the train or finished: the train has it again.
                self._own.pop((watch.name, issue.number), None)
                watch.coordinator.release(handle, step=TRAIN_STEP)
                self._pending[watch.name].add(issue.number)
                return
            if issue.state != "open":
                return
            self._own[(watch.name, issue.number)] = claim.holder.worker
            if slot is None or not slot.available or slot.busy or slot.auth_error:
                return
            if not self._may_start(slot):
                return
            if claim.state is ClaimState.PAUSED:
                if self._limited(slot, self.clock.now()):
                    return
                if claim.paused_until and claim.paused_until > self.clock.now():
                    return
            if not self.reserve(slot.account):
                return
            if claim.state is ClaimState.PAUSED:
                handle = watch.coordinator.resume(handle)
            kind = RunKind.PULL_REQUEST if issue.is_pull_request else RunKind.CONTINUATION
            self._start(watch, slot, handle, issue, new_input(context), kind)

    def _finish_split(self, watch: RepositoryWatch, number: int) -> None:
        """Close a split parent once every sub-issue is completed (F4.6)."""
        parent = watch.host.issue(number)
        self._known[(watch.name, number)] = parent
        if parent.state != "open" or SPLIT_LABEL not in parent.labels:
            return
        children = watch.host.sub_issues(number)
        if not split_finished(children):
            return
        pulls = {
            child.number: pull
            for child in children
            if (pull := merged_pull(watch.host.comments(child.number)))
        }
        watch.host.comment(number, split_summary(children, pulls))
        watch.host.close_issue(number)
        watch.host.set_worker_label(number, None)
        self._labelled.pop((watch.name, number), None)
        log.info("%s#%d: every sub-issue is done, closed", watch.name, number)

    # --- workers -------------------------------------------------------------------------------

    def _serves(self, slot: WorkerSlot, issue: Issue) -> bool:
        """Could serve it; a paused worker still can, so its issues queue, not go unserved."""
        if not slot.available:
            return False
        for label in issue.labels:
            if label.startswith("agent:") and label.removeprefix("agent:") != slot.agent:
                return False
            if label.startswith("needs:") and label.removeprefix("needs:") not in (
                slot.tags | self.manager_tags
            ):
                return False
        return True

    def _idle(self, slot: WorkerSlot) -> bool:
        return not slot.busy and slot.name not in self._own.values()

    def _may_start(self, slot: WorkerSlot) -> bool:
        """Its account's number of workers and the machine's disk and memory leave room."""
        if self.low_disk:
            return False
        limit = self.worker_limit(slot.account)
        if limit is not None:
            running = sum(1 for s in self.workers if s.busy and s.account == slot.account)
            if running >= limit:
                return False
        return not self.memory_low()

    def _limited(self, slot: WorkerSlot, now: datetime) -> bool:
        until = self.limits.limited_until(slot.account)
        return until is not None and until > now

    def _start(
        self,
        watch: RepositoryWatch,
        slot: WorkerSlot,
        handle: ClaimHandle,
        issue: Issue,
        comments: tuple[Comment, ...],
        kind: RunKind,
    ) -> None:
        if self.stopping():
            return
        slot.busy = True
        slot.worked = None
        slot.models.clear()
        slot.cost_usd = None
        slot.current = (watch.name, issue.number)
        slot.issue_title = issue.title
        slot.started_at = self.clock.now()
        slot.branch = handle.claim.branch
        slot.step = None
        slot.merge_conflict = handle.claim.merge_conflict
        self._own[(watch.name, issue.number)] = slot.name
        self._labelled.pop((watch.name, issue.number), None)
        log.info(
            "%s#%d: %s run by %s on %s",
            watch.name,
            issue.number,
            kind,
            slot.name,
            display_model(slot.observed_model or slot.model)
            if (slot.observed_model or slot.model)
            else "its default model",
        )

        started = self.clock.now()
        finished = threading.Event()
        key = (watch.name, issue.number)
        self._jobs[key] = (slot.name, finished)

        def job() -> None:
            verdict = Verdict("failed", detail="the run crashed")
            crashed = False
            try:
                verdict = self.run_issue(watch, slot, handle, issue, comments, kind)
            except RepositorySuspended as suspended:
                verdict = Verdict("suspended", detail=str(suspended))
            except Exception:
                # The claim stays held by this worker and is continued on the next tick.
                log.exception("%s#%d: run crashed; the claim is kept", watch.name, issue.number)
                crashed = True
                companions, shipped = self._agreed(watch, handle.claim)
                verdict = replace(verdict, companions=companions, shipped=shipped)
            finally:
                try:
                    self._record(
                        watch,
                        slot,
                        issue,
                        kind,
                        "crashed" if crashed else verdict.kind,
                        started,
                        verdict.companions,
                        verdict.shipped,
                    )
                finally:
                    # A worker stays occupied through its last outward write. Otherwise a
                    # second run could replace this job before removal has drained it.
                    with self._lock:
                        if crashed or verdict.kind == "suspended":
                            pass
                        elif verdict.kind == "paused":
                            self.limits.set_limited(slot.account, verdict.until)
                        elif verdict.kind == "blocked":
                            pass  # Only this issue waits: the machine, not the account, is stuck.
                        elif verdict.kind == "auth-blocked":
                            for other in self.workers:
                                if other.group == slot.group:
                                    other.auth_error = verdict.detail
                        else:
                            self._own.pop((watch.name, issue.number), None)
                            pending = self._pending.setdefault(watch.name, set())
                            if verdict.kind == "waiting":
                                pending.add(issue.number)
                            # Those the run let go are queued; the rest still follow it. What
                            # was known of them is from before the run closed or labelled them.
                            pending.update(handle.claim.companions)
                            for number in handle.claim.companions:
                                self._known.pop((watch.name, number), None)
                        slot.busy = False
                        slot.current = None
                        slot.issue_title = None
                        slot.started_at = None
                        slot.branch = None
                        slot.step = None
                        slot.blocker = None
                        self._jobs.pop(key, None)
                    finished.set()
                log.info(
                    "%s#%d: %s by %s on %s %s",
                    watch.name,
                    issue.number,
                    verdict.kind,
                    slot.name,
                    display_model(slot.observed_model or slot.model)
                    if (slot.observed_model or slot.model)
                    else "its default model",
                    verdict.detail,
                )

        self.spawn(job)

    def _agreed(
        self, watch: RepositoryWatch, begun: Claim
    ) -> tuple[tuple[int, ...], tuple[int, ...]]:
        """The other issues a crashed run worked, and those it shipped apart (F4.10): only the
        claims still know them. ``begun`` is the first issue's claim when the run started."""
        try:
            stored = watch.store.read(begun.issue)
            bundle = stored.claim.bundle if stored else None
            if bundle is None or not bundle.agreed:
                return (), ()
            shipped = []
            for number in begun.companions:
                other = watch.store.read(number)
                if (
                    other is not None
                    and other.claim.leader != begun.issue
                    and other.claim.step in (TRAIN_STEP, SHIPPED_STEP)
                ):
                    shipped.append(number)
        except Exception:
            log.exception("%s#%d: its bundle could not be read", watch.name, begun.issue)
            return (), ()
        return tuple(n for n in bundle.issues if n not in shipped), tuple(shipped)

    def _record(
        self,
        watch: RepositoryWatch,
        slot: WorkerSlot,
        issue: Issue,
        kind: RunKind,
        verdict: str,
        started: datetime,
        companions: tuple[int, ...] = (),
        shipped: tuple[int, ...] = (),
    ) -> None:
        """Keep a finished run, for every issue it worked (F4.11). The ``shipped`` ones have a
        pull request of their own, whatever became of the others."""
        if verdict not in ("merged", HANDED_OVER) and (
            slot.worked is False
            or (verdict in ("paused", "auth-blocked") and slot.worked is not True)
        ):
            return  # A quota-only probe keeps its transcript, not a work-history entry.
        run = RunEntry(
            self.manager_id,
            slot.name,
            slot.agent,
            _model_of(slot) or "unknown model",
            kind.value,
            verdict,
            started,
            self.clock.now(),
            active=True,
            models=tuple(dict.fromkeys(display_model(name) for name in slot.models)),
            issues=(issue.number, *companions, *shipped) if companions or shipped else (),
            cost_usd=slot.cost_usd,
        )
        handed_over = replace(run, verdict=HANDED_OVER)
        for number in (issue.number, *companions, *shipped):
            entry = handed_over if number in shipped else run
            try:
                # In the claim, so every manager of the fleet counts the run the same way.
                watch.require_access()
                watch.coordinator.record_run(number, entry)
            except RepositorySuspended:
                pass  # The local history is published after access returns.
            except Exception:
                log.exception(
                    "%s#%d: the run could not be recorded in its claim", watch.name, number
                )
            try:
                self._remember(watch, number, entry)
            except Exception:
                log.exception("%s#%d: the run could not be recorded", watch.name, number)

    def _label(self, watch: RepositoryWatch, number: int, label: str) -> None:
        if self._labelled.get((watch.name, number)) != label:
            watch.host.set_worker_label(number, label)
            self._labelled[(watch.name, number)] = label

    # --- reporting -----------------------------------------------------------------------------

    def snapshot(self) -> list[dict[str, object]]:
        with self._lock:
            return [
                {
                    "worker": slot.name,
                    "agent": slot.agent,
                    "account": slot.account,
                    "available": slot.available and not slot.auth_error,
                    "reason": slot.auth_error or slot.reason,
                    "busy": slot.busy,
                    "current": f"{slot.current[0]}#{slot.current[1]}" if slot.current else None,
                    "limitedUntil": self.limits.limited_until(slot.account),
                }
                for slot in self.workers
            ]
