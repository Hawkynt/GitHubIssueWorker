"""The manager's long-term memory of finished runs, and the numbers the cockpit draws from it.

Every finished run is one JSON line in ``history.jsonl`` in the state directory: append-only, kept
across restarts, and robust to a damaged line. The metrics are pure functions over the records.
"""

from __future__ import annotations

import json
import statistics
import threading
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Literal

from github_issue_worker.application.dry_run import would
from github_issue_worker.domain.claim import Claim

SplitBy = Literal["model", "agent", "repository"]
MAX_SERIES = 8
"""Categorical slots; a ninth series folds into "Other" instead of getting a generated colour."""


@dataclass(frozen=True, slots=True)
class RunRecord:
    repository: str
    issue: int
    worker: str
    agent: str
    model: str
    kind: str
    verdict: str
    started: datetime
    finished: datetime
    issue_started: datetime
    """When work on the issue began, for the time from first run to merge."""
    manager: str = ""
    """The manager that ran it; empty in records written before the history was shared."""
    active: bool | None = None
    """Evidence of actual work; unknown legacy activity is retained until a probe is proven."""
    models: tuple[str, ...] = ()
    issues: tuple[int, ...] = ()
    """All issues a bundle's run worked, its leader first; empty for an issue worked alone."""
    cost_usd: float | None = None
    """What the whole run cost, None when its agent does not say."""

    @property
    def work_time(self) -> timedelta:
        """This issue's share of the run's time (F4.11)."""
        return max(self.finished - self.started, timedelta()) / (len(self.issues) or 1)

    @property
    def cost_share(self) -> float | None:
        return None if self.cost_usd is None else self.cost_usd / (len(self.issues) or 1)

    @property
    def is_work(self) -> bool:
        return self.active is not False

    @property
    def models_used(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(self.models or (self.model,)))

    def to_json(self) -> str:
        data = asdict(self)
        for key in ("started", "finished", "issue_started"):
            data[key] = data[key].astimezone(UTC).isoformat()
        return json.dumps(data, sort_keys=True)

    @staticmethod
    def from_json(line: str) -> RunRecord:
        data = json.loads(line)
        data.setdefault("manager", "")
        data["models"] = tuple(data.get("models") or ())
        data["issues"] = tuple(data.get("issues") or ())
        for key in ("started", "finished", "issue_started"):
            data[key] = datetime.fromisoformat(data[key])
        return RunRecord(**data)


class HistoryStore:
    def __init__(
        self,
        path: Path,
        enrich: Callable[[list[RunRecord]], list[RunRecord]] | None = None,
        *,
        dry_run: bool = False,
    ) -> None:
        self.path = path
        self._enrich = enrich
        self._dry_run = dry_run
        self._lock = threading.Lock()

    def append(self, record: RunRecord) -> None:
        if self._dry_run:
            would(f"{self.path}: {record.repository}#{record.issue} {record.verdict}")
            return
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write(record.to_json() + "\n")

    def issue_started(self, repository: str, issue: int, default: datetime) -> datetime:
        """The start of the issue's first run since it was last merged, else ``default``."""
        start = default
        for record in self.load():
            if not record.is_work:
                continue
            if (record.repository, record.issue) != (repository, issue):
                continue
            if record.verdict == "merged":
                start = default
            elif record.started < start:
                start = record.started
        return start

    def load(self) -> list[RunRecord]:
        if not self.path.exists():
            return []
        # A merge the train made is appended later for the same run (F7.12): the last line counts.
        records: dict[tuple[str, int, str, str], RunRecord] = {}
        for line in self.path.read_text(encoding="utf-8").splitlines():
            try:
                record = RunRecord.from_json(line)
            except (ValueError, TypeError, KeyError):
                continue
            records.pop(_identity(record), None)
            records[_identity(record)] = record
        found = list(records.values())
        return self._enrich(found) if self._enrich is not None else found


def once_per_run(records: Iterable[RunRecord]) -> list[RunRecord]:
    """The records with a bundle's run, which every issue of it has, only once (F4.11)."""
    seen: set[tuple[object, ...]] = set()
    found = []
    for record in records:
        if record.issues:
            started = record.started.astimezone(UTC).replace(microsecond=0)
            run = (record.repository, record.manager, record.worker, started, record.issues)
            if run in seen:
                continue
            seen.add(run)
        found.append(record)
    return found


def _key(record: RunRecord, by: SplitBy) -> str:
    return {"model": record.model, "agent": record.agent, "repository": record.repository}[by]


