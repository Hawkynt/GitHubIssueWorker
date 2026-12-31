from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from github_issue_worker.application.history import (
    HistoryStore,
    RunRecord,
    activity,
    cumulative_by,
    cumulative_merged,
    daily_merged,
    kpis,
    model_ledger,
    once_per_run,
    resolve_times,
    weekly_mix,
)

NOW = datetime(2026, 10, 30, 18, 0, tzinfo=UTC)


def record(
    issue: int,
    days_ago: float,
    minutes: float = 30,
    verdict: str = "merged",
    model: str = "Claude Opus 5.5",
    agent: str = "claude",
    repository: str = "o/a",
    kind: str = "first",
    issue_since: float | None = None,
) -> RunRecord:
    finished = NOW - timedelta(days=days_ago)
    started = finished - timedelta(minutes=minutes)
    return RunRecord(
        repository=repository,
        issue=issue,
        worker=agent,
        agent=agent,
        model=model,
        kind=kind,
        verdict=verdict,
        started=started,
        finished=finished,
        issue_started=(finished - timedelta(minutes=issue_since)) if issue_since else started,
    )


def test_runs_survive_a_restart(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path / "history.jsonl")
    store.append(record(1, 1))
    store.append(record(2, 0, verdict="needs-input"))
    again = HistoryStore(tmp_path / "history.jsonl").load()
    assert [(r.issue, r.verdict) for r in again] == [(1, "merged"), (2, "needs-input")]
    assert again[0] == record(1, 1)


def test_a_damaged_line_does_not_lose_the_rest(tmp_path: Path) -> None:
    path = tmp_path / "history.jsonl"
    store = HistoryStore(path)
    store.append(record(1, 1))
    with path.open("a", encoding="utf-8") as stream:
        stream.write("{half a line\n")
    store.append(record(2, 0))
    assert [r.issue for r in HistoryStore(path).load()] == [1, 2]


def test_merged_issues_per_day_split_by_model() -> None:
    runs = [
        record(1, 0.1),
        record(2, 0.2, model="GPT 6.1 Sol", agent="codex"),
        record(3, 1.1),
        record(4, 1.2, verdict="needs-input"),  # not merged: not counted
        record(5, 40),  # outside the window
    ]
    days, series = daily_merged(runs, NOW, days=7, by="model")
    assert len(days) == 7 and days[-1] == NOW.date()
    assert series["Claude Opus 5.5"][-1] == 1 and series["GPT 6.1 Sol"][-1] == 1
    assert series["Claude Opus 5.5"][-2] == 1
    assert sum(sum(counts) for counts in series.values()) == 3


def test_the_split_can_be_by_agent_or_repository() -> None:
    runs = [record(1, 0.1, agent="codex"), record(2, 0.2, repository="o/b")]
    assert set(daily_merged(runs, NOW, days=3, by="agent")[1]) == {"codex", "claude"}
    assert set(daily_merged(runs, NOW, days=3, by="repository")[1]) == {"o/a", "o/b"}


def test_more_than_eight_series_fold_into_other() -> None:
    runs = [record(i, 0.1, model=f"Model {i}") for i in range(10)]
    series = daily_merged(runs, NOW, days=2, by="model")[1]
    assert len(series) == 8 and series["Other"][-1] == 3


def test_weekly_mix_counts_every_run_per_model_per_week() -> None:
    runs = [record(1, 0.5), record(2, 8, model="GPT 6.1 Sol"), record(3, 9, verdict="failed")]
    weeks, series = weekly_mix(runs, NOW, weeks=4)
    assert len(weeks) == 4
    assert series["Claude Opus 5.5"][-1] == 1
    assert series["GPT 6.1 Sol"][-2] == 1 and series["Claude Opus 5.5"][-2] == 1


def test_proven_quota_only_retries_do_not_count_as_work() -> None:
    ping = replace(record(1, 0, verdict="paused", model="Quota-only model"), active=False)
    real = record(2, 0.1)
    runs = [ping, real, replace(ping, issue=3, active=False)]
    assert sum(map(sum, activity(runs))) == 1
    assert set(weekly_mix(runs, NOW)[1]) == {real.model}
    assert [row.model for row in model_ledger(runs)] == [real.model]
    # An unclassified old pause must survive until evidence proves it was only a probe.
    legacy = replace(ping, active=None).to_json()
    assert RunRecord.from_json(legacy).is_work


