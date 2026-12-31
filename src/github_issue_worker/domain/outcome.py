"""The outcome contract every agent run ends with (F6.1): ``.ghiw/outcome.json``."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Literal

_QUESTIONS: dict[str, Any] = {
    "type": "array",
    "items": {
        "type": "object",
        "additionalProperties": False,
        "required": ["text", "options", "recommendation"],
        "properties": {
            "text": {"type": "string"},
            "options": {"type": "array", "items": {"type": "string"}},
            "recommendation": {"type": "string"},
        },
    },
}

OutcomeKind = Literal["done", "needs-input", "impossible", "blocked"]
_KINDS: tuple[OutcomeKind, ...] = ("done", "needs-input", "impossible", "blocked")
"""``blocked``: this machine, not the issue, stops the work (a missing tool, a broken PATH). It
stays with the operator: nothing is posted to the issue."""

OUTCOME_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "outcome",
        "summary",
        "scenarios",
        "questions",
        "labels",
        "restatement",
        "subIssues",
        "threads",
        "waitFor",
        "bundle",
    ],
    "properties": {
        "outcome": {"type": "string", "enum": list(_KINDS)},
        "summary": {"type": "string"},
        "scenarios": {"type": "array", "items": {"type": "string"}},
        "labels": {"type": "array", "items": {"type": "string"}},
        "restatement": {"type": "string"},
        "waitFor": {"type": "integer"},
        "questions": _QUESTIONS,
        "bundle": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["issue", "fits", "reason", "restatement", "labels", "questions"],
                "properties": {
                    "issue": {"type": "integer"},
                    "fits": {"type": "boolean"},
                    "reason": {"type": "string"},
                    "restatement": {"type": "string"},
                    "labels": {"type": "array", "items": {"type": "string"}},
                    "questions": _QUESTIONS,
                },
            },
        },
        "threads": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "reply", "resolved"],
                "properties": {
                    "id": {"type": "string"},
                    "reply": {"type": "string"},
                    "resolved": {"type": "boolean"},
                },
            },
        },
        "subIssues": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["title", "body", "scenarios"],
                "properties": {
                    "title": {"type": "string"},
                    "body": {"type": "string"},
                    "scenarios": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
    },
}
"""Strict enough for structured output (every property required, nothing additional)."""


class OutcomeError(ValueError):
    """The outcome file is missing, not JSON, or breaks the contract."""


@dataclass(frozen=True, slots=True)
class Question:
    text: str
    options: tuple[str, ...]
    recommendation: str


@dataclass(frozen=True, slots=True)
class SubIssue:
    """One independent part of a large issue, to be worked as an issue of its own (F4.6)."""

    title: str
    body: str
    scenarios: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ThreadAnswer:
    """The reply to one unresolved review thread of a pull request, and whether the change
    settles it (F16.8)."""

    id: str
    reply: str
    resolved: bool


@dataclass(frozen=True, slots=True)
class BundleAnswer:
    """Whether another issue can be worked together with the one of the run, and why (F4.8). Once
    the work has begun, one that does not fit leaves the bundle (F4.9)."""

    issue: int
    fits: bool
    reason: str = ""
    restatement: str = ""
    """The candidate in the agent's own words; without one it does not fit."""
    labels: tuple[str, ...] = ()
    questions: tuple[Question, ...] = ()
    """What has to be answered on that issue first; with one it does not fit."""


def _parse_questions(data: dict[str, Any]) -> tuple[Question, ...]:
    return tuple(
        Question(
            text=str(question.get("text", "")),
            options=tuple(str(option) for option in question.get("options", [])),
            recommendation=str(question.get("recommendation", "")),
        )
        for question in data.get("questions") or []
    )


@dataclass(frozen=True, slots=True)
class Outcome:
    kind: OutcomeKind
    summary: str
    scenarios: tuple[str, ...] = ()
    questions: tuple[Question, ...] = ()
    labels: tuple[str, ...] = ()
    """Labels the agent chose from the repository's existing set, for an unlabelled issue (F4.1)."""
    restatement: str = ""
    """The issue in the agent's own words, measurable (F4.5); asked for by the understanding run."""
    sub_issues: tuple[SubIssue, ...] = ()
    """Independent parts the understanding run split a large issue into (F4.6); empty: no split."""
    threads: tuple[ThreadAnswer, ...] = ()
    """On a pull request, the answer to each unresolved review thread it was given (F16.8)."""
    wait_for: int | None = None
    """The open pull request a new issue has to wait for (F4.7); 0 in the file means none."""
    bundle: tuple[BundleAnswer, ...] = ()
    """What the understanding run says of the issues that may be worked with this one (F4.8)."""

    @staticmethod
    def parse(text: str) -> Outcome:
        try:
            data = json.loads(text)
        except json.JSONDecodeError as error:
            raise OutcomeError(f"outcome is not JSON: {error}") from None
        if not isinstance(data, dict):
            raise OutcomeError("outcome must be a JSON object")

        kind = data.get("outcome")
        if kind not in _KINDS:
            raise OutcomeError(f"outcome must be one of {', '.join(_KINDS)}, not {kind!r}")
        summary = data.get("summary")
        if not isinstance(summary, str) or not summary.strip():
            raise OutcomeError("outcome needs a non-empty summary")

        questions = _parse_questions(data)
        if kind == "needs-input" and not questions:
            raise OutcomeError("a needs-input outcome must ask at least one question")

        scenarios = tuple(str(scenario) for scenario in data.get("scenarios") or [])
        labels = tuple(str(label) for label in data.get("labels") or [])
        sub_issues = tuple(
            SubIssue(
                title=str(entry.get("title") or "").strip(),
                body=str(entry.get("body") or "").strip(),
                scenarios=tuple(str(scenario) for scenario in entry.get("scenarios") or []),
            )
            for entry in data.get("subIssues") or []
        )
        if any(not sub.title for sub in sub_issues):
            raise OutcomeError("every sub-issue needs a title")
        threads = tuple(
            ThreadAnswer(
                id=str(entry.get("id") or "").strip(),
                reply=str(entry.get("reply") or "").strip(),
                resolved=bool(entry.get("resolved")),
            )
            for entry in data.get("threads") or []
        )
        if any(not answer.id or not answer.reply for answer in threads):
            raise OutcomeError("every thread answer needs the thread's id and a reply")
        wait_for = data.get("waitFor") or 0
        if type(wait_for) is not int or wait_for < 0:
            raise OutcomeError("waitFor must be the number of a pull request, or 0")
        bundle = []
        for entry in data.get("bundle") or []:
            number = entry.get("issue")
            if type(number) is not int:
                raise OutcomeError("every entry of bundle needs the number of its issue")
            asked = _parse_questions(entry)
            bundle.append(
                BundleAnswer(
                    issue=number,
                    fits=entry.get("fits") is True and not asked,
                    reason=str(entry.get("reason") or "").strip(),
                    restatement=str(entry.get("restatement") or "").strip(),
                    labels=tuple(str(label) for label in entry.get("labels") or []),
                    questions=asked,
                )
            )
        return Outcome(
            kind=kind,
            summary=summary,
            scenarios=scenarios,
            questions=questions,
            labels=labels,
            restatement=str(data.get("restatement") or "").strip(),
            sub_issues=sub_issues,
            threads=threads,
            wait_for=wait_for or None,
            bundle=tuple(bundle),
        )
