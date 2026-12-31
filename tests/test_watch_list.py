"""Which repositories an owner's entry stands for, and with which keys (F1.7)."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

from github_issue_worker.configuration import (
    Configuration,
    ConfigurationError,
    RepositorySettings,
    dump,
    parse,
)
from github_issue_worker.watch_list import settings_for, watch_list, without

WRITABLE = ("Hawkynt/a", "Hawkynt/b", "Hawkynt/c", "other/x")


def config(*repositories: dict[str, object], **keys: object) -> Configuration:
    return parse(json.dumps({"repositories": list(repositories), **keys}))


def names(found: list[RepositorySettings]) -> list[str]:
    return [settings.repository for settings in found]


def test_given_an_owner_when_expanded_then_all_its_repositories_but_the_excepted_are_watched() -> (
    None
):
    given = config({"owner": "hawkynt", "except": ["B"]})
    assert names(watch_list(given, WRITABLE)) == ["Hawkynt/a", "Hawkynt/c"]


def test_given_an_entry_of_its_own_when_expanded_then_its_keys_go_before_the_owners() -> None:
    given = config(
        {"owner": "Hawkynt", "mode": "labeled", "runTimeout": "01:00:00", "processBacklog": True},
        {"repository": "hawkynt/A", "mode": "all", "processBacklog": False},
    )
    own, other, *_ = watch_list(given, WRITABLE)
    assert own.repository == "hawkynt/A"
    assert (own.mode, own.process_backlog, own.run_timeout) == ("all", False, timedelta(hours=1))
    assert (other.repository, other.mode, other.process_backlog) == ("Hawkynt/b", "labeled", True)
    assert len(watch_list(given, WRITABLE)) == 3


def test_given_backlog_keys_on_an_owner_when_expanded_then_its_repositories_take_them() -> None:
    given = config(
        {"owner": "Hawkynt", "backlogLimit": 2, "backlogLabels": ["ready"]},
        {"repository": "Hawkynt/a", "backlogLabels": []},
    )
    own, other, *_ = watch_list(given, WRITABLE)
    assert (own.backlog_limit, own.backlog_labels) == (2, [])
    assert (other.backlog_limit, other.backlog_labels) == (2, ["ready"])


def test_given_a_bundle_size_on_an_owner_when_expanded_then_only_an_own_size_goes_before_it() -> (
    None
):
    given = config(
        {"owner": "Hawkynt", "bundle": {"max": 3}},
        {"repository": "Hawkynt/a", "mode": "all"},
        {"repository": "Hawkynt/b", "bundle": {"max": 1}},
    )
    found = watch_list(given, WRITABLE)
    assert [settings.bundle.max for settings in found] == [3, 1, 3]


def test_given_a_covered_repository_with_areas_when_expanded_then_it_keeps_them() -> None:
    given = config(
        {"owner": "Hawkynt", "mode": "labeled"},
        {"repository": "Hawkynt/a", "areas": [{"label": "area:ui", "instructions": "Hi."}]},
    )
    own, other, *_ = watch_list(given, WRITABLE)
    assert [(area.label, area.instructions) for area in own.areas] == [("area:ui", "Hi.")]
    assert (own.mode, other.areas) == ("labeled", [])


def test_given_an_excepted_repository_with_its_own_entry_then_the_owners_keys_do_not_apply() -> (
    None
):
    given = config(
        {"owner": "Hawkynt", "except": ["a"], "mode": "labeled"}, {"repository": "Hawkynt/a"}
    )
    assert settings_for(given, "Hawkynt/a").mode is None
    assert settings_for(given, "Hawkynt/b").mode == "labeled"
    assert settings_for(given, "other/x") == RepositorySettings(repository="other/x")


def test_given_an_unread_list_when_expanded_then_the_named_repositories_remain() -> None:
    given = config({"owner": "Hawkynt"}, {"repository": "o/r"})
    assert names(watch_list(given, ())) == ["o/r"]


def test_given_a_covered_repository_when_removed_then_the_owner_entry_excepts_it() -> None:
    given = config({"owner": "Hawkynt"}, {"repository": "Hawkynt/a"}, {"repository": "o/r"})
    left = parse(dump(without(given, "Hawkynt/a")))
    assert names(watch_list(left, WRITABLE)) == ["o/r", "Hawkynt/b", "Hawkynt/c"]
    assert [owner.except_ for owner in left.owners] == [["a"]]
    assert without(left, "Hawkynt/a") == left
    assert without(left, "nobody/x") == left


def test_an_owner_entry_survives_the_file() -> None:
    given = config({"owner": "Hawkynt", "except": ["a"], "mergeMethod": "auto"})
    assert json.loads(dump(given)) == {
        "repositories": [{"owner": "Hawkynt", "except": ["a"], "mergeMethod": "auto"}]
    }


@pytest.mark.parametrize(
    ("entries", "path"),
    [
        ([{"owner": "not an owner"}], "repositories[0].owner"),
        ([{"owner": "o", "except": ["o/r"]}], "repositories[0].except[0]"),
        ([{"owner": "o", "priority": 0}], "repositories[0].priority"),
        ([{"owner": "o", "repository": "o/r"}], "repositories[0].repository"),
        ([{"mode": "all"}], "repositories[0].repository"),
        ([{"repository": "o/r", "except": []}], "repositories[0].except"),
        ([{"owner": "o"}, {"owner": "O"}], "repositories[1].owner"),
        ([{"owner": "o", "areas": [{"label": "x"}]}], "repositories[0].areas"),
        ([{"owner": "o"}, {"repository": "o/r", "areas": [{}]}], "repositories[1].areas[0].label"),
    ],
)
def test_an_invalid_entry_is_reported_with_its_path(entries: list[object], path: str) -> None:
    with pytest.raises(ConfigurationError) as caught:
        parse(json.dumps({"repositories": entries}))
    assert [problem.path for problem in caught.value.problems] == [path]
