"""F14.21: the model names and effort levels each agent kind accepts, from its vendor's own CLI."""

from __future__ import annotations

import pytest

from github_issue_worker.domain.agent_options import effort_levels, known_models


def test_given_claude_when_asked_for_its_effort_levels_then_they_are_claude_code_s_own() -> None:
    # `claude --help` (Claude Code 2.1.332): --effort <level> (low, medium, high, xhigh, max)
    assert effort_levels("claude") == ("low", "medium", "high", "xhigh", "max")


def test_given_codex_when_asked_for_its_effort_levels_then_they_are_codex_s_own() -> None:
    # Codex 0.160.0: model_reasoning_effort, its configuration enum
    assert effort_levels("codex") == ("minimal", "low", "medium", "high", "xhigh", "max", "ultra")


@pytest.mark.parametrize("agent", ["antigravity", "opencode", "command", "remote", "unknown"])
def test_given_an_agent_without_an_effort_option_then_it_has_no_levels(agent: str) -> None:
    assert effort_levels(agent) == ()


def test_given_claude_then_its_known_models_are_its_aliases() -> None:
    assert known_models("claude") == ("fable", "opus", "sonnet", "haiku")


def test_given_codex_then_its_known_models_are_listed_slugs() -> None:
    models = known_models("codex")
    assert "gpt-6.1-sol" in models
    assert len(models) == len(set(models))


@pytest.mark.parametrize("agent", ["antigravity", "opencode", "command", "remote", "unknown"])
def test_given_an_agent_without_a_model_list_then_nothing_is_suggested(agent: str) -> None:
    assert known_models(agent) == ()
