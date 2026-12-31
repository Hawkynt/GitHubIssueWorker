from __future__ import annotations

import json

import pytest

from github_issue_worker.domain.outcome import OUTCOME_SCHEMA, Outcome, OutcomeError


def test_a_full_outcome_parses() -> None:
    outcome = Outcome.parse(
        '{"outcome": "needs-input", "summary": "Two readings.", "scenarios": ["Given x"],'
        ' "questions": [{"text": "Which?", "options": ["a", "b"], "recommendation": "a"}]}'
    )
    assert outcome.kind == "needs-input"
    assert outcome.scenarios == ("Given x",)
    assert outcome.questions[0].options == ("a", "b")
    assert outcome.questions[0].recommendation == "a"


def test_scenarios_and_questions_are_optional_when_parsing() -> None:
    # Agents without native schema support may leave them out; the contract still holds.
    outcome = Outcome.parse('{"outcome": "done", "summary": "Created hello.txt."}')
    assert outcome.kind == "done" and outcome.scenarios == () and outcome.questions == ()


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[]",
        '{"summary": "no outcome"}',
        '{"outcome": "maybe", "summary": "x"}',
        '{"outcome": "done"}',
        '{"outcome": "needs-input", "summary": "x", "questions": []}',
    ],
)
def test_a_broken_outcome_is_rejected(text: str) -> None:
    with pytest.raises(OutcomeError):
        Outcome.parse(text)


def test_the_schema_is_strict_enough_for_codex_structured_output() -> None:
    # Strict structured output wants every property required and no additional properties, at
    # every level.
    def check(schema: dict) -> None:  # type: ignore[type-arg]
        if schema.get("type") == "object":
            assert schema["additionalProperties"] is False
            assert set(schema["required"]) == set(schema["properties"])
            for child in schema["properties"].values():
                check(child)
        if schema.get("type") == "array":
            check(schema["items"])

    check(OUTCOME_SCHEMA)


def test_sub_issues_parse_with_their_titles_bodies_and_scenarios() -> None:
    outcome = Outcome.parse(
        '{"outcome": "done", "summary": "Two independent parts.", "restatement": "R",'
        ' "subIssues": [{"title": "Export CSV", "body": "Add CSV.", "scenarios": ["Given a"]},'
        ' {"title": "Export JSON", "body": "Add JSON.", "scenarios": []}]}'
    )
    assert [sub.title for sub in outcome.sub_issues] == ["Export CSV", "Export JSON"]
    assert outcome.sub_issues[0].body == "Add CSV."
    assert outcome.sub_issues[0].scenarios == ("Given a",)


def test_sub_issues_are_optional_when_parsing() -> None:
    assert Outcome.parse('{"outcome": "done", "summary": "x"}').sub_issues == ()


def test_a_sub_issue_without_a_title_is_rejected() -> None:
    with pytest.raises(OutcomeError):
        Outcome.parse(
            '{"outcome": "done", "summary": "x",'
            ' "subIssues": [{"title": " ", "body": "b", "scenarios": []}]}'
        )


def test_the_schema_asks_for_sub_issues() -> None:
    items = OUTCOME_SCHEMA["properties"]["subIssues"]["items"]
    assert set(items["required"]) == {"title", "body", "scenarios"}


def test_given_a_blocked_outcome_when_parsed_then_it_needs_no_questions() -> None:
    text = (
        '{"outcome": "blocked", "summary": "No pytest on this machine.", "scenarios": [],'
        ' "questions": [], "labels": [], "restatement": "", "subIssues": []}'
    )
    assert Outcome.parse(text).kind == "blocked"


# --- F16.8: the answer to each review thread -----------------------------------------------------


def test_given_thread_answers_when_parsed_then_each_keeps_its_reply_and_resolution() -> None:
    from github_issue_worker.domain.outcome import ThreadAnswer

    text = json.dumps(
        {
            "outcome": "done",
            "summary": "Retries only on 5xx now.",
            "threads": [
                {"id": "T1", "reply": "Done: only 5xx retries.", "resolved": True},
                {"id": "T2", "reply": "Kept 3: the spec says so.", "resolved": False},
            ],
        }
    )
    assert Outcome.parse(text).threads == (
        ThreadAnswer("T1", "Done: only 5xx retries.", True),
        ThreadAnswer("T2", "Kept 3: the spec says so.", False),
    )


def test_given_no_thread_answers_when_parsed_then_there_are_none() -> None:
    assert Outcome.parse('{"outcome": "done", "summary": "ok"}').threads == ()


@pytest.mark.parametrize(
    "entry",
    [{"reply": "x", "resolved": True}, {"id": "T1", "reply": " ", "resolved": True}],
    ids=["no-id", "empty-reply"],
)
def test_given_a_thread_answer_without_id_or_reply_when_parsed_then_it_is_rejected(
    entry: dict[str, object],
) -> None:
    with pytest.raises(OutcomeError):
        Outcome.parse(json.dumps({"outcome": "done", "summary": "ok", "threads": [entry]}))


def test_the_schema_asks_for_thread_answers() -> None:
    assert "threads" in OUTCOME_SCHEMA["required"]
    item = OUTCOME_SCHEMA["properties"]["threads"]["items"]
    assert item["required"] == ["id", "reply", "resolved"]


# --- F4.7: waiting for an open pull request -----------------------------------------------------


@pytest.mark.parametrize(("value", "expected"), [("7", 7), ("0", None), ("null", None)])
def test_a_wait_names_a_pull_request_and_zero_is_no_wait(value: str, expected: int | None) -> None:
    text = f'{{"outcome": "done", "summary": "x", "waitFor": {value}}}'
    assert Outcome.parse(text).wait_for == expected
    assert Outcome.parse('{"outcome": "done", "summary": "x"}').wait_for is None


@pytest.mark.parametrize("value", ['"seven"', "-1", "true", "1.5"])
def test_a_wait_for_something_else_than_a_number_is_rejected(value: str) -> None:
    with pytest.raises(OutcomeError):
        Outcome.parse(f'{{"outcome": "done", "summary": "x", "waitFor": {value}}}')


def test_the_answers_about_a_bundle_parse_and_only_a_plain_yes_fits() -> None:
    entries = [
        {"issue": 43, "fits": True, "reason": "same file", "restatement": "R", "labels": ["bug"]},
        {"issue": 44, "fits": "maybe"},
    ]
    parsed = Outcome.parse(json.dumps({"outcome": "done", "summary": "ok", "bundle": entries}))
    assert [(a.issue, a.fits, a.restatement, a.labels) for a in parsed.bundle] == [
        (43, True, "R", ("bug",)),
        (44, False, "", ()),
    ]
    with pytest.raises(OutcomeError, match="number of its issue"):
        Outcome.parse(json.dumps({"outcome": "done", "summary": "ok", "bundle": [{"fits": True}]}))


def test_an_issue_of_a_bundle_may_have_questions_of_its_own() -> None:
    entry = {
        "issue": 3,
        "fits": True,
        "reason": "Two readings.",
        "questions": [{"text": "Which?", "options": ["a", "b"], "recommendation": "a"}],
    }
    outcome = Outcome.parse(json.dumps({"outcome": "done", "summary": "x", "bundle": [entry]}))
    assert [question.text for question in outcome.bundle[0].questions] == ["Which?"]
    assert not outcome.bundle[0].fits  # it waits for the answer, whatever else was said
    assert "questions" in OUTCOME_SCHEMA["properties"]["bundle"]["items"]["required"]
