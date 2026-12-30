"""F16.11 to F16.13 — which conflicting pull requests are repaired, and in which order."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from github_issue_worker.domain.claim import (
    Claim,
    ClaimPolicy,
    ClaimState,
    ConflictRepair,
    ConsumedThrough,
    Holder,
)
from github_issue_worker.domain.conflict import OpenPull, below, repair_order, wants_repair

T0 = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)


def pull(number: int, head: str = "", base: str = "main", **changes: object) -> OpenPull:
    values: dict[str, object] = {
        "number": number,
        "head_ref": head or f"b{number}",
        "head_sha": f"h{number}",
        "base_ref": base,
        "base_sha": "m1",
        "conflict": True,
        **changes,
    }
    return OpenPull(**values)  # type: ignore[arg-type]


def claim(step: str, repair: ConflictRepair | None = None, head: str | None = None) -> Claim:
    policy = ClaimPolicy(timedelta(days=7), timedelta(days=1))
    return policy.new_claim(7, Holder("pc", "claude"), T0, "b7").replace(
        state=ClaimState.RELEASED,
        step=step,
        conflict_repair=repair,
        consumed_through=ConsumedThrough(head=head),
    )


def test_given_a_stack_when_ordered_then_its_bottom_comes_first_and_then_the_oldest() -> None:
    top, middle, bottom = pull(3, "c", "b"), pull(5, "b", "a"), pull(9, "a")
    alone = pull(7)
    order = repair_order([top, middle, bottom, alone], [top, middle, bottom, alone])
    assert [p.number for p in order] == [7, 9, 5, 3]


def test_given_a_priority_label_when_ordered_then_it_decides_within_one_level_of_the_stack() -> (
    None
):
    pulls = [pull(1), pull(2), pull(3, "c", "b2")]
    order = repair_order(pulls, pulls, lambda p: {2: 0, 3: 0}.get(p.number, 1))
    assert [p.number for p in order] == [2, 1, 3]


def test_given_a_stack_when_looked_below_then_every_lower_one_is_found_nearest_first() -> None:
    pulls = [pull(3, "c", "b"), pull(5, "b", "a"), pull(9, "a")]
    assert [p.number for p in below(pulls[0], pulls)] == [5, 9]
    assert below(pulls[2], pulls) == ()


def test_given_branches_that_point_at_each_other_when_looked_below_then_it_ends() -> None:
    pulls = [pull(1, "a", "b"), pull(2, "b", "a")]
    assert [p.number for p in below(pulls[0], pulls)] == [2]


def test_given_a_fork_with_the_name_of_the_base_when_looked_below_then_it_is_no_stack() -> None:
    fork = pull(1, "main", same_repository=False)
    assert below(pull(2), [fork, pull(2)]) == ()


def test_given_a_pull_request_nobody_worked_when_it_conflicts_then_it_is_repaired() -> None:
    assert wants_repair(None, pull(7))
    assert not wants_repair(None, pull(7, conflict=False))


@pytest.mark.parametrize("step", ["awaiting-review", "failed"])
def test_given_a_repair_that_did_not_help_when_asked_then_only_a_new_head_or_base_counts(
    step: str,
) -> None:
    tried = claim(step, ConflictRepair("h7", "m1", 1))
    assert not wants_repair(tried, pull(7))
    assert wants_repair(tried, pull(7, base_sha="m2"))
    assert wants_repair(tried, pull(7, head_sha="h8"))
    assert wants_repair(claim(step), pull(7))


def test_given_an_open_question_when_only_the_base_moves_then_it_is_not_overtaken() -> None:
    asked = claim("needs-input", ConflictRepair("h7", "m1", 3), head="h7")
    assert not wants_repair(asked, pull(7, base_sha="m2"))
    assert wants_repair(asked, pull(7, head_sha="h8"))
    assert not wants_repair(claim("needs-input"), pull(7))  # an issue records no head


@pytest.mark.parametrize("state", [ClaimState.WORKING, ClaimState.PAUSED, ClaimState.DONE])
def test_given_a_claim_that_is_held_or_done_when_asked_then_nothing_is_repaired(
    state: ClaimState,
) -> None:
    assert not wants_repair(claim("failed").replace(state=state), pull(7))


def test_given_a_repair_and_a_wait_when_stored_then_the_claim_keeps_them() -> None:
    kept = claim("waiting", ConflictRepair("h7", "m1", 2)).replace(wait_for=12)
    assert Claim.from_json(kept.to_json()) == kept
    plain = claim("failed")
    assert not {"conflictRepair", "waitFor"} & plain.to_json().keys()


@pytest.mark.parametrize(
    ("branch", "same", "item"),
    [("issue/42-retry", True, 42), ("retry", True, 7), ("issue/42-retry", False, 7)],
)
def test_a_pull_request_is_worked_through_the_issue_the_manager_opened_it_for(
    branch: str, same: bool, item: int
) -> None:
    assert pull(7, branch, same_repository=same).work_item == item
