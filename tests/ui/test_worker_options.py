"""F14.21: the worker page offers the agent's known models and exactly its effort levels."""

from __future__ import annotations

import json
import re
from html import unescape

import pytest
from fastapi.testclient import TestClient

from github_issue_worker.configuration import dump
from github_issue_worker.domain.agent_options import effort_levels, known_models
from github_issue_worker.ui.app import create_app
from github_issue_worker.ui.demo import DemoBackend


@pytest.fixture
def backend() -> DemoBackend:
    return DemoBackend()


@pytest.fixture
def client(backend: DemoBackend) -> TestClient:
    return TestClient(create_app(backend))


def effort_select(html: str) -> str:
    match = re.search(r'<select id="f-effort" name="effort"[^>]*>(.*?)</select>', html, re.DOTALL)
    assert match, "the worker page has an effort selection"
    return match.group(1)


def options(select: str) -> list[str]:
    return re.findall(r'<option value="([^"]*)"', select)


def selected(select: str) -> str | None:
    match = re.search(r'<option value="([^"]*)" selected', select)
    return match.group(1) if match else None


def suggested_models(html: str) -> list[str]:
    match = re.search(r'<datalist id="f-model-list">(.*?)</datalist>', html, re.DOTALL)
    assert match, "the model field has a list of suggestions"
    return re.findall(r'<option value="([^"]*)"', match.group(1))


def test_given_a_claude_worker_when_its_page_renders_then_the_model_suggests_claude_s_models(
    client: TestClient,
) -> None:
    html = client.get("/workers/claude").text
    assert re.search(
        r'<input type=text id="f-model" name="model" value="opus"[^>]* list="f-model-list"', html
    )
    assert suggested_models(html) == list(known_models("claude"))


def test_given_a_codex_worker_when_its_page_renders_then_the_model_suggests_codex_s_models(
    client: TestClient,
) -> None:
    assert suggested_models(client.get("/workers/codex").text) == list(known_models("codex"))


def test_given_a_claude_worker_when_its_page_renders_then_effort_offers_exactly_its_levels(
    client: TestClient,
) -> None:
    select = effort_select(client.get("/workers/claude").text)
    assert options(select) == ["", *effort_levels("claude")]
    assert selected(select) == "high"  # the demo's claude worker runs at high


def test_given_a_codex_worker_without_an_effort_then_default_is_selected(
    client: TestClient,
) -> None:
    select = effort_select(client.get("/workers/codex").text)
    assert options(select) == ["", *effort_levels("codex")]
    assert selected(select) in (None, "")


def test_given_the_add_page_then_the_lists_follow_the_first_agent_and_carry_every_agent_s(
    client: TestClient,
) -> None:
    html = client.get("/workers/new").text
    assert options(effort_select(html)) == ["", *effort_levels("claude")]
    levels = re.search(r'data-levels="([^"]*)"', html)
    models = re.search(r'data-models="([^"]*)"', html)
    assert levels and models
    assert json.loads(unescape(levels.group(1)))["codex"] == list(effort_levels("codex"))
    assert json.loads(unescape(models.group(1)))["codex"] == list(known_models("codex"))
    assert "f-agent" in html.split("data-levels", 1)[1]  # the script follows the agent choice


@pytest.mark.parametrize("name", ["antigravity", "opencode", "local"])
def test_given_a_worker_whose_agent_has_no_effort_option_then_the_page_says_it_is_ignored(
    client: TestClient, name: str
) -> None:
    html = client.get(f"/workers/{name}").text
    assert options(effort_select(html)) == [""]
    assert "ignores the effort" in html


def test_given_a_worker_saved_with_a_model_and_an_effort_then_both_are_stored(
    client: TestClient, backend: DemoBackend
) -> None:
    form = {
        "name": "codex",
        "agent": "codex",
        "account": "openai-plus",
        "priority": "2",
        "model": "gpt-6-luna",
        "effort": "xhigh",
        "installation.type": "claudecodeportable",
        "installation.profile": "ChatGPTCodex",
    }
    client.post("/workers/codex", data=form)
    codex = next(w for w in backend.config().workers if w.name == "codex")
    assert (codex.model, codex.effort) == ("gpt-6-luna", "xhigh")
    assert selected(effort_select(client.get("/workers/codex").text)) == "xhigh"


def test_given_a_typed_model_outside_the_suggestions_then_it_is_kept(
    client: TestClient, backend: DemoBackend
) -> None:
    form = {
        "name": "claude",
        "agent": "claude",
        "account": "anthropic-max",
        "model": "claude-opus-5-5",
        "installation.type": "claudecodeportable",
        "installation.profile": "default",
    }
    client.post("/workers/claude", data=form)
    assert (
        next(w for w in backend.config().workers if w.name == "claude").model == "claude-opus-5-5"
    )


def test_given_model_and_effort_left_at_default_then_neither_is_written(
    client: TestClient, backend: DemoBackend
) -> None:
    form = {
        "name": "claude",
        "agent": "claude",
        "account": "anthropic-max",
        "model": "",
        "effort": "",
        "installation.type": "claudecodeportable",
        "installation.profile": "default",
    }
    client.post("/workers/claude", data=form)
    saved = json.loads(dump(backend.config()))
    claude = next(w for w in saved["workers"] if w["name"] == "claude")
    assert "model" not in claude and "effort" not in claude


def test_given_an_effort_the_agent_does_not_know_then_the_save_is_refused(
    client: TestClient, backend: DemoBackend
) -> None:
    form = {
        "name": "claude",
        "agent": "claude",
        "account": "anthropic-max",
        "effort": "ultra",
        "installation.type": "claudecodeportable",
        "installation.profile": "default",
    }
    response = client.post("/workers/claude", data=form)
    assert response.status_code == 422 and "claude knows the efforts" in response.text
    assert next(w for w in backend.config().workers if w.name == "claude").effort == "high"
