from __future__ import annotations

import json
import re
from datetime import timedelta
from pathlib import Path

import pytest

from github_issue_worker.configuration import (
    Configuration,
    ConfigurationError,
    default_path,
    dump,
    load,
    parse,
    save,
    validate,
)
from github_issue_worker.domain.commit_message import DEFAULT_FORBIDDEN_WORDS

README = Path(__file__).resolve().parent.parent / "README.md"


def readme_example() -> str:
    text = README.read_text(encoding="utf-8")
    section = text[text.index("## ⚙️ Configuration") :]
    match = re.search(r"```json\n(.*?)\n```", section, re.DOTALL)
    assert match, "the Configuration section carries a JSON example"
    return match.group(1)


def error_paths(text: str) -> list[str]:
    with pytest.raises(ConfigurationError) as caught:
        parse(text)
    return [problem.path for problem in caught.value.problems]


def test_an_empty_file_is_a_valid_configuration_of_defaults() -> None:
    config = parse("{}")
    assert config.poll_interval == timedelta(minutes=1)
    assert config.fleet.claim_validity == timedelta(days=7)
    assert config.fleet.claim_grace == timedelta(days=1)
    assert config.fleet.stop_claiming_at == 0.9
    assert config.fleet.local_hand_off is True
    assert config.fleet.hand_off_when_paused_longer_than is None
    assert config.defaults.max_active_issues_per_repository == 4
    assert config.ui.port == 8765
    assert config.ui.bind == "127.0.0.1"
    assert config.workers == []
    assert config.manager.home is None


def test_the_readme_example_is_valid() -> None:
    config = parse(readme_example())
    assert [worker.name for worker in config.workers] == ["claude", "codex", "antigravity", "local"]
    assert config.workers[3].installation.type == "claudelocal"
    assert config.repositories[1].mode == "labeled"


MAKER_SEGMENTS = {
    "anthropic": (70, 50),
    "openai": (240, 30),
    "google": (159, 30),
    "meta": (210, 20),
    "xai": (291, 20),
    "deepseek": (187, 20),
    "nvidia": (131, 20),
    "alibaba": (32, 20),
    "mistral": (108, 20),
    "moonshot": (268, 20),
    "zai": (7, 20),
    "other": (329, 50),
}
"""Every maker's default hue segment, centre and width (F14.19)."""


def test_every_maker_has_a_hue_segment_by_default() -> None:
    colors = parse("{}").model_colors
    assert list(type(colors).model_fields) == list(MAKER_SEGMENTS)
    for maker, (hue, width) in MAKER_SEGMENTS.items():
        segment = getattr(colors, maker)
        assert (segment.hue, segment.width) == (hue, width), maker


def _degrees(hue: int, width: int) -> set[int]:
    """The whole degrees a segment covers, wrapping past 360."""
    return {round(hue - width / 2 + step) % 360 for step in range(width + 1)}


def test_the_default_segments_keep_neighbouring_makers_apart() -> None:
    colors = parse("{}").model_colors
    covered: dict[str, set[int]] = {}
    for maker in MAKER_SEGMENTS:
        segment = getattr(colors, maker)
        assert segment.width >= 20, maker
        degrees = _degrees(segment.hue, segment.width)
        for other, taken in covered.items():
            assert not degrees & taken, (maker, other)
        covered[maker] = degrees
    assert covered["anthropic"] <= set(range(40, 111))  # orange to yellow
    assert covered["google"] <= set(range(130, 186))  # green
    assert covered["openai"] <= set(range(220, 271))  # blue


@pytest.mark.parametrize("maker", list(MAKER_SEGMENTS))
def test_a_segment_setting_only_its_width_keeps_its_makers_default_hue(maker: str) -> None:
    default = getattr(parse("{}").model_colors, maker)
    loaded = parse(json.dumps({"modelColors": {maker: {"width": 33}}}))
    segment = getattr(loaded.model_colors, maker)
    assert (segment.hue, segment.width) == (default.hue, 33)


@pytest.mark.parametrize("maker", list(MAKER_SEGMENTS))
def test_a_segment_setting_only_its_hue_keeps_its_makers_default_width(maker: str) -> None:
    default = getattr(parse("{}").model_colors, maker)
    loaded = parse(json.dumps({"modelColors": {maker: {"hue": 33}}}))
    segment = getattr(loaded.model_colors, maker)
    assert (segment.hue, segment.width) == (33, default.width)


def test_a_hue_off_the_wheel_is_refused() -> None:
    paths = error_paths('{"modelColors": {"anthropic": {"hue": 400}}}')
    assert paths == ["modelColors.anthropic.hue"]


