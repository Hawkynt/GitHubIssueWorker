"""The installed worker replaced in place, and put back (F10.12)."""

from __future__ import annotations

import base64
import hashlib
import json
import subprocess
import sys
import venv
import zipfile
from importlib.metadata import Distribution, PackageNotFoundError, distributions
from pathlib import Path

import pytest

from github_issue_worker.adapters import package_install
from github_issue_worker.adapters.package_install import PackageInstaller, pack
from github_issue_worker.adapters.service import CommandResult, run_command
from github_issue_worker.application.update import UpdateError
from github_issue_worker.domain.nightly import Nightly
from github_issue_worker.product import DISTRIBUTION

INFORMATION = "github_issue_worker-0.1.0.dist-info"
WHEEL = "github_issue_worker-0.1.0-py3-none-any.whl"


def site(directory: Path, code: str) -> Distribution:
    """An installation as pip leaves one, with everything a wheel does not contain."""
    files = {
        "github_issue_worker/__init__.py": code,
        f"{INFORMATION}/METADATA": f"Metadata-Version: 2.4\nName: {DISTRIBUTION}\nVersion: 0.1.0\n",
        f"{INFORMATION}/WHEEL": "Wheel-Version: 1.0\nGenerator: x\n"
        "Root-Is-Purelib: true\nTag: py3-none-any\n",
        f"{INFORMATION}/licenses/LICENSE": "free",
        f"{INFORMATION}/entry_points.txt": "[console_scripts]\n"
        "github-issue-worker = github_issue_worker:main\n",
        f"{INFORMATION}/INSTALLER": "pip\n",
        f"{INFORMATION}/direct_url.json": "{}",
        "github_issue_worker/__pycache__/__init__.cpython-313.pyc": "x",
    }
    for name, content in files.items():
        (directory / name).parent.mkdir(parents=True, exist_ok=True)
        (directory / name).write_text(content, encoding="utf-8", newline="\n")
    rows = ["../../../bin/github-issue-worker,,", f"{INFORMATION}/RECORD,,"]
    for name, content in files.items():
        rows.append(f"{name},sha256={record_digest(content)},{len(content)}")
    (directory / INFORMATION / "RECORD").write_text("\n".join(rows), encoding="utf-8")
    return found(directory)


