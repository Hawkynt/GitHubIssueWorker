"""Replacing the installed worker in place, whatever installed it: pip, pipx or uv (F10.12).

The way back needs no network: the installed files are packed into a wheel again before anything
changes. Format: the PyPA specifications "Binary distribution format" and "Recording installed
projects".
"""

from __future__ import annotations

import base64
import csv
import hashlib
import importlib
import io
import shutil
import sys
import zipfile
from collections.abc import Callable, Iterable
from importlib.metadata import Distribution, PackageNotFoundError, distribution, distributions
from pathlib import Path, PurePosixPath

from github_issue_worker.adapters.gh_api import GhRunner, run_gh
from github_issue_worker.adapters.home import tool_environment
from github_issue_worker.adapters.service import Run, run_command
from github_issue_worker.application.update import UpdateError
from github_issue_worker.domain.nightly import Nightly
from github_issue_worker.product import DISTRIBUTION, REPOSITORY

_WRITTEN_BY_INSTALLERS = frozenset(
    {"RECORD", "INSTALLER", "REQUESTED", "direct_url.json", "uv_build.json", "uv_cache.json"}
)


def _shipped(path: PurePosixPath) -> bool:
    """Whether a file of an installation came out of the wheel; the command is made anew."""
    if path.is_absolute() or ".." in path.parts or "__pycache__" in path.parts:
        return False
    return not (path.parent.suffix == ".dist-info" and path.name in _WRITTEN_BY_INSTALLERS)


def _hashes(record: str) -> dict[str, str]:
    rows = (row for row in csv.reader(io.StringIO(record)) if row)
    return {path: digest for path, digest, *_ in rows if _shipped(PurePosixPath(path))}


def pack(installed: Distribution, directory: Path) -> Path:
    """The installed distribution as a wheel again."""
    files = [file for file in installed.files or () if _shipped(PurePosixPath(file))]
    description = next((f for f in files if f.parent.suffix == ".dist-info"), None)
    text = installed.read_text("WHEEL") or ""
    tag = next(
        (v for k, _, v in (li.partition(": ") for li in text.splitlines()) if k == "Tag"), ""
    )
    if description is None or not tag:
        raise UpdateError("the installed version cannot be kept: its record is incomplete")
    information = description.parent
    record = io.StringIO()
    rows = csv.writer(record, lineterminator="\n")
    wheel = directory / f"{information.stem}-{tag}.whl"
    with zipfile.ZipFile(wheel, "w", zipfile.ZIP_DEFLATED) as archive:
        for file in files:
            content = Path(str(file.locate())).read_bytes()
            digest = base64.urlsafe_b64encode(hashlib.sha256(content).digest()).rstrip(b"=")
            rows.writerow((file.as_posix(), f"sha256={digest.decode()}", len(content)))
            archive.writestr(file.as_posix(), content)
        name = (information / "RECORD").as_posix()
        rows.writerow((name, "", ""))
        archive.writestr(name, record.getvalue())
    return wheel


def _installed() -> Distribution:
    importlib.invalidate_caches()
    return distribution(DISTRIBUTION)


def _versions() -> dict[str, str]:
    importlib.invalidate_caches()
    # The first one found is the one imported.
    return {d.name: d.version for d in reversed(list(distributions())) if d.name != DISTRIBUTION}


class PackageInstaller:
    """Works on the environment of ``python``, the one this process runs in."""

    def __init__(
        self,
        directory: Path,
        home: Path,
        run: Run = run_command,
        gh: GhRunner = run_gh,
        installed: Callable[[], Distribution] = _installed,
        versions: Callable[[], dict[str, str]] = _versions,
        python: str = sys.executable,
        platform: str = sys.platform,
    ) -> None:
        self._directory = directory
        self._home = home
        self._run = run
        self._gh = gh
        self._installed = installed
        self._versions = versions
        self._python = python
        self._platform = platform
        self._uv: str | None = None
        self._kept: Path | None = None
        self._before: dict[str, str] = {}

    def check(self) -> None:
        try:
            origin = self._installed().origin
        except PackageNotFoundError as error:
            raise UpdateError(f"{DISTRIBUTION} runs from its source, not installed") from error
        if origin and getattr(getattr(origin, "dir_info", None), "editable", False):
            raise UpdateError(f"installed from the checkout {origin.url}: update it with git pull")
        if self._run([self._python, "-P", "-m", "pip", "--version"]).exit_code == 0:
            return
        self._uv = shutil.which("uv")
        if self._uv is None:
            raise UpdateError(f"neither pip nor uv is there to install into {sys.prefix}")
        if self._platform == "win32" and not sys.argv[0].endswith("__main__.py"):
            # Windows does not let uv delete the .exe this process was started from.
            raise UpdateError(f'run it as: "{self._python}" -m github_issue_worker watch --update')

    def fetch(self, nightly: Nightly) -> Path:
        directory = self._fresh("nightly")
        argv = ["gh", "release", "download", nightly.tag, "--repo", REPOSITORY]
        argv += ["--pattern", nightly.wheel, "--dir", str(directory)]
        environment = {**tool_environment(self._home), "GH_PROMPT_DISABLED": "1"}
        code, _, error = self._gh(argv, None, environment)
        wheel = directory / nightly.wheel
        if code != 0 or not wheel.is_file():
            raise UpdateError(f"{nightly.tag} was not downloaded: {error.strip()}")
        if hashlib.sha256(wheel.read_bytes()).hexdigest() != nightly.sha256:
            raise UpdateError(f"{nightly.tag} was not downloaded completely; try again")
        return wheel

    def is_installed(self, wheel: Path) -> bool:
        """By content: every nightly between two releases has the same version number."""
        with zipfile.ZipFile(wheel) as archive:
            names = archive.namelist()
            record = next(name for name in names if name.endswith(".dist-info/RECORD"))
            new = _hashes(archive.read(record).decode("utf-8"))
        return new == _hashes(self._installed().read_text("RECORD") or "")

    def keep(self) -> None:
        self._kept = pack(self._installed(), self._fresh("previous"))
        self._before = self._versions()

    def install(self, wheel: Path) -> None:
        self._install(wheel, ())

    def restore(self) -> None:
        if self._kept is None:
            raise UpdateError("nothing was kept")
        now = self._versions()
        changed = [f"{n}=={v}" for n, v in self._before.items() if now.get(n) != v]
        try:
            self._install(self._kept, changed)
        except UpdateError as error:
            raise UpdateError(f"{error}\nit is kept as {self._kept}") from error

    def _install(self, wheel: Path, dependencies: Iterable[str]) -> None:
        if self._uv is not None:
            command = [self._uv, "pip", "install", "--python", self._python]
            self._do([*command, "--reinstall-package", DISTRIBUTION, str(wheel), *dependencies])
            return
        command = [self._python, "-P", "-m", "pip", "install", "--disable-pip-version-check"]
        self._do([*command, str(wheel), *dependencies])
        # The version number is the same, which pip alone may take for installed already.
        self._do([*command, "--force-reinstall", "--no-deps", str(wheel)])

    def _do(self, argv: list[str]) -> None:
        try:
            result = self._run(argv)
        except OSError as error:
            raise UpdateError(f"{argv[0]}: {error}") from error
        if result.exit_code != 0:
            raise UpdateError((result.error or result.output).strip() or f"{argv[0]} failed")

    def _fresh(self, name: str) -> Path:
        directory = self._directory / name
        shutil.rmtree(directory, ignore_errors=True)
        directory.mkdir(parents=True, exist_ok=True)
        return directory
