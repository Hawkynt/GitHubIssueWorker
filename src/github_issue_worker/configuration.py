"""The manager's configuration (F0.3): one schema shared by the file, the CLI and the UI.

Keys are camelCase in the file and snake_case in Python. Unknown keys are errors. Every problem is
reported with its JSON path, and saving writes only what was explicitly set, atomically.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import sys
import tempfile
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Discriminator,
    Field,
    PlainSerializer,
    Tag,
    ValidationError,
    model_validator,
)
from pydantic.alias_generators import to_camel

from github_issue_worker.domain.agent_options import effort_levels
from github_issue_worker.domain.commit_message import DEFAULT_FORBIDDEN_WORDS
from github_issue_worker.domain.queue import FleetOrder

_DURATION = re.compile(
    r"^(?:(?P<days>\d+)\.)?(?P<hours>\d{1,2}):(?P<minutes>\d{2}):(?P<seconds>\d{2})$"
)


def _parse_duration(value: object) -> object:
    if not isinstance(value, str):
        return value
    match = _DURATION.match(value)
    if not match:
        raise ValueError("expected a duration as [days.]hh:mm:ss")
    hours, minutes, seconds = (int(match[name]) for name in ("hours", "minutes", "seconds"))
    if minutes > 59 or seconds > 59:
        raise ValueError("minutes and seconds must be below 60")
    if hours > 23 and match["days"] is not None:
        raise ValueError("hours must be below 24 when days are given")
    return timedelta(days=int(match["days"] or 0), hours=hours, minutes=minutes, seconds=seconds)


def _format_duration(value: timedelta) -> str:
    total = int(value.total_seconds())
    days, rest = divmod(total, 86_400)
    hours, rest = divmod(rest, 3_600)
    minutes, seconds = divmod(rest, 60)
    clock = f"{hours:02}:{minutes:02}:{seconds:02}"
    return f"{days}.{clock}" if days else clock


Duration = Annotated[
    timedelta,
    BeforeValidator(_parse_duration),
    PlainSerializer(_format_duration, return_type=str, when_used="json"),
]
"""A ``[days.]hh:mm:ss`` duration, e.g. ``00:05:00``, ``24:00:00`` or ``7.00:00:00``."""

AgentKind = Literal["claude", "codex", "copilot", "antigravity", "opencode", "command", "remote"]
RepositoryName = Annotated[str, Field(pattern=r"^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$")]
OwnerName = Annotated[str, Field(pattern=r"^[A-Za-z0-9-]+$")]
BareRepositoryName = Annotated[str, Field(pattern=r"^[A-Za-z0-9._-]+$")]


class _Settings(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        extra="forbid",
        validate_default=True,
    )

    def is_set(self, field: str) -> bool:
        """Whether ``field`` was given explicitly rather than taken from its default."""
        return field in self.model_fields_set


class ManagerSettings(_Settings):
    name: str | None = None
    tags: list[str] = Field(default_factory=list)
    home: str | None = None
    """Home directory for gh and networked git. Default: the account's home from the operating
    system, so a HOME relocated by ClaudeCodePortable or ClaudeLocal does not hide gh's login."""
    portable_roots: list[str] = Field(default_factory=list)
    """ClaudeCodePortable folders worker detection searches besides ``~/ClaudeCodePortable`` and the
    portable session this manager may run in."""
    min_free_disk_gb: float = Field(default=5, ge=0)
    """With less free disk space, finished worktrees go and then no run starts (F10.13); 0 switches
    the check off."""
    min_available_memory_gb: float = Field(default=6, ge=0)
    """No new run starts with less memory available (F13.10); 0 switches the check off."""


class UiSettings(_Settings):
    port: int = Field(default=8765, ge=1, le=65_535)
    bind: str = "127.0.0.1"
    token: str | None = None


class WorkerCount(_Settings):
    """How many of an account's workers run at once, following its weekly quota (F13.8)."""

    min: int = Field(default=1, ge=1)
    max: int | None = Field(default=None, ge=1)
    """``None``: the account is not paced and every one of its workers runs."""


class UseUpBefore(_Settings):
    """When before its reset the weekly quota of a paced account shall be used up."""

    earliest: Duration = Field(default=timedelta(hours=24), alias="from")
    latest: Duration = Field(default=timedelta(hours=6), alias="to")


class AccountSettings(_Settings):
    """What a worker bills against: usage limits are shared by every worker on one account. Each
    worker runs one issue at a time; more at once means adding the agent again (F12.11)."""

    workers: WorkerCount = Field(default_factory=WorkerCount)
    use_up_before: UseUpBefore = Field(default_factory=UseUpBefore)