def record_digest(content: str) -> str:
    digest = hashlib.sha256(content.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def found(directory: Path) -> Distribution:
    return next(iter(distributions(name=DISTRIBUTION, path=[str(directory)])))


class Commands:
    def __init__(self, pip: bool = True) -> None:
        self.pip = pip
        self.ran: list[list[str]] = []
        self.failure = ""

    def __call__(self, argv: list[str]) -> CommandResult:
        if argv[-1] == "--version":
            return CommandResult(0 if self.pip else 1)
        self.ran.append(argv)
        return CommandResult(1, error=self.failure) if self.failure else CommandResult(0)


def test_given_an_installation_when_packed_then_the_wheel_holds_only_what_a_wheel_ships(
    tmp_path: Path,
) -> None:
    wheel = pack(site(tmp_path / "site", "VALUE = 1\n"), tmp_path)

    assert wheel.name == WHEEL
    with zipfile.ZipFile(wheel) as archive:
        assert set(archive.namelist()) == {
            "github_issue_worker/__init__.py",
            f"{INFORMATION}/METADATA",
            f"{INFORMATION}/WHEEL",
            f"{INFORMATION}/licenses/LICENSE",
            f"{INFORMATION}/entry_points.txt",
            f"{INFORMATION}/RECORD",
        }


def test_given_the_same_version_number_then_the_content_decides_what_is_installed(
    tmp_path: Path,
) -> None:
    old = site(tmp_path / "old", "VALUE = 1\n")
    new = site(tmp_path / "new", "VALUE = 2\n")
    installer = PackageInstaller(tmp_path / "work", tmp_path, installed=lambda: old)
    for name in ("a", "b"):
        (tmp_path / name).mkdir()

    assert installer.is_installed(pack(old, tmp_path / "a"))
    assert not installer.is_installed(pack(new, tmp_path / "b"))


def test_given_a_download_that_is_not_the_published_file_then_it_is_refused(tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def gh(argv: list[str], stdin: str | None, env: dict[str, str]) -> tuple[int, str, str]:
        calls.append(argv)
        assert env["HOME"] == str(tmp_path)
        (Path(argv[argv.index("--dir") + 1]) / WHEEL).write_bytes(b"wheel")
        return 0, "", ""

    installer = PackageInstaller(tmp_path / "work", tmp_path, gh=gh)
    good = hashlib.sha256(b"wheel").hexdigest()
    fetched = installer.fetch(Nightly("nightly-20261230", WHEEL, good))
    assert fetched.read_bytes() == b"wheel"
    assert calls[0][:4] == ["gh", "release", "download", "nightly-20261230"]
    with pytest.raises(UpdateError, match="not downloaded completely"):
        installer.fetch(Nightly("nightly-20261230", WHEEL, "0" * 64))


def test_given_gh_fails_then_its_reason_is_told(tmp_path: Path) -> None:
    installer = PackageInstaller(tmp_path, tmp_path, gh=lambda *_: (1, "", "release not found"))
    with pytest.raises(UpdateError, match="release not found"):
        installer.fetch(Nightly("nightly-20261230", WHEEL, "0"))


def test_given_pip_when_going_back_then_only_changed_dependencies_are_named(tmp_path: Path) -> None:
    commands = Commands()
    seen = iter([{"fastapi": "1", "pydantic": "2"}, {"fastapi": "1", "pydantic": "3", "new": "1"}])
    installer = PackageInstaller(
        tmp_path / "work",
        tmp_path,
        commands,
        installed=lambda: site(tmp_path / "site", ""),
        versions=lambda: next(seen),
        python="python",
    )
    installer.check()
    installer.keep()
    installer.restore()

    kept = str(tmp_path / "work" / "previous" / WHEEL)
    pip = ["python", "-P", "-m", "pip", "install", "--disable-pip-version-check"]
    assert commands.ran == [
        [*pip, kept, "pydantic==2"],
        [*pip, "--force-reinstall", "--no-deps", kept],
    ]


def test_given_an_environment_without_pip_then_uv_installs_into_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands = Commands(pip=False)
    installer = PackageInstaller(
        tmp_path / "work",
        tmp_path,
        commands,
        installed=lambda: site(tmp_path / "site", ""),
        python="python",
        platform="linux",
    )
    monkeypatch.setattr(package_install.shutil, "which", lambda name: f"/bin/{name}")
    installer.check()
    installer.install(Path("new.whl"))
    uv = ["/bin/uv", "pip", "install", "--python", "python"]
    assert commands.ran == [[*uv, "--reinstall-package", DISTRIBUTION, "new.whl"]]

    monkeypatch.setattr(package_install.shutil, "which", lambda name: None)
    with pytest.raises(UpdateError, match="neither pip nor uv"):
        installer.check()


def test_given_uv_on_windows_when_run_from_the_exe_then_the_way_around_is_told(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    installer = PackageInstaller(
        tmp_path,
        tmp_path,
        Commands(pip=False),
        installed=lambda: site(tmp_path / "site", ""),
        platform="win32",
    )
    monkeypatch.setattr(package_install.shutil, "which", lambda name: name)
    monkeypatch.setattr(package_install.sys, "argv", [r"C:\bin\github-issue-worker.exe"])
    with pytest.raises(UpdateError, match="-m github_issue_worker watch --update"):
        installer.check()
    monkeypatch.setattr(package_install.sys, "argv", [r"C:\x\github_issue_worker\__main__.py"])
    installer.check()


def test_given_a_checkout_or_no_installation_then_it_is_not_replaced(tmp_path: Path) -> None:
    checkout = site(tmp_path / "site", "")
    origin = {"url": "file:///src", "dir_info": {"editable": True}}
    (tmp_path / "site" / INFORMATION / "direct_url.json").write_text(json.dumps(origin))
    with pytest.raises(UpdateError, match="git pull"):
        PackageInstaller(tmp_path, tmp_path, Commands(), installed=lambda: checkout).check()

    def missing() -> Distribution:
        raise PackageNotFoundError(DISTRIBUTION)

    with pytest.raises(UpdateError, match="not installed"):
        PackageInstaller(tmp_path, tmp_path, Commands(), installed=missing).check()


def test_given_a_refusal_when_installing_then_its_reason_is_told(tmp_path: Path) -> None:
    commands = Commands()
    commands.failure = "error: externally-managed-environment"
    with pytest.raises(UpdateError, match="externally-managed"):
        PackageInstaller(tmp_path, tmp_path, commands).install(Path("new.whl"))


@pytest.mark.slow
def test_given_a_real_environment_when_updated_and_put_back_then_the_old_code_runs(
    tmp_path: Path,
) -> None:
    """The oracle is pip itself: it checks the packed wheel's record before it installs it."""
    environment = tmp_path / "environment"
    venv.create(environment, with_pip=True)
    python = str(environment / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python"))
    code = "import sysconfig; print(sysconfig.get_path('purelib'))"
    purelib = subprocess.check_output([python, "-c", code], text=True).strip()
    wheels = []
    for value in (1, 2):
        (tmp_path / str(value)).mkdir()
        source = site(tmp_path / f"site{value}", f"VALUE = {value}\n")
        wheels.append(pack(source, tmp_path / str(value)))

    def value() -> str:
        show = "import github_issue_worker as g; print(g.VALUE)"
        return subprocess.check_output([python, "-P", "-c", show], text=True).strip()

    installer = PackageInstaller(
        tmp_path / "work",
        tmp_path,
        lambda argv: run_command([*argv, "--no-index"] if "install" in argv else argv),
        installed=lambda: found(Path(purelib)),
        versions=dict,
        python=python,
    )
    installer.install(wheels[0])
    installer.check()
    installer.keep()
    assert (value(), installer.is_installed(wheels[1])) == ("1", False)
    installer.install(wheels[1])
    assert (value(), installer.is_installed(wheels[1])) == ("2", True)
    installer.restore()
    assert (value(), installer.is_installed(wheels[0])) == ("1", True)
