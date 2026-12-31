"""Which areas of a repository an issue belongs to (F3.12)."""

from __future__ import annotations

from github_issue_worker.domain.area import Area, areas_of

UI = Area("area:ui", worker="claude")
CORE = Area("area:core")


def test_given_a_label_when_an_issue_carries_it_then_it_belongs_to_the_area() -> None:
    assert areas_of((UI, CORE), frozenset({"bug", "area:core"})) == (CORE,)
    assert areas_of((UI, CORE), frozenset({"bug"})) == ()


def test_given_labels_of_two_areas_then_the_issue_belongs_to_both_in_configured_order() -> None:
    assert areas_of((UI, CORE), frozenset({"area:core", "area:ui"})) == (UI, CORE)


def test_given_other_case_then_the_label_still_matches_as_on_github() -> None:
    assert areas_of((UI,), frozenset({"Area:UI"})) == (UI,)