def _fold(series: dict[str, list[int]]) -> dict[str, list[int]]:
    """At most eight series: the largest seven by total, the rest summed into "Other"."""
    if len(series) <= MAX_SERIES:
        return dict(sorted(series.items(), key=lambda item: (-sum(item[1]), item[0])))
    ranked = sorted(series.items(), key=lambda item: (-sum(item[1]), item[0]))
    kept = dict(ranked[: MAX_SERIES - 1])
    rest = [counts for _, counts in ranked[MAX_SERIES - 1 :]]
    kept["Other"] = [sum(values) for values in zip(*rest, strict=True)]
    return kept


def daily_merged(
    records: list[RunRecord], now: datetime, days: int = 30, by: SplitBy = "model"
) -> tuple[list[date], dict[str, list[int]]]:
    """Issues merged per day over the last ``days`` days, split by model, agent or repository."""
    today = now.astimezone(UTC).date()
    axis = [today - timedelta(days=offset) for offset in range(days - 1, -1, -1)]
    index = {day: position for position, day in enumerate(axis)}
    series: dict[str, list[int]] = defaultdict(lambda: [0] * days)
    for record in records:
        day = record.finished.astimezone(UTC).date()
        if record.is_work and record.verdict == "merged" and day in index:
            series[_key(record, by)][index[day]] += 1
    return axis, _fold(dict(series))


def weekly_mix(
    records: list[RunRecord], now: datetime, weeks: int = 26
) -> tuple[list[date], dict[str, list[int]]]:
    """Runs per model per week (Monday-based), whatever their verdict: which models did the work."""
    today = now.astimezone(UTC).date()
    this_monday = today - timedelta(days=today.weekday())
    axis = [this_monday - timedelta(weeks=offset) for offset in range(weeks - 1, -1, -1)]
    index = {monday: position for position, monday in enumerate(axis)}
    series: dict[str, list[int]] = defaultdict(lambda: [0] * weeks)
    for record in once_per_run(records):
        if not record.is_work:
            continue
        day = record.finished.astimezone(UTC).date()
        monday = day - timedelta(days=day.weekday())
        if monday in index:
            for model in record.models_used:
                series[model][index[monday]] += 1
    return axis, _fold(dict(series))


@dataclass(frozen=True, slots=True)
class ResolveTime:
    name: str
    count: int
    average: timedelta
    median: timedelta


def resolve_times(records: list[RunRecord], by: SplitBy = "model") -> list[ResolveTime]:
    """From an issue's first run to its merge, per model, agent or repository; slowest first."""
    durations: dict[str, list[float]] = defaultdict(list)
    for record in records:
        if record.is_work and record.verdict == "merged":
            seconds = (record.finished - record.issue_started).total_seconds()
            durations[_key(record, by)].append(max(seconds, 0.0))
    rows = [
        ResolveTime(
            name,
            len(values),
            timedelta(seconds=statistics.fmean(values)),
            timedelta(seconds=statistics.median(values)),
        )
        for name, values in durations.items()
    ]
    return sorted(rows, key=lambda row: (-row.average, row.name))


@dataclass(frozen=True, slots=True)
class Kpis:
    today: int
    week: int
    total: int
    median_resolve: timedelta | None
    merge_share: float | None
    """Merged runs among all finished runs that ended an issue's work for now."""
    last_30_days: list[int]


def kpis(records: list[RunRecord], now: datetime) -> Kpis:
    records = [record for record in records if record.is_work]
    today = now.astimezone(UTC).date()
    merged = [r for r in records if r.verdict == "merged"]
    days = [r.finished.astimezone(UTC).date() for r in merged]
    concluded = [r for r in records if r.verdict in ("merged", "failed")]
    durations = [(r.finished - r.issue_started).total_seconds() for r in merged]
    _, series = daily_merged(records, now, days=30, by="model")
    per_day = [sum(values) for values in zip(*series.values(), strict=True)] if series else [0] * 30
    return Kpis(
        today=sum(1 for day in days if day == today),
        week=sum(1 for day in days if (today - day).days < 7),
        total=len(merged),
        median_resolve=timedelta(seconds=statistics.median(durations)) if durations else None,
        merge_share=len(merged) / len(concluded) if concluded else None,
        last_30_days=per_day,
    )


@dataclass(frozen=True, slots=True)
class LedgerRow:
    model: str
    agent: str
    """The agent that ran the model most recently."""
    runs: int
    merged: int
    """Issues, of which one run may merge several."""
    merge_share: float
    """Merges among the runs, each counted for every issue it worked."""
    median_resolve: timedelta | None
    work_time: timedelta
    cost_usd: float | None
    """Of the runs whose agent says what they cost; None when none does."""
    first_used: datetime
    last_used: datetime