class HueSegment(_Settings):
    """A maker's part of the colour wheel: its centre degree and its width, both in OKLCH hues."""

    hue: int = Field(default=0, ge=0, le=359)
    width: int = Field(default=40, ge=0, le=360)


class ModelColorsSettings(_Settings):
    """The hue segment every model of one maker is drawn in (F14.19)."""

    # The defaults never overlap and leave a few degrees between neighbours, so two makers side by
    # side on the wheel stay apart: their model colours sit inside the segment, off its ends.
    anthropic: HueSegment = Field(default_factory=lambda: HueSegment(hue=70, width=50))
    openai: HueSegment = Field(default_factory=lambda: HueSegment(hue=240, width=30))
    google: HueSegment = Field(default_factory=lambda: HueSegment(hue=159, width=30))
    meta: HueSegment = Field(default_factory=lambda: HueSegment(hue=210, width=20))
    xai: HueSegment = Field(default_factory=lambda: HueSegment(hue=291, width=20))
    deepseek: HueSegment = Field(default_factory=lambda: HueSegment(hue=187, width=20))
    nvidia: HueSegment = Field(default_factory=lambda: HueSegment(hue=131, width=20))
    alibaba: HueSegment = Field(default_factory=lambda: HueSegment(hue=32, width=20))
    mistral: HueSegment = Field(default_factory=lambda: HueSegment(hue=108, width=20))
    moonshot: HueSegment = Field(default_factory=lambda: HueSegment(hue=268, width=20))
    zai: HueSegment = Field(default_factory=lambda: HueSegment(hue=7, width=20))
    other: HueSegment = Field(default_factory=lambda: HueSegment(hue=329, width=50))
    """Makers not named above share this segment, each keeping a fixed part of it."""

    @model_validator(mode="before")
    @classmethod
    def _keep_maker_defaults(cls, data: Any) -> Any:
        """A segment that sets only its hue or only its width keeps its maker's default for the
        other, never ``HueSegment``'s own: a saved width alone must not turn the hue into 0."""
        if not isinstance(data, dict):
            return data
        defaults = cls.model_construct()
        completed = dict(data)
        for name, info in cls.model_fields.items():
            for key in {name, info.alias or name}:
                given = completed.get(key)
                if isinstance(given, dict):
                    completed[key] = {**getattr(defaults, name).model_dump(), **given}
        return completed


class PathInstallation(_Settings):
    type: Literal["path"] = "path"


class ExecutableInstallation(_Settings):
    type: Literal["executable"]
    path: str
    env: dict[str, str] = Field(default_factory=dict)


class ClaudeCodePortableInstallation(_Settings):
    type: Literal["claudecodeportable"]
    root: str = "~/ClaudeCodePortable"
    profile: str = "default"


class ClaudeLocalInstallation(_Settings):
    type: Literal["claudelocal"]
    root: str = "~/ClaudeLocal"


Installation = Annotated[
    PathInstallation
    | ExecutableInstallation
    | ClaudeCodePortableInstallation
    | ClaudeLocalInstallation,
    Field(discriminator="type"),
]

_PORTABLE_AGENTS = frozenset({"claude", "codex", "antigravity"})


class WorkerSettings(_Settings):
    name: str = Field(min_length=1)
    agent: AgentKind
    account: str
    installation: Installation = Field(default_factory=PathInstallation)
    enabled: bool = True
    """False: configured but switched off. It claims and starts nothing, across restarts."""
    priority: int = 100
    tags: list[str] = Field(default_factory=list)
    model: str | None = None
    effort: str | None = Field(default=None, min_length=1)
    """How much the agent reasons; one of its own levels, or ``None`` for the agent's default."""
    max_budget_usd_per_run: float | None = Field(default=None, gt=0)
    command: list[str] | None = None
    limit_patterns: list[str] = Field(default_factory=list)
    limit_exit_codes: list[int] = Field(default_factory=list)


class FleetSettings(_Settings):
    claim_validity: Duration = timedelta(days=7)
    claim_grace: Duration = timedelta(days=1)
    checkpoint_interval: Duration = timedelta(minutes=5)
    release_broken_after: Duration = timedelta(hours=1)
    max_takeovers: int = Field(default=3, ge=1)
    order: FleetOrder = "weight"
    """Which repository gets a free worker (F3.9, F3.10)."""
    stop_claiming_at: float = Field(default=0.9, ge=0, le=1)
    local_hand_off: bool = True
    hand_off_when_paused_longer_than: Duration | None = None