def test_a_run_that_did_work_before_its_quota_pause_still_counts() -> None:
    run = replace(record(1, 0, verdict="paused"), active=True)
    assert sum(map(sum, activity([run]))) == 1
    assert model_ledger([run])[0].runs == 1


def test_both_models_used_in_one_run_are_remembered_without_double_counting_the_merge() -> None:
    run = replace(record(1, 0, model="Final model"), models=("Initial model", "Final model"))
    assert RunRecord.from_json(run.to_json()) == run
    assert set(weekly_mix([run], NOW)[1]) == {"Initial model", "Final model"}
    rows = {row.model: row for row in model_ledger([run])}
    assert rows["Initial model"].runs == rows["Final model"].runs == 1
    assert rows["Initial model"].merged == 0 and rows["Final model"].merged == 1
    assert kpis([run], NOW).total == 1
    assert sum(map(sum, activity([run]))) == 1


def test_resolve_time_runs_from_the_issues_first_run_to_its_merge() -> None:
    runs = [
        record(1, 0, minutes=30, issue_since=90),
        record(2, 0, minutes=10),
        record(3, 0, minutes=50, model="GPT 6.1 Sol"),
        record(4, 0, verdict="failed", minutes=500),
    ]
    by_model = {row.name: row for row in resolve_times(runs, by="model")}
    assert by_model["Claude Opus 5.5"].count == 2
    assert by_model["Claude Opus 5.5"].average == timedelta(minutes=50)
    assert by_model["Claude Opus 5.5"].median == timedelta(minutes=50)
    assert by_model["GPT 6.1 Sol"].average == timedelta(minutes=50)
    assert [row.name for row in resolve_times(runs, by="repository")] == ["o/a"]


def test_kpis_for_the_top_row() -> None:
    runs = [
        record(1, 0.1, minutes=20),
        record(2, 3, minutes=40),
        record(3, 20, minutes=60),
        record(4, 0.2, verdict="failed"),
    ]
    numbers = kpis(runs, NOW)
    assert (numbers.today, numbers.week, numbers.total) == (1, 2, 3)
    assert numbers.median_resolve == timedelta(minutes=40)
    assert numbers.merge_share == 0.75
    assert len(numbers.last_30_days) == 30 and numbers.last_30_days[-1] == 1


def test_an_issue_started_with_its_first_run_since_the_last_merge(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path / "history.jsonl")
    store.append(record(7, 3, minutes=10))  # merged three days ago
    store.append(record(7, 1, minutes=20, verdict="needs-input"))  # reopened, asked a question
    now = NOW
    asked = record(7, 1, minutes=20).started
    assert store.issue_started("o/a", 7, now) == asked
    assert store.issue_started("o/a", 8, now) == now


def test_the_model_ledger_counts_runs_merges_and_time_per_model() -> None:
    runs = [
        record(1, 9, minutes=20),
        record(2, 1, minutes=40),
        record(3, 2, verdict="failed"),
        record(4, 5, model="GPT 6.1 Sol", agent="codex", minutes=10),
    ]
    rows = {row.model: row for row in model_ledger(runs)}
    opus = rows["Claude Opus 5.5"]
    assert (opus.runs, opus.merged, opus.agent) == (3, 2, "claude")
    assert opus.median_resolve == timedelta(minutes=30)
    assert opus.first_used == runs[0].started and opus.last_used == runs[1].finished
    assert [row.model for row in model_ledger(runs)] == ["Claude Opus 5.5", "GPT 6.1 Sol"]