def test_a_segment_wider_than_the_wheel_is_refused() -> None:
    assert error_paths('{"modelColors": {"other": {"width": 400}}}') == ["modelColors.other.width"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('{"fleet": {"claimValidty": "7.00:00:00"}}', "fleet.claimValidty"),
        ('{"pollInterval": "soon"}', "pollInterval"),
        ('{"pollInterval": "00:61:00"}', "pollInterval"),
        ('{"fleet": {"stopClaimingAt": 1.5}}', "fleet.stopClaimingAt"),
        ('{"repositories": [{"repository": "not a repo"}]}', "repositories[0].repository"),
        (
            '{"workers": [{"name": "a", "agent": "claude", "account": "x"}]}',
            "workers[0].account",
        ),
        (
            '{"accounts": {"x": {}}, "workers": [{"name": "a", "agent": "robot", "account": "x"}]}',
            "workers[0].agent",
        ),
        (
            '{"accounts": {"x": {}}, "workers": [{"name": "a", "agent": "claude", "account": "x",'
            ' "installation": {"type": "magic"}}]}',
            "workers[0].installation",
        ),
    ],
)
def test_an_invalid_key_is_reported_by_its_json_path(text: str, expected: str) -> None:
    assert expected in error_paths(text)


def test_worker_names_are_unique() -> None:
    text = json.dumps(
        {
            "accounts": {"x": {}},
            "workers": [
                {"name": "a", "agent": "claude", "account": "x"},
                {"name": "a", "agent": "codex", "account": "x"},
            ],
        }
    )
    assert "workers[1].name" in error_paths(text)


def test_a_command_worker_needs_a_command() -> None:
    text = '{"accounts": {"x": {}}, "workers": [{"name": "a", "agent": "command", "account": "x"}]}'
    assert "workers[0].command" in error_paths(text)


def _command_worker(**extra: object) -> str:
    worker = {"name": "a", "agent": "command", "account": "x", "command": ["cli", "{prompt}"]}
    return json.dumps({"accounts": {"x": {}}, "workers": [{**worker, **extra}]})


def test_a_limit_pattern_that_is_no_regular_expression_is_refused() -> None:
    paths = error_paths(_command_worker(limitPatterns=["quota", "rate (limit"]))
    assert "workers[0].limitPatterns[1]" in paths


def test_limit_exit_codes_default_to_none_and_round_trip(tmp_path: Path) -> None:
    assert parse(_command_worker()).workers[0].limit_exit_codes == []
    config = parse(_command_worker(limitExitCodes=[75, 3]))
    assert config.workers[0].limit_exit_codes == [75, 3]
    path = tmp_path / "config.json"
    save(config, path)
    assert json.loads(path.read_text(encoding="utf-8"))["workers"][0]["limitExitCodes"] == [75, 3]
    assert load(path) == config


def test_a_limit_exit_code_must_be_a_number() -> None:
    assert "workers[0].limitExitCodes[0]" in error_paths(_command_worker(limitExitCodes=["x"]))


def test_claudelocal_serves_only_claude_workers() -> None:
    text = json.dumps(
        {
            "accounts": {"x": {}},
            "workers": [
                {
                    "name": "a",
                    "agent": "codex",
                    "account": "x",
                    "installation": {"type": "claudelocal"},
                }
            ],
        }
    )
    assert "workers[0].installation.type" in error_paths(text)


def test_a_non_loopback_ui_needs_a_token() -> None:
    assert "ui.token" in error_paths('{"ui": {"bind": "0.0.0.0"}}')
    assert parse('{"ui": {"bind": "0.0.0.0", "token": "s3cret"}}').ui.token == "s3cret"


def test_all_problems_are_reported_at_once() -> None:
    paths = error_paths('{"pollInterval": "x", "fleet": {"maxTakeovers": -1}}')
    assert {"pollInterval", "fleet.maxTakeovers"} <= set(paths)


def test_durations_accept_days_and_round_trip(tmp_path: Path) -> None:
    config = parse('{"fleet": {"claimValidity": "7.00:00:00", "checkpointInterval": "00:05:30"}}')
    assert config.fleet.claim_validity == timedelta(days=7)
    assert config.fleet.checkpoint_interval == timedelta(minutes=5, seconds=30)

    path = tmp_path / "config.json"
    save(config, path)
    written = json.loads(path.read_text(encoding="utf-8"))
    assert written == {"fleet": {"claimValidity": "7.00:00:00", "checkpointInterval": "00:05:30"}}