MergeMethod = Literal["squash", "merge", "rebase", "train", "auto"]
"""``train`` leaves the merge to the repository's merge train; ``auto`` does so where there is one,
else it squashes (F7.9)."""


class BundleSettings(_Settings):
    """Several issues that fit together are worked in one run (F4.8)."""

    max: int = Field(default=1, ge=1)


class BundleOverride(_Settings):
    max: int | None = Field(default=None, ge=1)


class DefaultsSettings(_Settings):
    issues: bool = True
    """Work the repository's issues (F16.1)."""
    pull_requests: bool = False
    """Also work open pull requests the manager did not open (F16.1)."""
    mode: Literal["all", "labeled"] = "all"
    base_branch: str | None = None
    merge_method: MergeMethod = "squash"
    ci_repair_attempts: int = Field(default=3, ge=0)
    process_backlog: bool = False
    backlog_limit: int | None = Field(default=None, ge=1)
    """How many backlog issues are queued or in work at once (F2.9)."""
    backlog_labels: list[str] = Field(default_factory=list)
    backlog_exclude_labels: list[str] = Field(default_factory=list)
    create_missing_labels: bool = False
    max_active_issues_per_repository: int = Field(default=4, ge=1)
    priority: int = Field(default=1, ge=1)
    """Share of the workers while several repositories wait for one (F3.9)."""
    run_timeout: Duration = timedelta(hours=2)
    checks_timeout: Duration = timedelta(hours=2)
    build: str | None = None
    test: str | None = None
    forbidden_words: list[str] = Field(default_factory=lambda: list(DEFAULT_FORBIDDEN_WORDS))
    max_prose_lines: int = Field(default=2, ge=0)
    split_issues: bool = True
    bundle: BundleSettings = Field(default_factory=BundleSettings)


class AreaSettings(_Settings):
    """A part of a repository whose issues are treated in their own way (F3.12)."""

    label: str = Field(min_length=1)
    """Issues and pull requests with this label belong to the area."""
    paths: list[str] = Field(default_factory=list)
    worker: str | None = None
    """The worker preferred for the area."""
    instructions: str | None = None
    max_active_issues: int | None = Field(default=None, ge=1)


class RepositoryOverrides(_Settings):
    """The keys of ``defaults`` an entry of ``repositories`` may override."""

    issues: bool | None = None
    pull_requests: bool | None = None
    mode: Literal["all", "labeled"] | None = None
    base_branch: str | None = None
    merge_method: MergeMethod | None = None
    ci_repair_attempts: int | None = Field(default=None, ge=0)
    process_backlog: bool | None = None
    backlog_limit: int | None = Field(default=None, ge=1)
    backlog_labels: list[str] | None = None
    backlog_exclude_labels: list[str] | None = None
    create_missing_labels: bool | None = None
    max_active_issues_per_repository: int | None = Field(default=None, ge=1)
    priority: int | None = Field(default=None, ge=1)
    run_timeout: Duration | None = None
    checks_timeout: Duration | None = None
    build: str | None = None
    test: str | None = None
    forbidden_words: list[str] | None = None
    max_prose_lines: int | None = Field(default=None, ge=0)
    split_issues: bool | None = None
    bundle: BundleOverride = Field(default_factory=BundleOverride)


class RepositorySettings(RepositoryOverrides):
    """A watched repository. Every key but ``repository`` and ``areas`` overrides the same key of
    ``defaults``."""

    repository: RepositoryName
    areas: list[AreaSettings] = Field(default_factory=list)


class OwnerSettings(RepositoryOverrides):
    """All repositories of an owner the account can push to, without archived ones (F1.7). Its other
    keys apply to each of them; a repository's own entry goes before them."""

    owner: OwnerName
    except_: list[BareRepositoryName] = Field(default_factory=list, alias="except")


_ENTRY_KINDS = ("repository", "owner")


def _entry_kind(entry: object) -> str:
    if isinstance(entry, OwnerSettings) or (isinstance(entry, dict) and "owner" in entry):
        return "owner"
    return "repository"


WatchEntry = Annotated[
    Annotated[RepositorySettings, Tag("repository")] | Annotated[OwnerSettings, Tag("owner")],
    Discriminator(_entry_kind),
]


