from __future__ import annotations

import re
from dataclasses import replace
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from github_issue_worker.configuration import (
    AccountSettings,
    AreaSettings,
    Configuration,
    OwnerSettings,
    RepositorySettings,
    WorkerSettings,
)
from github_issue_worker.ui import pages
from github_issue_worker.ui.app import create_app
from github_issue_worker.ui.demo import DemoBackend
from github_issue_worker.ui.pages import STYLE


@pytest.fixture
def backend() -> DemoBackend:
    return DemoBackend()


@pytest.fixture
def client(backend: DemoBackend) -> TestClient:
    return TestClient(create_app(backend))


def names(html: str) -> set[str]:
    return set(re.findall(r'name="([^"]+)"', html))


def schema_paths(model: type[BaseModel], prefix: str = "") -> set[str]:
    found: set[str] = set()
    for name, info in model.model_fields.items():
        alias = info.alias or name
        annotation = info.annotation
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            found |= schema_paths(annotation, f"{prefix}{alias}.")
        else:
            found.add(f"{prefix}{alias}")
    return found


def test_every_page_renders(client: TestClient) -> None:
    for path in (
        "/",
        "/workers",
        "/workers/claude/log",
        "/repositories",
        "/fleet",
        "/settings",
        "/workers/new",
        "/workers/claude",
        "/issues/acme/telemetry-gateway/214",
    ):
        response = client.get(path)
        assert response.status_code == 200, path
        assert "<nav>" in response.text


def test_the_workers_page_shows_who_works_what_on_which_model_and_step(client: TestClient) -> None:
    html = client.get("/workers").text
    assert "Claude Opus 5.5" in html and "GPT 6.1 Sol" in html
    assert "#214 Retry uploads after a gateway timeout" in html
    assert 'class="now" aria-current="step">verify<' in html
    assert "issue/214-retry-uploads-after-a-gateway-timeout" in html
    assert "~/.cache/GitHubIssueWorker/acme/telemetry-gateway/issues/214" in html
    assert "Usage limit" in html and "opencode is not on PATH" in html
    assert "model shown after its first run" in html  # opencode has never run


def test_live_fragments_carry_only_the_changing_part(client: TestClient) -> None:
    fragment = client.get("/workers?fragment=1").text
    assert "<nav>" not in fragment and "Claude Opus 5.5" in fragment
    assert "laptop-01ab</span>" in client.get("/fleet?fragment=1").text


def test_every_configuration_key_has_a_field_on_some_page(client: TestClient) -> None:
    # F14.8: a key added to the schema without a UI field fails here.
    settings = names(client.get("/settings").text)
    worker = names(client.get("/workers/claude").text)
    repository = names(client.get("/repositories").text)
    top = schema_paths(Configuration) - {"workers", "repositories", "accounts"}
    assert top - settings == set()
    worker_keys = schema_paths(WorkerSettings) - {"installation"}
    assert worker_keys - worker == set()
    assert {
        "installation.type",
        "installation.path",
        "installation.env",
        "installation.root",
        "installation.profile",
    } <= worker
    assert schema_paths(RepositorySettings) - {"areas"} - repository == set()
    assert schema_paths(OwnerSettings) - repository == set()
    assert {f"areas[0].{path}" for path in schema_paths(AreaSettings)} <= repository
    assert "accounts[0].name" in settings
    assert {f"accounts[0].{path}" for path in schema_paths(AccountSettings)} <= settings
    assert not any("maxConcurrentRuns" in name for name in settings)


def test_saving_settings_writes_only_what_changed(client: TestClient, backend: DemoBackend) -> None:
    form = _settings_form(client)
    form["pollInterval"] = "00:02:30"
    response = client.post("/settings", data=form, follow_redirects=False)
    assert response.status_code == 303
    config = backend.config()
    assert config.poll_interval.total_seconds() == 150
    assert not config.fleet.is_set("claim_grace")
    assert "local-gpu" in config.accounts


def test_an_invalid_setting_is_refused_with_its_path(
    client: TestClient, backend: DemoBackend
) -> None:
    before = backend.config()
    form = _settings_form(client)
    form["fleet.claimValidity"] = "a week"
    response = client.post("/settings", data=form)
    assert response.status_code == 422
    assert "fleet.claimValidity" in response.text and "Not saved." in response.text
    assert 'value="a week"' in response.text  # what was typed stays in the form
    assert backend.config() is before


def test_the_token_is_write_only(client: TestClient) -> None:
    form = _settings_form(client)
    form["ui.token"] = "s3cret-value"
    form["ui.bind"] = "0.0.0.0"
    client.post("/settings", data=form)
    html = client.get("/settings?token=s3cret-value").text
    assert "s3cret-value" not in html


def test_a_non_loopback_bind_without_a_token_is_refused(client: TestClient) -> None:
    form = _settings_form(client)
    form["ui.bind"] = "0.0.0.0"
    response = client.post("/settings", data=form)
    assert response.status_code == 422 and "ui.token" in response.text


def test_with_a_token_every_request_must_carry_it(client: TestClient, backend: DemoBackend) -> None:
    form = _settings_form(client)
    form["ui.token"] = "s3cret-value"
    client.post("/settings", data=form)
    fresh = TestClient(create_app(backend))
    assert fresh.get("/").status_code == 401
    assert fresh.get("/?token=wrong").status_code == 401
    assert fresh.get("/?token=s3cret-value").status_code == 200
    assert fresh.get("/fleet").status_code == 200  # the cookie carries it from now on