def test_save_writes_only_what_was_set_and_leaves_no_temporary_file(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "config.json"
    config = parse('{"trustedUsers": ["octocat"]}')
    save(config, path)

    assert json.loads(path.read_text(encoding="utf-8")) == {"trustedUsers": ["octocat"]}
    assert [p.name for p in path.parent.iterdir()] == ["config.json"]
    assert load(path) == config


def test_save_replaces_an_existing_file(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text('{"trustedUsers": ["old"]}', encoding="utf-8")
    save(parse('{"trustedUsers": ["new"]}'), path)
    assert load(path).trusted_users == ["new"]


def test_a_missing_file_loads_as_defaults(tmp_path: Path) -> None:
    assert load(tmp_path / "absent.json") == Configuration()


def test_invalid_json_is_a_configuration_error() -> None:
    assert error_paths("{not json") == ["$"]


def test_explicit_values_are_distinguishable_from_defaults() -> None:
    config = parse('{"fleet": {"maxTakeovers": 3}}')
    assert config.fleet.is_set("max_takeovers")
    assert not config.fleet.is_set("claim_validity")


def test_default_path_follows_the_platform(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    assert default_path(platform="linux") == tmp_path / "xdg" / "GitHubIssueWorker" / "config.json"

    monkeypatch.delenv("XDG_CONFIG_HOME")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    expected = tmp_path / "home" / ".config" / "GitHubIssueWorker" / "config.json"
    assert default_path(platform="linux") == expected

    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    expected = tmp_path / "roaming" / "GitHubIssueWorker" / "config.json"
    assert default_path(platform="win32") == expected


def test_leaving_forbidden_words_out_uses_the_default_list() -> None:
    config = parse('{"repositories": [{"repository": "Hawkynt/ShiftDiff"}]}')
    assert tuple(config.defaults.forbidden_words) == DEFAULT_FORBIDDEN_WORDS
    assert not config.defaults.is_set("forbidden_words")
    assert config.repositories[0].forbidden_words is None


def test_forbidden_words_can_be_set_in_defaults_and_overridden_per_repository(
    tmp_path: Path,
) -> None:
    raw = {
        "defaults": {"forbiddenWords": ["claude", "codex"]},
        "repositories": [
            {"repository": "Hawkynt/ShiftDiff"},
            {"repository": "Hawkynt/GitHubIssueWorker", "forbiddenWords": []},
        ],
    }
    config = parse(json.dumps(raw))
    assert config.defaults.forbidden_words == ["claude", "codex"]
    assert config.defaults.is_set("forbidden_words")
    assert config.repositories[0].forbidden_words is None
    assert config.repositories[1].forbidden_words == []

    path = tmp_path / "config.json"
    save(config, path)
    assert json.loads(path.read_text(encoding="utf-8")) == raw
    assert load(path) == config


def test_the_readme_configuration_table_documents_forbidden_words() -> None:
    text = README.read_text(encoding="utf-8")
    section = text[text.index("## ⚙️ Configuration") : text.index("## 🛡️ Security")]
    assert "| `forbiddenWords` |" in section


def test_a_worker_name_cannot_look_like_an_instance() -> None:
    data = {
        "accounts": {"a": {}},
        "workers": [{"name": "claude.2", "agent": "claude", "account": "a"}],
    }
    with pytest.raises(ConfigurationError) as raised:
        validate(data)
    assert "workers[0].name" in str(raised.value)


def test_given_portable_roots_when_parsed_then_they_round_trip_as_manager_portable_roots() -> None:
    config = parse('{"manager": {"portableRoots": ["D:/Agents/ClaudePortable", "~/Portable"]}}')
    assert config.manager.portable_roots == ["D:/Agents/ClaudePortable", "~/Portable"]
    assert Configuration().manager.portable_roots == []


def test_given_a_worker_when_parsed_then_it_is_enabled_unless_switched_off() -> None:
    base = {"name": "w", "agent": "claude", "account": "a"}
    on = parse(json.dumps({"accounts": {"a": {}}, "workers": [base]}))
    off = parse(json.dumps({"accounts": {"a": {}}, "workers": [{**base, "enabled": False}]}))
    assert on.workers[0].enabled is True
    assert off.workers[0].enabled is False


def _worker(name: str, account: str) -> dict[str, str]:
    return {"name": name, "agent": "claude", "account": account}


def test_given_an_old_run_count_when_loaded_then_it_becomes_that_many_workers() -> None:
    config = validate(
        {
            "accounts": {"a": {"maxConcurrentRuns": 3}, "b": {"maxConcurrentRuns": 1}, "c": {}},
            "workers": [_worker("claude", "a"), _worker("codex", "b"), _worker("agy", "c")],
        }
    )
    assert [(w.name, w.account) for w in config.workers] == [
        ("claude", "a"),
        ("claude-2", "a"),
        ("claude-3", "a"),
        ("codex", "b"),
        ("agy", "c"),
    ]
    assert set(config.accounts) == {"a", "b", "c"}


def test_given_a_copy_name_is_taken_when_migrating_then_the_next_free_one_is_used() -> None:
    config = validate(
        {
            "accounts": {"a": {"maxConcurrentRuns": 2}, "b": {}},
            "workers": [_worker("claude", "a"), _worker("claude-2", "b")],
        }
    )
    assert [w.name for w in config.workers] == ["claude", "claude-3", "claude-2"]


@pytest.mark.parametrize("value", [0, -1, "two", None])
def test_given_an_invalid_old_run_count_when_migrating_then_it_counts_as_one(value: object) -> None:
    config = validate(
        {"accounts": {"a": {"maxConcurrentRuns": value}}, "workers": [_worker("claude", "a")]}
    )
    assert [w.name for w in config.workers] == ["claude"]


def test_given_no_accounts_when_migrating_then_nothing_changes() -> None:
    assert validate({}).workers == []


def test_given_no_switches_when_parsed_then_issues_are_worked_and_pull_requests_not() -> None:
    config = parse('{"repositories": [{"repository": "o/a"}]}')
    assert config.defaults.issues is True and config.defaults.pull_requests is False
    assert config.repositories[0].issues is None and config.repositories[0].pull_requests is None
    switched = parse(
        '{"defaults": {"pullRequests": true},'
        ' "repositories": [{"repository": "o/a", "issues": false}]}'
    )
    assert switched.defaults.pull_requests is True
    assert switched.repositories[0].issues is False


def _agent_worker(agent: str, **extra: object) -> str:
    worker = {"name": "a", "agent": agent, "account": "x", **extra}
    if agent == "command":
        worker.setdefault("command", ["cli", "{prompt}"])
    return json.dumps({"accounts": {"x": {}}, "workers": [worker]})


def test_given_no_effort_when_parsed_then_the_agent_default_applies_and_nothing_is_saved(
    tmp_path: Path,
) -> None:
    config = parse(_agent_worker("claude"))
    assert config.workers[0].effort is None
    path = tmp_path / "config.json"
    save(config, path)
    assert "effort" not in json.loads(path.read_text(encoding="utf-8"))["workers"][0]


@pytest.mark.parametrize(
    ("agent", "effort"),
    [("claude", "low"), ("claude", "max"), ("codex", "minimal"), ("codex", "ultra")],
)
def test_given_an_effort_the_agent_knows_when_parsed_then_it_round_trips(
    agent: str, effort: str, tmp_path: Path
) -> None:
    config = parse(_agent_worker(agent, effort=effort))
    assert config.workers[0].effort == effort
    path = tmp_path / "config.json"
    save(config, path)
    assert json.loads(path.read_text(encoding="utf-8"))["workers"][0]["effort"] == effort


@pytest.mark.parametrize(
    ("agent", "effort"),
    [("claude", "minimal"), ("claude", "ultra"), ("codex", "extreme"), ("claude", "HIGH")],
)
def test_given_an_effort_the_agent_does_not_know_when_parsed_then_it_is_refused(
    agent: str, effort: str
) -> None:
    with pytest.raises(ConfigurationError) as caught:
        parse(_agent_worker(agent, effort=effort))
    problem = next(p for p in caught.value.problems if p.path == "workers[0].effort")
    assert agent in problem.message and "high" in problem.message


@pytest.mark.parametrize("agent", ["antigravity", "opencode", "command"])
def test_given_an_agent_without_an_effort_option_when_an_effort_is_set_then_it_is_kept(
    agent: str,
) -> None:
    assert parse(_agent_worker(agent, effort="high")).workers[0].effort == "high"


def test_given_an_empty_effort_when_parsed_then_it_is_refused() -> None:
    assert "workers[0].effort" in error_paths(_agent_worker("claude", effort=""))


def _copilot_worker(**extra: object) -> str:
    worker = {"name": "a", "agent": "copilot", "account": "x"}
    return json.dumps({"accounts": {"x": {}}, "workers": [{**worker, **extra}]})


def test_given_a_copilot_worker_when_validated_then_it_is_accepted() -> None:
    worker = parse(_copilot_worker()).workers[0]
    assert worker.agent == "copilot"
    assert worker.effort is None


@pytest.mark.parametrize("level", ["none", "minimal", "low", "medium", "high", "xhigh", "max"])
def test_given_an_effort_level_when_validated_then_it_round_trips(
    level: str, tmp_path: Path
) -> None:
    config = parse(_copilot_worker(effort=level))
    assert config.workers[0].effort == level
    path = tmp_path / "config.json"
    save(config, path)
    assert json.loads(path.read_text(encoding="utf-8"))["workers"][0]["effort"] == level
    assert load(path) == config


@pytest.mark.parametrize("level", ["extreme", "", "HIGH", "ultra", 3])
def test_given_an_unknown_effort_when_validated_then_it_is_refused(level: object) -> None:
    assert "workers[0].effort" in error_paths(_copilot_worker(effort=level))


def test_the_readme_configuration_table_documents_effort() -> None:
    text = README.read_text(encoding="utf-8")
    section = text[text.index("## ⚙️ Configuration") : text.index("## 🛡️ Security")]
    assert "| `workers[].effort` |" in section


# --- areas (F3.12) -------------------------------------------------------------------------------


def _areas(*areas: dict[str, object]) -> str:
    return json.dumps(
        {
            "accounts": {"a": {}},
            "workers": [{"name": "claude", "agent": "claude", "account": "a"}],
            "repositories": [{"repository": "o/r", "areas": list(areas)}],
        }
    )


def test_given_an_area_when_loaded_then_every_key_is_kept_and_saved_as_written() -> None:
    area = {
        "label": "area:ui",
        "paths": ["src/ui/**"],
        "worker": "claude",
        "instructions": "Line one.\nLine two.",
        "maxActiveIssues": 2,
    }
    config = parse(_areas(area))
    (loaded,) = config.repositories[0].areas
    assert (loaded.label, loaded.paths, loaded.worker) == ("area:ui", ["src/ui/**"], "claude")
    assert (loaded.instructions, loaded.max_active_issues) == ("Line one.\nLine two.", 2)
    assert json.loads(dump(config))["repositories"][0]["areas"] == [area]


def test_given_no_areas_then_the_repository_has_none() -> None:
    assert parse('{"repositories": [{"repository": "o/r"}]}').repositories[0].areas == []


@pytest.mark.parametrize(
    ("areas", "path"),
    [
        ([{"paths": ["src/**"]}], "label"),
        ([{"label": ""}], "label"),
        ([{"label": "area:ui", "maxActiveIssues": 0}], "maxActiveIssues"),
        ([{"label": "area:ui", "worker": "nobody"}], "worker"),
        ([{"label": "area:ui", "limit": 1}], "limit"),
    ],
)
def test_given_an_invalid_area_then_it_is_refused_with_its_path(
    areas: list[dict[str, object]], path: str
) -> None:
    with pytest.raises(ConfigurationError) as caught:
        parse(_areas(*areas))
    assert [p.path for p in caught.value.problems] == [f"repositories[0].areas[0].{path}"]


def test_given_the_same_label_twice_in_other_case_then_the_second_area_is_refused() -> None:
    with pytest.raises(ConfigurationError) as caught:
        parse(_areas({"label": "area:ui"}, {"label": "Area:UI"}))
    assert [p.path for p in caught.value.problems] == ["repositories[0].areas[1].label"]


def test_given_a_paced_account_when_parsed_then_its_window_accepts_24_hours() -> None:
    account = parse(
        '{"accounts": {"a": {"workers": {"min": 1, "max": 4},'
        ' "useUpBefore": {"from": "24:00:00", "to": "06:00:00"}}}}'
    ).accounts["a"]
    assert (account.workers.min, account.workers.max) == (1, 4)
    assert account.use_up_before.earliest == timedelta(hours=24)
    assert account.use_up_before.latest == timedelta(hours=6)


def test_an_account_is_not_paced_by_default() -> None:
    config = parse('{"accounts": {"a": {}}}')
    assert config.accounts["a"].workers.max is None
    assert config.accounts["a"].use_up_before.earliest == timedelta(hours=24)
    assert config.accounts["a"].use_up_before.latest == timedelta(hours=6)
    assert config.manager.min_available_memory_gb == 6


@pytest.mark.parametrize(
    ("account", "path"),
    [
        ('{"workers": {"min": 3, "max": 2}}', "accounts.a.workers.max"),
        ('{"workers": {"min": 0}}', "accounts.a.workers.min"),
        ('{"useUpBefore": {"from": "06:00:00"}}', "accounts.a.useUpBefore.from"),
        ('{"useUpBefore": {"from": "1.24:00:00"}}', "accounts.a.useUpBefore.from"),
    ],
)
def test_given_impossible_pacing_then_the_key_is_named(account: str, path: str) -> None:
    assert error_paths(f'{{"accounts": {{"a": {account}}}}}') == [path]