def test_the_running_total_of_merges_and_the_activity_grid() -> None:
    runs = [record(1, 2), record(2, 1, verdict="failed"), record(3, 0)]
    assert [count for _, count in cumulative_merged(runs)] == [1, 2]
    lines = dict(cumulative_by(runs, "model"))
    assert list(lines) == ["Claude Opus 5.5"]
    assert [count for _, count in lines["Claude Opus 5.5"]] == [1, 2]
    many = [record(number, 0, model=f"Model {number}") for number in range(1, 12)]
    folded = cumulative_by(many, "model")
    assert len(folded) == 8 and folded[-1][0] == "Other"
    assert [count for _, count in folded[-1][1]] == [1, 2, 3, 4]
    grid = activity(runs)
    assert len(grid) == 7 and all(len(row) == 24 for row in grid)
    assert sum(map(sum, grid)) == 3 and grid[NOW.weekday()][NOW.hour] == 1


def test_every_manager_computes_the_same_statistics_from_the_claims() -> None:
    from github_issue_worker.application.history import fleet_records, merged_history
    from github_issue_worker.domain.claim import ClaimPolicy, Holder, RunEntry

    policy = ClaimPolicy(timedelta(days=7), timedelta(days=1))
    t = NOW - timedelta(days=1)
    asked = RunEntry(
        "laptop",
        "codex",
        "codex",
        "GPT 6.1 Sol",
        "first",
        "needs-input",
        t,
        t + timedelta(minutes=5),
    )
    merged = RunEntry(
        "desktop",
        "claude",
        "claude",
        "Claude Opus 5.5",
        "rework",
        "merged",
        t + timedelta(hours=1),
        t + timedelta(hours=1, minutes=20),
    )
    claim = policy.new_claim(7, Holder("desktop", "claude"), t, "issue/7-x").replace(
        runs=(asked, merged)
    )
    shared = fleet_records("o/a", [claim])
    assert [(r.manager, r.model, r.verdict) for r in shared] == [
        ("laptop", "GPT 6.1 Sol", "needs-input"),
        ("desktop", "Claude Opus 5.5", "merged"),
    ]
    # time to merge runs from the issue's first run, on whichever machine that was
    assert shared[1].issue_started == t

    # desktop's local history already has its own run; laptop's has only the other one
    desktop_local = [replace(shared[1], manager="")]
    laptop_local = [replace(shared[0], manager="")]
    on_desktop = merged_history(desktop_local, shared)
    on_laptop = merged_history(laptop_local, shared)
    assert on_desktop == on_laptop and len(on_desktop) == 2
    assert kpis(on_desktop, NOW) == kpis(on_laptop, NOW)


def test_a_bundles_run_adds_its_merges_per_issue_and_its_time_and_cost_once(
    tmp_path: Path,
) -> None:
    store = HistoryStore(tmp_path / "history.jsonl")
    alone = replace(record(9, 1, minutes=10), cost_usd=0.5)
    together = replace(record(1, 0, minutes=30), issues=(1, 2, 3), cost_usd=1.5)
    for run in (alone, *(replace(together, issue=number) for number in together.issues)):
        store.append(run)
    runs = store.load()
    assert runs[1] == together

    assert kpis(runs, NOW).total == 4 and kpis(runs, NOW).today == 3
    (row,) = model_ledger(runs)
    assert (row.runs, row.merged, row.merge_share) == (2, 4, 1.0)
    assert row.work_time == timedelta(minutes=40) and row.cost_usd == pytest.approx(2.0)
    assert row.median_resolve == timedelta(minutes=30)  # no issue was merged any sooner
    assert sum(weekly_mix(runs, NOW)[1][row.model]) == 2
    assert sum(map(sum, activity(runs))) == 2
    assert resolve_times(runs)[0].count == 4


def test_the_ledger_gives_time_and_cost_to_the_final_model_and_keeps_an_unknown_cost_unknown() -> (
    None
):
    switched = replace(
        record(1, 1, minutes=30, model="Final"), models=("Initial", "Final"), cost_usd=0.0
    )
    rows = {row.model: row for row in model_ledger([switched, record(2, 0, model="Silent")])}
    assert rows["Initial"].runs == 1 and rows["Initial"].work_time == timedelta()
    assert rows["Final"].work_time == timedelta(minutes=30) and rows["Final"].cost_usd == 0
    assert rows["Initial"].cost_usd is None and rows["Silent"].cost_usd is None


def test_runs_that_started_in_the_same_second_without_a_bundle_stay_apart() -> None:
    runs = [record(1, 0), record(2, 0)]
    assert once_per_run(runs) == runs
