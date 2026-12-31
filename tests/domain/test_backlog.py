from __future__ import annotations

import pytest

from github_issue_worker.domain.backlog import BacklogFilter


@pytest.mark.parametrize(
    ("labels", "taken"),
    [
        (frozenset(), False),
        (frozenset({"ready"}), False),
        (frozenset({"Ready", "bug"}), True),
        (frozenset({"ready", "bug", "docs"}), True),
        (frozenset({"ready", "bug", "Type:Epic"}), False),
    ],
)
def test_given_a_filter_then_all_wanted_and_no_excluded_label_is_needed(
    labels: frozenset[str], taken: bool
) -> None:
    backlog = BacklogFilter.of(["ready", "BUG"], ["type:epic", "roadmap"])
    assert backlog.takes(labels) is taken


def test_given_no_filter_then_every_issue_is_taken() -> None:
    assert BacklogFilter().takes(frozenset()) and BacklogFilter().takes(frozenset({"roadmap"}))
    assert BacklogFilter().limit is None
