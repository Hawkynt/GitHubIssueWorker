"""F14.21 in a real browser: switching the agent switches the model and effort lists."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from playwright.sync_api import Browser, Page, sync_playwright

from github_issue_worker.domain.agent_options import effort_levels, known_models
from github_issue_worker.ui.demo import DemoBackend
from github_issue_worker.ui.server import UiServer, free_port

pytestmark = pytest.mark.os_integration  # needs a browser installed on the host


@pytest.fixture(scope="module")
def server() -> Iterator[UiServer]:
    running = UiServer(DemoBackend(), "127.0.0.1", free_port())
    assert running.start()
    yield running
    running.stop()


@pytest.fixture(scope="module")
def browser() -> Iterator[Browser]:
    with sync_playwright() as playwright:
        launched = playwright.chromium.launch()
        yield launched
        launched.close()


@pytest.fixture
def page(browser: Browser, server: UiServer) -> Iterator[Page]:
    opened = browser.new_page(reduced_motion="reduce")
    opened.goto(server.url + "/workers/new")
    yield opened
    opened.close()


def efforts(page: Page) -> list[str]:
    return page.eval_on_selector_all("#f-effort option", "all => all.map((o) => o.value)")


def models(page: Page) -> list[str]:
    return page.eval_on_selector_all("#f-model-list option", "all => all.map((o) => o.value)")


def test_given_the_add_page_when_codex_is_picked_then_codex_s_lists_are_offered(
    page: Page,
) -> None:
    assert efforts(page) == ["", *effort_levels("claude")]
    page.select_option("#f-agent", "codex")
    assert efforts(page) == ["", *effort_levels("codex")]
    assert models(page) == list(known_models("codex"))


def test_given_a_chosen_effort_when_the_agent_changes_then_a_level_both_know_stays_chosen(
    page: Page,
) -> None:
    page.select_option("#f-effort", "high")
    page.select_option("#f-agent", "codex")
    assert page.input_value("#f-effort") == "high"


def test_given_an_agent_without_efforts_when_picked_then_only_default_and_a_note_remain(
    page: Page,
) -> None:
    page.select_option("#f-agent", "antigravity")
    assert efforts(page) == [""]
    assert "ignores the effort" in page.inner_text("#f-effort-help")
    assert models(page) == []


def test_given_claudelocal_when_picked_then_the_effort_is_ignored(page: Page) -> None:
    page.select_option("#f-installation-type", "claudelocal")
    assert efforts(page) == [""]