class Configuration(_Settings):
    """The whole configuration of one manager."""

    manager: ManagerSettings = Field(default_factory=ManagerSettings)
    poll_interval: Duration = timedelta(minutes=1)
    trusted_users: list[str] = Field(default_factory=list)
    ui: UiSettings = Field(default_factory=UiSettings)
    model_colors: ModelColorsSettings = Field(default_factory=ModelColorsSettings)
    accounts: dict[str, AccountSettings] = Field(default_factory=dict)
    workers: list[WorkerSettings] = Field(default_factory=list)
    fleet: FleetSettings = Field(default_factory=FleetSettings)
    defaults: DefaultsSettings = Field(default_factory=DefaultsSettings)
    repositories: list[WatchEntry] = Field(default_factory=list)

    @property
    def named(self) -> list[RepositorySettings]:
        """The repositories with an entry of their own."""
        return [entry for entry in self.repositories if isinstance(entry, RepositorySettings)]

    @property
    def owners(self) -> list[OwnerSettings]:
        return [entry for entry in self.repositories if isinstance(entry, OwnerSettings)]


class Problem(BaseModel):
    """One configuration problem: the JSON path of the offending key and what is wrong with it."""

    model_config = ConfigDict(frozen=True)

    path: str
    message: str


class ConfigurationError(ValueError):
    """The configuration is invalid. ``problems`` lists every problem found, not only the first."""

    def __init__(self, problems: list[Problem]) -> None:
        self.problems = problems
        super().__init__("; ".join(f"{p.path}: {p.message}" for p in problems))


def _json_path(location: tuple[int | str, ...]) -> str:
    if location[0:1] == ("repositories",) and location[2:3] and location[2] in _ENTRY_KINDS:
        location = location[:2] + location[3:]  # which kind of entry it is, not a key of the file
    path = ""
    for part in location:
        path += f"[{part}]" if isinstance(part, int) else (f".{part}" if path else part)
    return path or "$"


def _semantic_problems(config: Configuration) -> list[Problem]:
    problems: list[Problem] = []
    for name, account in config.accounts.items():
        at = f"accounts.{name}"
        if account.workers.max is not None and account.workers.max < account.workers.min:
            problems.append(
                Problem(path=f"{at}.workers.max", message="must not be below workers.min")
            )
        if account.use_up_before.earliest <= account.use_up_before.latest:
            problems.append(
                Problem(
                    path=f"{at}.useUpBefore.from",
                    message="must be longer before the reset than useUpBefore.to",
                )
            )
    seen: set[str] = set()
    for index, worker in enumerate(config.workers):
        at = f"workers[{index}]"
        if worker.name in seen:
            problems.append(
                Problem(path=f"{at}.name", message=f"duplicate worker name {worker.name!r}")
            )
        seen.add(worker.name)
        if re.search(r"\.\d+$", worker.name):
            problems.append(
                Problem(
                    path=f"{at}.name",
                    message=f"{worker.name!r} ends like an instance name (.2, .3, ...); rename it",
                )
            )
        if worker.account not in config.accounts:
            problems.append(
                Problem(path=f"{at}.account", message=f"no account {worker.account!r} in accounts")
            )
        if worker.agent == "command" and not worker.command:
            problems.append(
                Problem(path=f"{at}.command", message="a command worker needs a command")
            )
        levels = effort_levels(worker.agent)
        if worker.effort is not None and levels and worker.effort not in levels:
            problems.append(
                Problem(
                    path=f"{at}.effort",
                    message=f"{worker.agent} knows the efforts {', '.join(levels)}",
                )
            )
        for number, pattern in enumerate(worker.limit_patterns):
            try:
                re.compile(pattern)
            except re.error as error:
                problems.append(
                    Problem(
                        path=f"{at}.limitPatterns[{number}]",
                        message=f"not a regular expression: {error}",
                    )
                )
        installation = worker.installation
        if isinstance(installation, ClaudeLocalInstallation) and worker.agent != "claude":
            problems.append(
                Problem(
                    path=f"{at}.installation.type", message="claudelocal serves claude workers only"
                )
            )
        if (
            isinstance(installation, ClaudeCodePortableInstallation)
            and worker.agent not in _PORTABLE_AGENTS
        ):
            problems.append(
                Problem(
                    path=f"{at}.installation.type",
                    message="claudecodeportable serves claude, codex and antigravity workers only",
                )
            )

    owners: set[str] = set()
    for index, entry in enumerate(config.repositories):
        if isinstance(entry, OwnerSettings):
            if entry.owner.casefold() in owners:
                problems.append(
                    Problem(
                        path=f"repositories[{index}].owner",
                        message=f"duplicate owner {entry.owner!r}",
                    )
                )
            owners.add(entry.owner.casefold())

    for index, repository in enumerate(config.repositories):
        if not isinstance(repository, RepositorySettings):
            continue
        labels: set[str] = set()
        for number, area in enumerate(repository.areas):
            at = f"repositories[{index}].areas[{number}]"
            if area.label.casefold() in labels:
                problems.append(
                    Problem(path=f"{at}.label", message=f"duplicate area label {area.label!r}")
                )
            labels.add(area.label.casefold())
            if area.worker is not None and area.worker not in seen:
                problems.append(
                    Problem(path=f"{at}.worker", message=f"no worker {area.worker!r} in workers")
                )

    if not _is_loopback(config.ui.bind) and not config.ui.token:
        problems.append(Problem(path="ui.token", message="a non-loopback ui.bind requires a token"))

    return problems


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