def model_ledger(records: list[RunRecord]) -> list[LedgerRow]:
    """Every model ever used, with how often and how well; most runs first."""
    grouped: dict[str, list[RunRecord]] = defaultdict(list)
    for record in records:
        if record.is_work:
            for model in record.models_used:
                grouped[model].append(record)
    rows = []
    for model, runs in grouped.items():
        merged = [r for r in runs if r.verdict == "merged" and r.model == model]
        durations = [(r.finished - r.issue_started).total_seconds() for r in merged]
        final = [r for r in runs if r.model == model]
        costs = [r.cost_share for r in final if r.cost_share is not None]
        latest = max(runs, key=lambda r: r.finished)
        rows.append(
            LedgerRow(
                model=model,
                agent=latest.agent,
                runs=len(once_per_run(runs)),
                merged=len(merged),
                merge_share=len(merged) / len(runs),
                median_resolve=timedelta(seconds=statistics.median(durations))
                if durations
                else None,
                work_time=sum((r.work_time for r in final), timedelta()),
                cost_usd=sum(costs) if costs else None,
                first_used=min(r.started for r in runs),
                last_used=latest.finished,
            )
        )
    return sorted(rows, key=lambda row: (-row.runs, row.model))


def cumulative_merged(records: list[RunRecord]) -> list[tuple[datetime, int]]:
    """Every merge in time order with the running total after it."""
    merged = sorted(r.finished for r in records if r.is_work and r.verdict == "merged")
    return [(moment, count) for count, moment in enumerate(merged, start=1)]


def cumulative_by(
    records: list[RunRecord], by: SplitBy = "model"
) -> list[tuple[str, list[tuple[datetime, int]]]]:
    """One running merge total per series, busiest series first; a ninth one folds into "Other"."""
    moments: dict[str, list[datetime]] = defaultdict(list)
    for record in records:
        if record.is_work and record.verdict == "merged":
            moments[_key(record, by)].append(record.finished)
    ranked = sorted(moments.items(), key=lambda item: (-len(item[1]), item[0]))
    kept = dict(ranked[: MAX_SERIES - 1])
    rest = [moment for _, values in ranked[MAX_SERIES - 1 :] for moment in values]
    if rest:
        kept["Other"] = rest
    return [
        (name, [(moment, count) for count, moment in enumerate(sorted(values), start=1)])
        for name, values in kept.items()
    ]


def activity(records: list[RunRecord]) -> list[list[int]]:
    """Runs finished per weekday (Monday first) and hour of the day, in UTC."""
    matrix = [[0] * 24 for _ in range(7)]
    for record in once_per_run(records):
        if not record.is_work:
            continue
        moment = record.finished.astimezone(UTC)
        matrix[moment.weekday()][moment.hour] += 1
    return matrix


def fleet_records(repository: str, claims: Iterable[Claim]) -> list[RunRecord]:
    """The finished runs the claims of ``repository`` carry, from every manager (F14.13).

    Each issue's first run since its last merge starts the clock for time to merge, wherever it
    ran, so every manager derives the same records from the same claims.
    """
    records = []
    for claim in claims:
        began: datetime | None = None
        for run in sorted(claim.runs, key=lambda run: run.started):
            active = run.active is not False
            if active:
                began = began or run.started
            records.append(
                RunRecord(
                    repository=repository,
                    issue=claim.issue,
                    worker=run.worker,
                    agent=run.agent,
                    model=run.model or "unknown model",
                    kind=run.kind,
                    verdict=run.verdict,
                    started=run.started,
                    finished=run.finished,
                    issue_started=began or run.started,
                    manager=run.manager,
                    active=run.active,
                    models=run.models,
                    issues=run.issues,
                    cost_usd=run.cost_usd,
                )
            )
            if run.verdict == "merged":
                began = None
    return sorted(records, key=lambda record: record.finished)


def _identity(record: RunRecord) -> tuple[str, int, str, str]:
    started = record.started.astimezone(UTC).replace(microsecond=0)
    return (record.repository, record.issue, record.worker, started.isoformat())


def merged_history(local: Iterable[RunRecord], fleet: Iterable[RunRecord]) -> list[RunRecord]:
    """The fleet's records, plus local ones the claims do not carry (older, or unwatched now).

    A run in both is taken from the claims, so every manager counts it the same way.
    """
    local = list(local)
    shared = {_identity(record): record for record in fleet}
    for record in local:
        key = _identity(record)
        if key in shared and shared[key].active is None and record.active is not None:
            shared[key] = replace(shared[key], active=record.active)
    only_here = [record for record in local if _identity(record) not in shared]
    return sorted([*shared.values(), *only_here], key=lambda record: record.finished)
