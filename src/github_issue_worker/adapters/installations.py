"""How a worker finds its agent (F15.1 to F15.4).

``path`` is every normal installation and needs nothing else. The presets resolve portable layouts
directly instead of through their interactive launchers, whose menus, first-run installers and
banners would end up in the agent's output:

- ClaudeCodePortable keeps each tool in a profile: the npm-installed ``claude``/``codex`` in the
  profile's npm prefix (``npm-global/bin/<tool>``, or ``npm-global/<tool>.cmd`` on Windows, where
  npm puts its shims into the prefix itself) with ``CLAUDE_CONFIG_DIR``/``CODEX_HOME`` pointing into
  the profile, and ``agy`` where it installs relative to the profile as ``HOME``
  (``.local/bin/agy``, or ``AppData/Local/agy/bin/agy.exe`` on Windows). The npm-installed CLIs are
  node scripts, so the portable node goes first on ``PATH``. Layout as in the launcher's own
  ``launcher/tool-launcher-core.mjs`` (``npmBinProbe``) and ``antigravity-launcher.mjs``.
- ClaudeLocal's ``claude.sh`` is already non-interactive with ``--prompt``.
"""

from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from github_issue_worker.configuration import (
    ClaudeCodePortableInstallation,
    ClaudeLocalInstallation,
    ExecutableInstallation,
    WorkerSettings,
)

EXECUTABLES = {
    "claude": "claude",
    "codex": "codex",
    "copilot": "copilot",
    "antigravity": "agy",
    "opencode": "opencode",
}


class Unavailable(Exception):
    """The worker's agent cannot be started here. The message says why."""


@dataclass(frozen=True, slots=True)
class Resolved:
    executable: Path
    env: dict[str, str] = field(default_factory=dict)
    local: bool = False
    """ClaudeLocal's launcher rather than the agent itself."""


def _windows() -> bool:
    return sys.platform == "win32"


def _expand(path: str, home: Path | None) -> Path:
    """``~`` means the account home: a relocated ``HOME`` would point into a launcher's profile."""
    if home is not None and (path == "~" or path.startswith(("~/", "~\\"))):
        return home / path[2:]
    return Path(path).expanduser()


def resolve(worker: WorkerSettings, home: Path | None = None) -> Resolved:
    installation = worker.installation
    if isinstance(installation, ExecutableInstallation):
        path = _expand(installation.path, home)
        if not path.exists():
            raise Unavailable(f"{worker.name}: {path} does not exist")
        return Resolved(path, dict(installation.env))
    if isinstance(installation, ClaudeCodePortableInstallation):
        return _portable(worker, installation, home)
    if isinstance(installation, ClaudeLocalInstallation):
        root = _expand(installation.root, home)
        launcher = root / ("Claude.bat" if _windows() else "claude.sh")
        if not launcher.exists():
            raise Unavailable(f"{worker.name}: no ClaudeLocal launcher at {launcher}")
        return Resolved(launcher, local=True)

    if worker.agent == "command":
        program = str(_expand(worker.command[0], home)) if worker.command else ""
        found = shutil.which(program) if program else None
        if not found:
            raise Unavailable(f"{worker.name}: `{program}` is not on PATH")
        return Resolved(Path(found))
    name = EXECUTABLES.get(worker.agent)
    found = (shutil.which(name) if name else None) or shutil.which(worker.agent)
    if not found:
        raise Unavailable(f"{worker.name}: `{name or worker.agent}` is not on PATH")
    return Resolved(Path(found))


def portable_tool(profile: Path, agent: str, windows: bool | None = None) -> Path:
    """Where a ClaudeCodePortable profile keeps the agent's CLI on this (or the given) platform."""
    windows = _windows() if windows is None else windows
    if agent in ("claude", "codex"):
        npm = profile / "npm-global"
        return npm / f"{agent}.cmd" if windows else npm / "bin" / agent
    if agent == "antigravity":
        if windows:
            return profile / "AppData" / "Local" / "agy" / "bin" / "agy.exe"
        return profile / ".local" / "bin" / "agy"
    return profile / "missing" / agent


DEFAULT_PORTABLE_ROOT = "~/ClaudeCodePortable"
PORTABLE_SESSION_VARIABLES = ("CLAUDE_CONFIG_DIR", "CODEX_HOME")
"""Set by the portable launchers to ``<root>/profiles/<profile>/<config dir>``."""


def portable_roots(home: Path, configured: Sequence[str], environ: Mapping[str, str]) -> list[Path]:
    """The ClaudeCodePortable roots to search for profiles, each once and only if it has any:
    the default under the account home, the configured ones, and the one a portable session
    this process runs in points into."""
    candidates = [_expand(DEFAULT_PORTABLE_ROOT, home)]
    candidates += [_expand(root, home) for root in configured if root.strip()]
    for variable in PORTABLE_SESSION_VARIABLES:
        value = environ.get(variable, "")
        config_dir = Path(value)
        if value and config_dir.is_absolute() and config_dir.parent.parent.name == "profiles":
            candidates.append(config_dir.parent.parent.parent)

    roots: list[Path] = []
    seen: set[str] = set()
    for root in candidates:
        key = os.path.normcase(os.path.abspath(root))
        if key not in seen and (root / "profiles").is_dir():
            seen.add(key)
            roots.append(root)
    return roots


def _portable(
    worker: WorkerSettings, installation: ClaudeCodePortableInstallation, home: Path | None
) -> Resolved:
    root = _expand(installation.root, home)
    profile = root / "profiles" / installation.profile
    if not profile.is_dir():
        raise Unavailable(f"{worker.name}: no ClaudeCodePortable profile {profile}")

    tool = portable_tool(profile, worker.agent)
    if worker.agent == "claude":
        env = {"CLAUDE_CONFIG_DIR": str(profile / "claude-config")}
    elif worker.agent == "codex":
        env = {"CODEX_HOME": str(profile / "codex-config")}
    elif worker.agent == "antigravity":
        env = {"HOME": str(profile)}
        if _windows():
            env |= {"USERPROFILE": str(profile), "LOCALAPPDATA": str(profile / "AppData" / "Local")}
    else:
        raise Unavailable(f"{worker.name}: ClaudeCodePortable has no {worker.agent}")

    if not tool.exists():
        raise Unavailable(
            f"{worker.name}: {tool} is not installed in profile {installation.profile}"
        )

    nodes = sorted((root / "app" / "node").glob("node-*/bin")) or sorted(
        (root / "app" / "node").glob("node-*")
    )
    if nodes:
        env["PATH"] = os.pathsep.join([str(nodes[-1]), os.environ.get("PATH", "")])
    return Resolved(tool, env)