OLD_RUN_COUNT = "maxConcurrentRuns"
"""An account's run count before each worker ran one issue at a time; read once, never written."""


def _migrate(data: Any) -> Any:
    """An account's old run count N becomes N workers of it: ``claude``, ``claude-2``, ..."""
    if not isinstance(data, dict) or not isinstance(data.get("accounts"), dict):
        return data
    counts: dict[str, int] = {}
    accounts: dict[str, Any] = {}
    for name, settings in data["accounts"].items():
        if isinstance(settings, dict) and OLD_RUN_COUNT in settings:
            settings = {k: v for k, v in settings.items() if k != OLD_RUN_COUNT}
            value = data["accounts"][name][OLD_RUN_COUNT]
            if isinstance(value, int) and not isinstance(value, bool) and value > 1:
                counts[name] = value
        accounts[name] = settings
    workers = data.get("workers")
    if not counts or not isinstance(workers, list):
        return {**data, "accounts": accounts}
    taken = {w.get("name") for w in workers if isinstance(w, dict)}
    migrated: list[Any] = []
    for worker in workers:
        migrated.append(worker)
        if not isinstance(worker, dict) or worker.get("account") not in counts:
            continue
        number = 2
        for _ in range(counts[worker["account"]] - 1):
            while f"{worker['name']}-{number}" in taken:
                number += 1
            copy = {**worker, "name": f"{worker['name']}-{number}"}
            taken.add(copy["name"])
            migrated.append(copy)
    return {**data, "accounts": accounts, "workers": migrated}


def validate(data: Any) -> Configuration:
    """Validate already-decoded JSON data, raising `ConfigurationError` with every problem."""
    try:
        config = Configuration.model_validate(_migrate(data))
    except ValidationError as error:
        problems = [
            Problem(path=_json_path(tuple(detail["loc"])), message=detail["msg"])
            for detail in error.errors()
        ]
        raise ConfigurationError(problems) from None

    problems = _semantic_problems(config)
    if problems:
        raise ConfigurationError(problems)
    return config


def parse(text: str) -> Configuration:
    """Parse and validate configuration JSON."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as error:
        raise ConfigurationError([Problem(path="$", message=f"invalid JSON: {error}")]) from None
    return validate(data)


def load(path: Path) -> Configuration:
    """Load the configuration at ``path``. A missing file is the all-defaults configuration."""
    if not path.exists():
        return Configuration()
    return parse(path.read_text(encoding="utf-8"))


def dump(config: Configuration) -> str:
    """Serialise ``config`` with only the explicitly set keys, as the file would hold it."""
    data = config.model_dump(mode="json", by_alias=True, exclude_unset=True)
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def save(config: Configuration, path: Path, *, dry_run: bool = False) -> None:
    """Write ``config`` to ``path`` atomically: readers see the old file or the new, never half.
    A dry run writes nothing and logs the write instead (F10.4)."""
    if dry_run:
        from github_issue_worker.application.dry_run import would

        would(str(path))
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(dump(config))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def default_path(platform: str = sys.platform, home: Path | None = None) -> Path:
    """The platform's configuration file: ``$XDG_CONFIG_HOME`` or ``~/.config`` on Linux,
    ``%APPDATA%`` on Windows. ``home`` replaces ``HOME``, so a launcher that relocated it does not
    give the manager a second configuration."""
    if platform == "win32":
        base = home / "AppData" / "Roaming" if home else Path(os.environ["APPDATA"])
    else:
        xdg = os.environ.get("XDG_CONFIG_HOME")
        if xdg and not (home and not Path(xdg).is_relative_to(home)):
            base = Path(xdg)
        else:
            base = (home or Path(os.environ["HOME"])) / ".config"
    return base / "GitHubIssueWorker" / "config.json"