def test_adding_a_repository_checks_push_access(client: TestClient, backend: DemoBackend) -> None:
    response = client.post(
        "/repositories/add",
        data={"repository": "https://github.com/acme/new-thing"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "acme/new-thing" in {r.repository for r in backend.config().named}

    refused = client.post("/repositories/add", data={"repository": "someone-else/thing"})
    assert refused.status_code == 422 and "cannot push" in refused.text
    assert "someone-else/thing" not in {r.repository for r in backend.config().named}


def test_the_add_box_suggests_owners_then_their_unwatched_repositories(
    client: TestClient,
) -> None:
    # F14.16: the demo can push to acme/*, acme-labs/* and hana-ito/*; acme/design-tokens and two
    # more acme repositories are watched already.
    owners = client.get("/repositories/suggest", params={"q": "ac"})
    assert owners.status_code == 200
    assert owners.json() == {"kind": "owner", "items": ["acme", "acme-labs"]}
    repositories = client.get("/repositories/suggest", params={"q": "acme/"}).json()
    assert repositories["kind"] == "repository"
    assert "acme/ingest-worker" in repositories["items"]
    assert "acme/design-tokens" not in repositories["items"]
    assert client.get("/repositories/suggest", params={"q": "ACME/ing"}).json()["items"] == [
        "acme/ingest-worker"
    ]
    assert client.get("/repositories/suggest", params={"q": "someone-else/"}).json()["items"] == []
    assert client.get("/repositories/suggest").json() == {"kind": "owner", "items": []}


def test_the_add_box_is_a_combobox_that_free_text_still_works_in(client: TestClient) -> None:
    html = client.get("/repositories").text
    box = re.search(r"<input id=repository[^>]*>", html)
    assert box is not None
    for attribute in ("role=combobox", "aria-autocomplete=list", "aria-controls=repository-list"):
        assert attribute in box.group(0)
    assert "autocomplete=off" in box.group(0) and "required" in box.group(0)
    assert "<ul id=repository-list role=listbox" in html
    assert "/repositories/suggest" in html


def test_a_suggested_repository_is_added_through_the_verified_add(
    client: TestClient, backend: DemoBackend
) -> None:
    picked = client.get("/repositories/suggest", params={"q": "hana-ito/"}).json()["items"][0]
    response = client.post("/repositories/add", data={"repository": picked}, follow_redirects=False)
    assert response.status_code == 303
    assert picked in {r.repository for r in backend.config().named}
    assert (
        picked not in client.get("/repositories/suggest", params={"q": "hana-ito/"}).json()["items"]
    )


def test_with_a_token_the_suggestions_need_it_too(client: TestClient, backend: DemoBackend) -> None:
    form = _settings_form(client)
    form["ui.token"] = "s3cret-value"
    client.post("/settings", data=form)
    fresh = TestClient(create_app(backend))
    assert fresh.get("/repositories/suggest", params={"q": "ac"}).status_code == 401
    allowed = fresh.get("/repositories/suggest", params={"q": "ac", "token": "s3cret-value"})
    assert allowed.status_code == 200 and allowed.json()["items"] == ["acme", "acme-labs"]


def test_repository_overrides_and_removal(client: TestClient, backend: DemoBackend) -> None:
    client.post("/repositories/save", data={"repository": "acme/design-tokens", "test": "npm test"})
    saved = next(r for r in backend.config().named if r.repository == "acme/design-tokens")
    assert saved.test == "npm test" and saved.mode is None
    client.post("/repositories/remove", data={"repository": "acme/design-tokens"})
    assert "acme/design-tokens" not in {r.repository for r in backend.config().named}


def test_given_an_override_when_saved_then_untouched_switches_stay_unset(
    client: TestClient, backend: DemoBackend
) -> None:
    client.post("/repositories/save", data={"repository": "acme/design-tokens", "test": "npm test"})
    saved = next(r for r in backend.config().named if r.repository == "acme/design-tokens")
    assert saved.model_fields_set == {"repository", "test"}
    client.post(
        "/repositories/save",
        data={"repository": "acme/design-tokens", "issues": "false", "processBacklog": "true"},
    )
    saved = next(r for r in backend.config().named if r.repository == "acme/design-tokens")
    assert (saved.issues, saved.process_backlog, saved.split_issues) == (False, True, None)


def test_given_an_unwatched_repository_when_overridden_then_it_is_not_added_unverified(
    client: TestClient, backend: DemoBackend
) -> None:
    before = backend.config()
    client.post("/repositories/save", data={"repository": "someone-else/thing", "test": "x"})
    assert backend.config() == before


def test_an_owner_is_added_edited_and_removed(client: TestClient, backend: DemoBackend) -> None:
    refused = client.post("/repositories/owner/add", data={"owner": "nobody"})
    assert refused.status_code == 422 and "nobody" in refused.text
    invalid = client.post("/repositories/owner/add", data={"owner": "not an owner"})
    assert invalid.status_code == 422

    for spelt in ("hana-ito", "Hana-Ito"):  # an owner has one entry
        added = client.post(
            "/repositories/owner/add", data={"owner": spelt}, follow_redirects=False
        )
        assert added.status_code == 303
    assert [owner.owner for owner in backend.config().owners] == ["acme-labs", "hana-ito"]
    assert "hana-ito/dotfiles" in {r.name for r in backend.snapshot().repositories}

    client.post(
        "/repositories/owner/save",
        data={"owner": "hana-ito", "except": "dotfiles", "mode": "labeled"},
    )
    saved = backend.config().owners[1]
    assert (saved.except_, saved.mode, saved.issues) == (["dotfiles"], "labeled", None)
    assert "hana-ito/dotfiles" not in {r.name for r in backend.snapshot().repositories}
    bad = client.post("/repositories/owner/save", data={"owner": "hana-ito", "except": "a/b"})
    assert bad.status_code == 422 and "except" in bad.text

    client.post("/repositories/owner/remove", data={"owner": "hana-ito"})
    assert [owner.owner for owner in backend.config().owners] == ["acme-labs"]


def test_a_repository_of_a_watched_owner_gets_its_own_entry_or_is_excepted(
    client: TestClient, backend: DemoBackend
) -> None:
    name = "acme-labs/edge-cache"
    client.post("/repositories/save", data={"repository": name})
    assert name not in {r.repository for r in backend.config().named}  # nothing to override
    client.post("/repositories/save", data={"repository": name, "test": "make test"})
    assert next(r for r in backend.config().named if r.repository == name).test == "make test"
    client.post("/repositories/remove", data={"repository": name})
    assert name not in {r.repository for r in backend.config().named}
    assert "edge-cache" in backend.config().owners[0].except_
    assert name not in {r.name for r in backend.snapshot().repositories}


def test_given_unset_switches_when_overrides_are_saved_then_the_defaults_still_apply(
    client: TestClient, backend: DemoBackend
) -> None:
    html = client.get("/repositories").text
    assert '<option value="" selected>default (true)</option>' in html
    # What a browser sends for a form nobody touched but for one field.
    untouched = {"issues": "", "pullRequests": "", "splitIssues": "false", "test": "npm test"}
    client.post("/repositories/save", data={"repository": "acme/design-tokens", **untouched})
    saved = next(r for r in backend.config().named if r.repository == "acme/design-tokens")
    assert (saved.issues, saved.pull_requests, saved.split_issues) == (None, None, False)
    client.post("/repositories/save", data={"repository": "acme/design-tokens", "splitIssues": ""})
    saved = next(r for r in backend.config().named if r.repository == "acme/design-tokens")
    assert saved.split_issues is None and saved.issues is None


def _area_form(**fields: str) -> dict[str, str]:
    return {"repository": "acme/design-tokens", **{f"areas[0].{k}": v for k, v in fields.items()}}


def _areas_of(backend: DemoBackend, name: str = "acme/design-tokens") -> list[AreaSettings]:
    return next(r.areas for r in backend.config().named if r.repository == name)


def test_an_area_can_be_added_edited_and_removed(client: TestClient, backend: DemoBackend) -> None:
    client.post(
        "/repositories/save",
        data=_area_form(
            label=" area:ui ",
            paths="src/ui/**, docs/*",
            worker="claude",
            instructions="One.\r\nTwo.",
            maxActiveIssues="2",
        )
        | {"areas[1].label": "", "areas[1].instructions": ""},
    )
    (area,) = _areas_of(backend)
    assert (area.label, area.paths, area.worker) == ("area:ui", ["src/ui/**", "docs/*"], "claude")
    assert (area.instructions, area.max_active_issues) == ("One.\nTwo.", 2)
    html = client.get("/repositories").text
    assert ">One.\nTwo.</textarea>" in html and 'name="areas[1].label"' in html

    client.post("/repositories/save", data=_area_form(label="area:ui"))
    (area,) = _areas_of(backend)
    assert area.model_dump(exclude_unset=True) == {"label": "area:ui"}

    client.post("/repositories/save", data={"repository": "acme/design-tokens", "test": "x"})
    assert len(_areas_of(backend)) == 1  # a form without the areas leaves them alone

    client.post("/repositories/save", data=_area_form(label="area:ui", remove="true"))
    assert _areas_of(backend) == []


def test_an_area_gives_a_repository_of_a_watched_owner_its_own_entry(
    client: TestClient, backend: DemoBackend
) -> None:
    name = "acme-labs/edge-cache"
    blank = {"repository": name, "areas[0].label": ""}
    client.post("/repositories/save", data=blank)
    assert name not in {r.repository for r in backend.config().named}
    client.post("/repositories/save", data=blank | {"areas[0].label": "area:ui"})
    assert [area.label for area in _areas_of(backend, name)] == ["area:ui"]


def test_an_area_without_a_label_is_refused_with_its_path(
    client: TestClient, backend: DemoBackend
) -> None:
    refused = client.post("/repositories/save", data=_area_form(label="", instructions="Hi."))
    assert refused.status_code == 422
    assert "repositories[2].areas[0].label" in refused.text
    assert _areas_of(backend) == []


def test_an_area_follows_its_preferred_worker_when_it_is_renamed_or_removed(
    client: TestClient, backend: DemoBackend
) -> None:
    client.post("/repositories/save", data=_area_form(label="area:ui", worker="copilot"))
    form = {"name": "pilot", "agent": "copilot", "account": "github-copilot"}
    renamed = client.post("/workers/copilot", data=form, follow_redirects=False)
    assert renamed.status_code == 303
    assert [area.worker for area in _areas_of(backend)] == ["pilot"]
    removed = client.post("/workers/pilot/remove", follow_redirects=False)
    assert removed.status_code == 303
    assert [area.worker for area in _areas_of(backend)] == [None]


def test_workers_can_be_added_edited_paused_and_removed(
    client: TestClient, backend: DemoBackend
) -> None:
    client.post("/workers/add-detected", data={"index": "0"})
    assert "codex-2" in {w.name for w in backend.config().workers}

    form = {
        "name": "codex-2",
        "agent": "codex",
        "account": "openai-plus",
        "priority": "4",
        "model": "gpt-6.1-sol",
        "installation.type": "path",
    }
    client.post("/workers/codex-2", data=form)
    edited = next(w for w in backend.config().workers if w.name == "codex-2")
    assert (edited.priority, edited.model, edited.installation.type) == (4, "gpt-6.1-sol", "path")

    client.post("/workers/local/pause")
    assert "Paused" in client.get("/workers").text
    client.post("/workers/codex-2/remove")
    assert "codex-2" not in {w.name for w in backend.config().workers}


def test_a_command_worker_with_limit_patterns_and_exit_codes_is_saved_from_its_page(
    client: TestClient, backend: DemoBackend
) -> None:
    form = {
        "name": "mycli",
        "agent": "command",
        "account": "openai-plus",
        "command": "mycli, --message, {prompt}",
        "limitPatterns": "quota exceeded, rate.?limit",
        "limitExitCodes": "75, 3",
        "installation.type": "path",
    }
    client.post("/workers/new", data=form)
    saved = next(w for w in backend.config().workers if w.name == "mycli")
    assert saved.command == ["mycli", "--message", "{prompt}"]
    assert saved.limit_patterns == ["quota exceeded", "rate.?limit"]
    assert saved.limit_exit_codes == [75, 3]
    assert "75, 3" in client.get("/workers/mycli").text


def test_given_a_copilot_worker_when_saved_from_its_page_then_model_and_effort_are_kept(
    client: TestClient, backend: DemoBackend
) -> None:
    form = {
        "name": "copilot-2",
        "agent": "copilot",
        "account": "openai-plus",
        "model": "gpt-6-luna",
        "effort": "high",
        "installation.type": "path",
    }
    client.post("/workers/new", data=form)
    saved = next(w for w in backend.config().workers if w.name == "copilot-2")
    assert (saved.agent, saved.model, saved.effort) == ("copilot", "gpt-6-luna", "high")
    page = client.get("/workers/copilot-2").text
    assert 'name="effort"' in page and "xhigh" in page


def test_an_invalid_worker_is_refused(client: TestClient) -> None:
    form = {
        "name": "x",
        "agent": "claude",
        "account": "no-such-account",
        "installation.type": "path",
    }
    response = client.post("/workers/new", data=form)
    assert response.status_code == 422 and "no account" in response.text


def test_releasing_another_managers_claim_needs_typed_confirmation(client: TestClient) -> None:
    wrong = client.post(
        "/claims/release", data={"repository": "acme/billing-cli", "issue": "91", "confirm": "yes"}
    )
    assert wrong.status_code == 422
    right = client.post(
        "/claims/release",
        data={"repository": "acme/billing-cli", "issue": "91", "confirm": "acme/billing-cli#91"},
        follow_redirects=False,
    )
    assert right.status_code == 303


def test_saving_only_the_width_of_a_segment_keeps_its_default_hue(
    client: TestClient, backend: DemoBackend
) -> None:
    form = _settings_form(client)
    form["modelColors.anthropic.width"] = "120"
    client.post("/settings", data=form)
    anthropic = backend.config().model_colors.anthropic
    assert (anthropic.hue, anthropic.width) == (Configuration().model_colors.anthropic.hue, 120)
    assert 'name="modelColors.anthropic.hue" value="70"' in client.get("/settings").text


def test_saving_only_the_hue_of_a_segment_keeps_its_default_width(
    client: TestClient, backend: DemoBackend
) -> None:
    form = _settings_form(client)
    form["modelColors.google.hue"] = "200"
    client.post("/settings", data=form)
    google = backend.config().model_colors.google
    assert (google.hue, google.width) == (200, Configuration().model_colors.google.width)


def _settings_form(client: TestClient) -> dict[str, str]:
    """The settings form as a browser would submit it unchanged."""
    html = client.get("/settings").text
    form: dict[str, str] = {}
    for tag in re.findall(r"<(?:input|select|textarea)[^>]*>(?:[^<]*</textarea>)?", html):
        name = re.search(r'name="([^"]+)"', tag)
        if not name:
            continue
        if "type=checkbox" in tag:
            if " checked" in tag:
                form[name.group(1)] = "true"
            continue
        value = re.search(r'value="([^"]*)"', tag)
        form[name.group(1)] = value.group(1) if value else ""
    for select in re.finditer(r'<select[^>]*name="([^"]+)"[^>]*>(.*?)</select>', html, re.S):
        chosen = re.search(r'<option value="([^"]*)" selected', select.group(2))
        form[select.group(1)] = chosen.group(1) if chosen else ""
    return form


def test_the_issues_page_lists_open_issues_with_their_local_or_remote_worker(
    client: TestClient,
) -> None:
    html = client.get("/").text
    assert "<h1>Issues</h1>" in html
    assert "Retry uploads after a gateway timeout" in html  # worked here
    assert "Buffer metrics while offline" in html  # worked by another manager
    assert "Export statements as CSV" in html
    assert "Rename the colour tokens" in html  # nobody on it yet
    local = html[html.index("Retry uploads") : html.index("Retry uploads") + 1500]
    assert "this machine" in local and "Claude Opus 5.5" in local and "Stop &amp; release" in local
    remote = html[html.index("Buffer metrics") : html.index("Buffer metrics") + 1500]
    assert "laptop-01ab" in remote and "Stop &amp; release" not in remote
    assert "waiting for your answer" in html


def test_stop_and_release_kills_the_agent_and_frees_the_issue(
    client: TestClient, backend: DemoBackend
) -> None:
    response = client.post("/workers/claude/stop", follow_redirects=False)
    assert response.status_code == 303
    assert backend.stopped == ["claude"]
    assert "Paused" in client.get("/workers").text  # it takes nothing new until resumed


def test_stopping_an_idle_worker_says_so(client: TestClient) -> None:
    response = client.post("/workers/local/stop")
    assert response.status_code == 422 and "not working on an issue" in response.text


def test_the_log_page_shows_the_agents_chat(client: TestClient) -> None:
    html = client.get("/workers/claude/log").text
    assert "<h1>claude" in html and "#214" in html
    assert "uploads.py" in html  # a tool call
    assert "1 failed" in html  # its output
    assert "Retries now back off" in html  # a message
    assert "Retries now back off" in client.get("/workers/claude/log?fragment=1").text
    assert "has not run yet" in client.get("/workers/opencode/log").text


# --- F14.12: values not yet saved are marked ------------------------------------------------------


def _controls(html: str) -> dict[str, str]:
    """Each named control of the settings form, by name, as its opening tag."""
    form = html[html.index('action="/settings"') :]
    return {
        name.group(1): tag
        for tag in re.findall(r"<(?:input|select|textarea)[^>]*>", form)
        if (name := re.search(r'name="([^"]+)"', tag))
    }


def _marked(html: str) -> set[str]:
    return {
        name for name, tag in _controls(html).items() if re.search(r'class="[^"]*\bchanged\b', tag)
    }


def test_a_freshly_loaded_settings_page_marks_nothing_as_changed(client: TestClient) -> None:
    controls = _controls(client.get("/settings").text)
    assert _marked(client.get("/settings").text) == set()
    assert {name for name, tag in controls.items() if "data-saved=" not in tag} == set()
    assert 'data-saved="00:01:00"' in controls["pollInterval"]
    assert 'data-saved="local-gpu"' in controls["accounts[3].name"]


def test_the_settings_page_carries_the_script_that_marks_edited_values(
    client: TestClient,
) -> None:
    html = client.get("/settings").text
    assert "<script>" in html and "data-saved" in html and "changed" in html
    assert ".changed" in html  # the style that gives a marked value its own background


def test_a_refused_save_keeps_the_typed_values_marked_as_not_saved(
    client: TestClient,
) -> None:
    form = _settings_form(client)
    form["pollInterval"] = "00:02:30"
    form["fleet.claimValidity"] = "a week"
    response = client.post("/settings", data=form)
    assert response.status_code == 422
    assert _marked(response.text) == {"pollInterval", "fleet.claimValidity"}
    assert 'class="field error"' in response.text  # the error border stays as well


def test_a_successful_save_marks_nothing_as_changed(client: TestClient) -> None:
    form = _settings_form(client)
    form["pollInterval"] = "00:02:30"
    response = client.post("/settings", data=form)
    assert response.status_code == 200 and "Settings saved" in response.text
    assert _marked(response.text) == set()


def test_the_cockpit_reads_out_the_long_term_numbers(client: TestClient) -> None:
    html = client.get("/workers").text
    assert "<h1>Cockpit</h1>" in html and ">Cockpit</a>" in html
    for readout in (
        "Merged today",
        "Last 7 days",
        "All time",
        "Median time to merge",
        "Merge rate",
    ):
        assert readout in html, readout
    assert html.count('class="seg"') > 30  # the throughput and model-mix columns
    assert 'class="bar"' in html  # time to merge
    assert "Qwen3.8 Flash Next IQ3_S" in html and "Gemini 4 Argon (Medium)" in html
    assert html.count("<table") >= 4  # every chart can be read as a table


def test_the_cockpit_splits_by_model_agent_or_repository(client: TestClient) -> None:
    by_agent = client.get("/workers?by=agent&time=repository").text
    assert "aria-current=true>Agent<" in by_agent
    legend = (
        by_agent.split('id="throughput"', 1)[1].split('class="legend"', 1)[1].split("</ul>", 1)[0]
    )
    assert "antigravity" in legend and "Claude Opus 5.5" not in legend
    assert "acme/billing-cli" in by_agent.split('id="time"', 1)[1]
    assert client.get("/workers?by=nonsense").status_code == 422


def test_an_entitys_colour_survives_a_change_of_view(client: TestClient) -> None:
    def worn(html: str, name: str) -> str:
        found = re.search(rf'<li><i class=key style="--c:([^"]+)"></i>{re.escape(name)}<', html)
        assert found, name
        return found.group(1)

    month = client.get("/workers").text
    quarter = client.get("/workers?days=90").text
    assert worn(month, "GPT 6.1 Sol") == worn(quarter, "GPT 6.1 Sol")


def test_the_time_to_merge_bars_wear_their_models_colour(client: TestClient) -> None:
    """Scenario 6: the same model colours the time-to-merge bars wear come from the model."""
    html = client.get("/workers").text
    panel = html.split('id="time"', 1)[1].split("</section>", 1)[0]
    worn = re.search(r'<li><i class=key style="--c:([^"]+)"></i>GPT 6.1 Sol<', html)
    assert worn, "GPT 6.1 Sol"
    assert f"--c:{worn.group(1)}" in panel


def test_merged_over_time_draws_one_line_per_model_in_its_colour(client: TestClient) -> None:
    """Scenario 7: the running total of merges is drawn per model, each in its own colour."""
    panel = client.get("/workers").text.split('id="total"', 1)[1].split("</section>", 1)[0]
    assert panel.count('class="series-line"') >= 3
    for model in ("Claude Opus 5.5", "GPT 6.1 Sol", "Gemini 4 Argon (Medium)"):
        worn = re.search(rf'<li><i class=key style="--c:([^"]+)"></i>{re.escape(model)}<', panel)
        assert worn, model
        assert f"--c:{worn.group(1)}" in panel


def _total_panel(html: str) -> str:
    return html.split('id="total"', 1)[1].split("</section>", 1)[0]


def test_merged_over_time_shows_lines_and_an_unchecked_box_by_default(client: TestClient) -> None:
    """Scenario 1: without the parameter the panel keeps its lines and the box is unchecked."""
    panel = _total_panel(client.get("/workers").text)
    box = re.search(r"<input type=checkbox name=total value=stacked[^>]*>", panel)
    assert box and "checked" not in box.group(0)
    assert 'class="series-line"' in panel and 'class="band"' not in panel


def test_merged_over_time_stacks_the_totals_when_checked(client: TestClient) -> None:
    """Scenario 2: checked, the panel draws one band per model in its colour instead of lines."""
    panel = _total_panel(client.get("/workers?total=stacked").text)
    box = re.search(r"<input type=checkbox name=total value=stacked[^>]*>", panel)
    assert box and "checked" in box.group(0)
    assert 'class="series-line"' not in panel and panel.count('class="band"') >= 3
    for model in ("Claude Opus 5.5", "GPT 6.1 Sol", "Gemini 4 Argon (Medium)"):
        worn = re.search(rf'<li><i class=key style="--c:([^"]+)"></i>{re.escape(model)}<', panel)
        assert worn, model
        assert f'class="band" style="--c:{worn.group(1)}"' in panel


def test_the_stacked_total_ends_at_the_merged_count(client: TestClient) -> None:
    """Scenario 3: the last tooltip's total is the count the panel's sub-line names."""
    panel = _total_panel(client.get("/workers?total=stacked").text)
    merged = re.search(r"(\d+) issues\.</p>", panel)
    totals = [int(t) for t in re.findall(r"(\d+) in total", panel)]
    assert merged and max(totals) == int(merged.group(1))


def test_the_total_view_survives_the_other_switches_and_the_refresh(client: TestClient) -> None:
    """Scenario 6: switches and the live fragment keep the stacked view, and the box keeps them."""
    html = client.get("/workers?by=agent&days=90&time=repository&total=stacked").text
    assert 'href="?by=model&amp;days=90&amp;time=repository&amp;total=stacked"' in html
    panel = _total_panel(html)
    for name, value in (("by", "agent"), ("days", "90"), ("time", "repository")):
        assert f"<input type=hidden name={name} value={value}>" in panel
    fragment = client.get("/workers?total=stacked&fragment=1").text
    assert 'class="band"' in _total_panel(fragment)
    assert 'href="?by=agent&amp;days=30&amp;time=model"' in client.get("/workers").text


def test_an_unknown_total_view_is_refused(client: TestClient) -> None:
    """Scenario 7: an invalid view is refused like the other cockpit parameters."""
    assert client.get("/workers?total=pie").status_code == 422


def test_a_crew_lane_wears_its_model_colour_or_its_makers_default_hue(client: TestClient) -> None:
    """Scenario 8: the lane background follows the model, and the agent's maker while none is known."""
    html = client.get("/workers").text
    crew = html.split('aria-label="Crew"', 1)[1].split("</section>", 1)[0]
    worn = re.search(r'<li><i class=key style="--c:([^"]+)"></i>Claude Opus 5.5<', html)
    assert worn, "Claude Opus 5.5"
    assert f'class="lane" style="--lane:{worn.group(1)}"' in crew
    unknown = re.search(
        r'<div class="lane(?: waiting)?" style="--lane:(oklch\([^"]+\))"[^>]*>'
        r"<div><div class=name>opencode<",
        crew,
    )
    assert unknown, "a lane of a worker with no model yet"
    assert "oklch(" in unknown.group(1)


def test_a_waiting_lane_greys_out_and_keeps_its_models_hue(client: TestClient) -> None:
    """The feedback colours and the model colours meet: the lane stays gray and keeps its hue."""
    crew = client.get("/workers").text.split('aria-label="Crew"', 1)[1].split("</section>", 1)[0]
    waiting = re.search(
        r'<div class="lane waiting" style="--lane:(oklch\([^"]+\))"[^>]*>'
        r"<div><div class=name>antigravity<",
        crew,
    )
    assert waiting, "the lane of the crew that ran into its usage limit"
    rule = STYLE[STYLE.index(".lane.waiting {") :]
    rule = rule[: rule.index("}")]
    assert "background-color: var(--wait-soft)" in rule
    assert "var(--lane" in rule


def test_the_cockpit_fragment_keeps_the_chosen_view(client: TestClient) -> None:
    fragment = client.get("/workers?fragment=1&by=repository").text
    assert "<nav>" not in fragment and "acme/design-tokens" in fragment
    assert "Claude Opus 5.5" in fragment  # the crew lanes stay live too


def _square(html: str, repository: str) -> str:
    found = re.search(rf'<li><i class=key style="--c:([^"]+)"></i>{re.escape(repository)}<', html)
    assert found, repository
    return found.group(1)


def test_the_crew_shows_each_issue_as_a_square_coloured_by_its_repository(
    client: TestClient,
) -> None:
    html = client.get("/workers").text
    crew = html.split('aria-label="Crew"', 1)[1].split("</section>", 1)[0]
    gateway = _square(crew, "acme/telemetry-gateway")
    assert (
        f'<i class=square style="--c:{gateway}"'
        in crew.split("#214", 1)[0].rsplit("class=run", 1)[1]
    )
    assert 'href="https://github.com/acme/telemetry-gateway/issues/214"' in crew
    assert 'data-tip="Uploads to the gateway fail' in crew  # the description as tooltip
    assert 'action="/workers/claude/open"' in crew  # the worktree, named like its branch
    assert ">issue/214-retry-uploads-after-a-gateway-timeout<" in crew


def test_remote_workers_get_their_own_row_with_github_branch_links_and_no_controls(
    client: TestClient,
) -> None:
    crew = client.get("/workers").text.split('aria-label="Crew"', 1)[1].split("</section>", 1)[0]
    remote = crew.split('aria-label="Remote"', 1)[1]
    assert crew.count('aria-label="Remote"') == 1  # one row, a sub-row per issue held elsewhere
    assert len(re.findall(r'<div class=(?:"run(?: waiting)?"|run)>', remote)) == 2
    assert "laptop-01ab" in remote and "ci-runner-03" in remote
    assert "#219 Buffer metrics while offline" in remote
    assert (
        'href="https://github.com/acme/telemetry-gateway/tree/issue/219-buffer-metrics-while-offline"'
        in remote
    )
    assert "<button" not in remote and "/open" not in remote
    assert f'<i class=square style="--c:{_square(crew, "acme/billing-cli")}"' in remote


def test_opening_a_worktree_hands_it_to_the_file_manager(
    client: TestClient, backend: DemoBackend
) -> None:
    response = client.post("/workers/claude/open", headers={"referer": "http://testserver/workers"})
    assert response.status_code == 200 and backend.opened == ["claude"]
    assert "is not working on an issue" in client.post("/workers/local/open").text


def test_an_agent_added_twice_is_two_rows_each_running_one_issue(client: TestClient) -> None:
    # F12.11: no instances; each worker is one row that runs one issue at a time.
    crew = client.get("/workers").text.split('aria-label="Crew"', 1)[1].split("</section>", 1)[0]
    for name in ("claude", "claude-2", "claude-3"):
        assert crew.count(f'aria-label="{name}"') == 1, name
    assert "#214 Retry uploads" in crew and "#57 Export tokens" in crew
    assert 'action="/workers/claude-2/stop"' in crew
    assert crew.count('action="/workers/claude/pause"') == 1
    assert crew.count('aria-label="local"') == 1


def test_no_remote_row_without_issues_held_elsewhere(backend: DemoBackend) -> None:
    from github_issue_worker.ui import pages

    snapshot = backend.snapshot()
    alone = replace(snapshot, claims=tuple(c for c in snapshot.claims if c.mine))
    assert 'aria-label="Remote"' not in pages.cockpit_fragment(alone, [])


def test_live_fragments_carry_the_managers_clock_and_ticking_times(client: TestClient) -> None:
    for path in ("/workers?fragment=1", "/?fragment=1", "/fleet?fragment=1"):
        html = client.get(path).text
        assert 'data-now="2026-10-30T14:20:00+00:00"' in html, path
        assert "data-since=" in html, path
    cockpit = client.get("/workers").text
    assert 'data-since="2026-10-30T13:57:00+00:00">23m<' in cockpit  # claude on #214 for 23m
    assert "data-until=" in cockpit  # antigravity's usage limit counts down
    assert "<time data-clock>" in cockpit


def test_the_change_digest_is_a_short_answer_that_follows_the_workers(
    client: TestClient,
) -> None:
    before = client.get("/events")
    assert before.status_code == 200 and len(before.text) == 40
    assert client.get("/events").text == before.text
    client.post("/workers/local/pause")
    assert client.get("/events").text != before.text


def test_a_run_blocked_on_ci_approval_says_so_and_can_be_approved(
    client: TestClient, backend: DemoBackend
) -> None:
    html = client.get("/workers").text
    crew = html.split('aria-label="Crew"', 1)[1].split("</section>", 1)[0]
    assert "Needs you" in crew and "1 run waits on something only you can do" in crew
    codex = crew.split('aria-label="codex"', 1)[1].split("class=lane", 1)[0]
    assert (
        '"flag blocked">Blocked</span> CI&#x27;s pull request run waits for approval to run'
        in codex
    )
    assert "https://github.com/acme/billing-cli/actions/runs/9120391" in codex
    assert 'action="/workers/codex/approve-ci"' in codex
    assert "blocked: CI&#x27;s pull request run waits for approval to run" in client.get("/").text

    response = client.post("/workers/codex/approve-ci")
    assert response.status_code == 200 and backend.approved == ["codex"]
    assert "Needs you" not in client.get("/workers").text
    assert "has no CI run waiting" in client.post("/workers/codex/approve-ci").text


def test_a_blocked_runs_current_step_chip_is_marked_blocked(client: TestClient) -> None:
    crew = client.get("/workers").text.split('aria-label="Crew"', 1)[1].split("</section>", 1)[0]
    codex = crew.split('aria-label="codex"', 1)[1].split("class=lane", 1)[0]
    assert (
        '<span class="now conflict blocked" aria-current="step" '
        'title="Merge conflict; Blocked: CI&#x27;s pull request run waits'
    ) in codex
    claude = crew.split('aria-label="claude"', 1)[1].split("class=lane", 1)[0]
    assert '<span class="now" aria-current="step">verify<' in claude  # active, not blocked


def test_remote_rows_show_the_model_the_other_manager_wrote_into_the_claim(
    client: TestClient,
) -> None:
    crew = client.get("/workers").text.split('aria-label="Crew"', 1)[1].split("</section>", 1)[0]
    remote = crew.split('aria-label="Remote"', 1)[1]
    assert "claude on <span class=nowrap>laptop-01ab</span>, Claude Sonnet 5.5" in remote
    assert "local on <span class=nowrap>ci-runner-03</span>, Qwen3.8 Flash Next IQ3_S" in remote


def test_a_notice_naming_an_issue_reaches_the_page_whole(client: TestClient) -> None:
    # "#91" in a bare query string would start the URL's fragment and cut the notice there.
    response = client.post(
        "/claims/release",
        data={"repository": "acme/billing-cli", "issue": "91", "confirm": "acme/billing-cli#91"},
    )
    assert "Released acme/billing-cli#91." in response.text


class RefusingBackend(DemoBackend):
    def save_config(self, config: Configuration) -> None:
        from github_issue_worker.ui.model import ActionError

        raise ActionError("git clone failed: Permission denied (publickey)")


def test_given_the_backend_refuses_when_removing_then_the_reason_is_shown_and_it_stays() -> None:
    backend = RefusingBackend()
    client = TestClient(create_app(backend))
    before = {r.repository for r in backend.config().named}
    name = sorted(before)[0]

    response = client.post(
        "/repositories/remove",
        data={"repository": name},
        headers={"referer": "http://testserver/repositories"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"].startswith("/repositories?notice=")
    assert "Permission%20denied" in response.headers["location"]
    assert {r.repository for r in backend.config().named} == before


@pytest.mark.parametrize("path", ["/settings", "/repositories/add"])
def test_given_the_backend_refuses_when_saving_anywhere_then_no_server_error(path: str) -> None:
    client = TestClient(create_app(RefusingBackend()), raise_server_exceptions=False)
    data = (
        {**_settings_form(client), "pollInterval": "00:02:00"}
        if path == "/settings"
        else {"repository": "acme/new-thing"}
    )
    response = client.post(
        path, data=data, headers={"referer": "http://testserver/settings"}, follow_redirects=False
    )
    assert response.status_code == 303
    assert "Permission%20denied" in response.headers["location"]


def test_given_a_worker_when_paused_in_the_ui_then_its_setting_is_switched_off(
    client: TestClient, backend: DemoBackend
) -> None:
    name = backend.config().workers[0].name
    client.post(f"/workers/{name}/pause")
    assert next(w for w in backend.config().workers if w.name == name).enabled is False
    client.post(f"/workers/{name}/resume")
    assert next(w for w in backend.config().workers if w.name == name).enabled is True


@pytest.mark.parametrize("page", ["/", "/workers", "/repositories", "/fleet", "/settings"])
def test_given_a_running_manager_when_any_page_is_shown_then_it_offers_pause(
    client: TestClient, page: str
) -> None:
    html = client.get(page).text
    assert 'action="/pause"' in html and 'action="/resume"' not in html


def test_given_pause_when_resumed_then_every_page_says_so_and_offers_resume(
    client: TestClient, backend: DemoBackend
) -> None:
    response = client.post(
        "/pause", headers={"referer": "http://testserver/settings"}, follow_redirects=False
    )
    assert response.status_code == 303 and response.headers["location"].startswith("/settings")
    assert backend.paused() is True
    for page in ("/", "/workers", "/repositories", "/fleet", "/settings", "/workers/new"):
        html = client.get(page).text
        assert 'action="/resume"' in html, page
        assert "nothing is claimed, labelled or started" in html, page

    client.post("/resume")
    assert backend.paused() is False
    assert 'action="/pause"' in client.get("/").text


def test_given_a_running_manager_when_the_cockpit_drains_it_then_every_page_says_so(
    client: TestClient, backend: DemoBackend
) -> None:
    html = client.get("/workers").text
    assert 'action="/drain"' in html and "Finishing" not in html
    assert 'action="/drain"' not in client.get("/workers?fragment=1").text  # stays open

    # Answered itself, not by a redirect: an idle manager is gone before one could be followed.
    response = client.post("/drain", follow_redirects=False)
    assert response.status_code == 200 and "acme/telemetry-gateway#214" in response.text
    assert backend.draining() is True
    for page in (
        "/",
        "/workers",
        "/repositories",
        "/fleet",
        "/settings",
        "/workers/new",
        "/workers/claude",
        "/workers/claude/log",
        "/issues/acme/telemetry-gateway/214",
    ):
        html = client.get(page).text
        assert "<strong>Finishing.</strong>" in html, page
        assert 'action="/drain"' not in html, page


def test_given_found_installations_when_adding_then_each_shows_its_version_or_why_not(
    client: TestClient,
) -> None:
    html = client.get("/workers/new").text
    found = html.split("Found on this machine", 1)[1].split("</table>", 1)[0]
    assert "codex-cli 0.169.0" in found
    assert "agy --version failed: not signed in" in found
    unproven = found.split("agy --version failed", 1)[1].split("</tr>", 1)[0]
    assert "<button disabled" in unproven


def test_given_an_unproven_installation_when_added_then_it_is_refused(
    client: TestClient, backend: DemoBackend
) -> None:
    detected = backend.detect_workers()
    index = next(i for i, d in enumerate(detected) if "problem" in d)
    before = [w.name for w in backend.config().workers]
    response = client.post(
        "/workers/add-detected",
        data={"index": str(index)},
        headers={"referer": "http://testserver/workers/new"},
        follow_redirects=False,
    )
    assert response.status_code == 303 and "not%20signed%20in" in response.headers["location"]
    assert [w.name for w in backend.config().workers] == before


def test_given_a_proven_installation_when_added_twice_then_two_workers_run(
    client: TestClient, backend: DemoBackend
) -> None:
    detected = backend.detect_workers()
    index = next(i for i, d in enumerate(detected) if d["name"] == "codex")
    client.post("/workers/add-detected", data={"index": str(index)})
    client.post("/workers/add-detected", data={"index": str(index)})
    names = [w.name for w in backend.config().workers]
    assert "codex-3" in names and "codex-4" in names  # codex and codex-2 were there already


def test_given_a_worker_described_by_hand_when_it_does_not_answer_then_it_is_refused(
    client: TestClient, backend: DemoBackend
) -> None:
    response = client.post(
        "/workers/new",
        data={
            "name": "mine",
            "agent": "claude",
            "account": "anthropic-max",
            "installation.type": "executable",
            "installation.path": "/opt/missing/claude",
        },
    )
    assert response.status_code == 422
    assert "does not exist" in response.text
    assert "mine" not in {w.name for w in backend.config().workers}


def test_given_the_cockpit_when_shown_then_every_lane_names_its_harness_version(
    client: TestClient,
) -> None:
    crew = client.get("/workers").text.split('aria-label="Crew"', 1)[1].split("</section>", 1)[0]
    assert "2.1.331 (Claude Code)" in crew and "codex-cli 0.169.0" in crew


def test_given_the_demo_cockpit_when_shown_then_a_copilot_lane_shows_its_model_and_version(
    client: TestClient,
) -> None:
    crew = client.get("/workers").text.split('aria-label="Crew"', 1)[1].split("</section>", 1)[0]
    assert "Copilot" in crew and "GitHub Copilot CLI 1.0.115." in crew
    assert "Claude Sonnet 4.5" in crew


def test_given_a_worker_described_by_hand_when_it_answers_then_it_is_added(
    client: TestClient, backend: DemoBackend
) -> None:
    response = client.post(
        "/workers/new",
        data={
            "name": "mine",
            "agent": "claude",
            "account": "anthropic-max",
            "installation.type": "executable",
            "installation.path": "/opt/claude/bin/claude",
            "installation.env": "CLAUDE_CONFIG_DIR=/opt/claude/config",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    mine = next(w for w in backend.config().workers if w.name == "mine")
    assert mine.installation.type == "executable"
    assert mine.installation.env == {"CLAUDE_CONFIG_DIR": "/opt/claude/config"}  # type: ignore[union-attr]


DEMO_PORTABLE = "~/ClaudeCodePortable"


def test_given_a_portable_folder_when_previewed_then_each_profile_shows_tool_version_and_use(
    client: TestClient,
) -> None:
    html = client.get("/workers/new", params={"root": DEMO_PORTABLE}).text
    panel = html.split('aria-label="ClaudeCodePortable folder"', 1)[1].split("</section>", 1)[0]
    rows = {row.split("<td>", 2)[1].split("</td>", 1)[0]: row for row in panel.split("<tr>")[2:]}
    assert "2.1.331 (Claude Code)" in rows["default"]
    assert "used by claude, claude-2, claude-3" in rows["default"]
    assert "codex-cli 0.169.0" in rows["ChatGPTCodex"]
    assert "not signed in" in rows["GoogleGemini"]
    assert "<button disabled" in rows["GoogleGemini"]
    assert "ClaudeCodePortable cannot run copilot workers" in rows["copilot"]


def test_given_a_portable_profile_when_added_twice_then_two_workers_use_it(
    client: TestClient, backend: DemoBackend
) -> None:
    form = {"root": DEMO_PORTABLE, "profile": "ChatGPTCodex"}
    client.post("/workers/add-portable", data=form)
    client.post("/workers/add-portable", data=form)
    added = [
        w
        for w in backend.config().workers
        if w.installation.type == "claudecodeportable" and w.installation.profile == "ChatGPTCodex"  # type: ignore[union-attr]
    ]
    assert len(added) == 4  # codex and codex-2 were there; each click adds one
    assert {w.installation.root for w in added[2:]} == {DEMO_PORTABLE}  # type: ignore[union-attr]
    assert not backend.config().manager.portable_roots


def test_given_remember_when_a_portable_folder_is_shown_then_detection_searches_it_later(
    client: TestClient, backend: DemoBackend
) -> None:
    html = client.get("/workers/new", params={"root": DEMO_PORTABLE}).text
    assert 'action="/workers/remember-root"' in html
    client.post("/workers/remember-root", data={"root": DEMO_PORTABLE})
    client.post("/workers/remember-root", data={"root": DEMO_PORTABLE})
    assert backend.config().manager.portable_roots == [DEMO_PORTABLE]
    remembered = client.get("/workers/new", params={"root": DEMO_PORTABLE}).text
    assert 'action="/workers/remember-root"' not in remembered


def test_given_a_folder_without_profiles_when_previewed_then_it_says_so(client: TestClient) -> None:
    html = client.get("/workers/new", params={"root": "/home/me/Projects"}).text
    assert "no ClaudeCodePortable installation" in html


@pytest.mark.parametrize("profile", ["GoogleGemini", "copilot", "nobody"])
def test_given_a_profile_that_cannot_run_when_added_then_it_is_refused(
    client: TestClient, backend: DemoBackend, profile: str
) -> None:
    before = len(backend.config().workers)
    response = client.post(
        "/workers/add-portable",
        data={"root": DEMO_PORTABLE, "profile": profile},
        headers={"referer": "http://testserver/workers/new"},
        follow_redirects=False,
    )
    assert response.status_code == 303 and "notice=Not%20added" in response.headers["location"]
    assert len(backend.config().workers) == before


def test_given_the_folder_browser_when_it_asks_then_folders_come_as_json(
    client: TestClient,
) -> None:
    listing = client.get("/browse", params={"path": "/home/me"}).json()
    assert listing["path"] == "/home/me"
    assert "/home/me/Agents" in listing["folders"]
    assert listing["portable"] is False
    portable = client.get("/browse", params={"path": "/home/me/Agents/ClaudePortable"}).json()
    assert portable["portable"] is True


def test_given_the_add_page_when_shown_then_it_offers_a_folder_browser(client: TestClient) -> None:
    html = client.get("/workers/new").text
    assert 'name="root"' in html and "data-browse" in html and "/browse" in html


def test_a_worked_pull_request_is_marked_and_links_to_the_pull_request() -> None:
    # F16.10
    from datetime import UTC, datetime

    from github_issue_worker.ui.model import IssueView
    from github_issue_worker.ui.pages import _issue_row

    now = datetime(2026, 10, 30, tzinfo=UTC)
    pull = IssueView("acme/api", 97, "Accept lower-case codes", "worked here", pull_request=True)
    issue = IssueView("acme/api", 96, "Round VAT per total", "worked here")
    pull_row, issue_row = _issue_row(pull, {}, now), _issue_row(issue, {}, now)
    assert "https://github.com/acme/api/pull/97" in pull_row and ">PR<" in pull_row
    assert "https://github.com/acme/api/issues/96" in issue_row and ">PR<" not in issue_row


def test_the_issues_page_demo_shows_a_pull_request(client: TestClient) -> None:
    assert ">PR<" in client.get("/").text


def test_the_size_of_a_bundle_is_set_for_all_and_for_one_repository(
    client: TestClient, backend: DemoBackend
) -> None:
    form = _settings_form(client)
    form["defaults.bundle.max"] = "3"
    client.post("/settings", data=form)
    assert backend.config().defaults.bundle.max == 3
    name = "acme/design-tokens"
    for given, expected in (("2", 2), ("", None)):
        client.post("/repositories/save", data={"repository": name, "bundle.max": given})
        saved = next(r for r in backend.config().named if r.repository == name)
        assert saved.bundle.max == expected
    assert "Issues per run" in client.get("/repositories").text
    client.post("/repositories/owner/save", data={"owner": "acme-labs", "bundle.max": "4"})
    assert backend.config().owners[0].bundle.max == 4


def test_given_a_paced_account_when_saved_and_renamed_then_it_keeps_its_settings(
    client: TestClient, backend: DemoBackend
) -> None:
    form = _settings_form(client)
    assert (form["accounts[0].name"], form["accounts[0].workers.max"]) == ("anthropic-max", "4")
    form["accounts[0].name"] = "anthropic-renamed"
    form["accounts[1].workers.max"] = "3"
    form["accounts[1].useUpBefore.from"] = "48:00:00"
    config = backend.config()
    for worker in config.workers:
        if worker.account == "anthropic-max":
            worker.account = "anthropic-renamed"
    response = client.post("/settings", data=form, follow_redirects=False)
    assert response.status_code == 303, response.text
    accounts = backend.config().accounts
    assert accounts["anthropic-renamed"].workers.max == 4
    assert accounts["openai-plus"].workers.max == 3
    assert accounts["openai-plus"].use_up_before.earliest == timedelta(days=2)
    assert not accounts["openai-plus"].use_up_before.is_set("latest")
    assert not accounts["google-pro"].model_fields_set  # untouched defaults are not written


def test_given_an_account_bound_that_is_refused_then_what_was_typed_stays(
    client: TestClient, backend: DemoBackend
) -> None:
    before = backend.config()
    form = _settings_form(client)
    form["accounts[0].workers.min"] = "7"
    response = client.post("/settings", data=form)
    assert response.status_code == 422
    assert "accounts.anthropic-max.workers.max" in response.text
    assert re.search(r'name="accounts\[0\]\.workers\.min" value="7"', response.text)
    assert backend.config() is before


def test_given_waiting_issues_when_shown_then_the_next_comes_first_and_says_why(
    client: TestClient,
) -> None:
    # F3.11
    html = client.get("/").text
    following, later = html.index("next: newly written; waited 12 min"), html.index("place 2: ")
    assert following < later


def test_given_low_disk_space_then_the_issues_and_cockpit_pages_say_why_nothing_starts() -> None:
    snapshot = DemoBackend().snapshot()
    low = replace(snapshot, low_disk="1.0 GB free, 5 GB needed")
    for text in (pages.issues_page(low), pages.cockpit_page(low, [])):
        assert "Low disk space" in text and "1.0 GB free, 5 GB needed" in text
    assert "Low disk space" not in pages.issues_page(snapshot)
