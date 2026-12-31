"""F14.7: the README's screenshots are captured by CI from the demo scenario, the Workers page first."""

from __future__ import annotations

import re
import socket
import threading
from pathlib import Path

import pytest

from github_issue_worker.ui.demo import DemoBackend
from github_issue_worker.ui.server import SCREENSHOTS, UiServer, capture_screenshots, free_port

ROOT = Path(__file__).resolve().parent.parent.parent
README = ROOT / "README.md"
GENERATE = ROOT / ".github" / "workflows" / "generate.yml"
IMAGE = re.compile(r"!\[([^\]]*)\]\(docs/screenshots/([^)]+\.png)\)")


def _captured() -> set[str]:
    return {name for name, _path, _whole in SCREENSHOTS}


def test_the_hero_image_is_the_cockpit() -> None:
    hero = IMAGE.search(README.read_text(encoding="utf-8"))
    assert hero is not None
    alt, name = hero.groups()
    assert name == "workers.png"
    assert "cockpit" in alt


def test_the_readme_shows_exactly_the_captured_pages() -> None:
    shown = {name for _alt, name in IMAGE.findall(README.read_text(encoding="utf-8"))}
    assert shown == _captured()


def test_generate_validates_and_commits_every_captured_page() -> None:
    workflow = GENERATE.read_text(encoding="utf-8")
    validated = re.search(r"for file in ([\w ]+); do", workflow)
    assert validated is not None
    assert {f"{name}.png" for name in validated.group(1).split()} == _captured()
    committed = set(re.findall(r"file: docs/screenshots/(\S+\.png)", workflow))
    assert committed == _captured()


def test_generate_leaves_the_gate_run_to_the_commit_action_and_never_runs_the_full_battery() -> (
    None
):
    # commit-generated-file dispatches smoke.yml on the head it commits; ci.yml belongs to the
    # merge train alone (#154).
    workflow = GENERATE.read_text(encoding="utf-8")
    assert "commit-generated-file@" in workflow
    assert "ci.yml" not in workflow


@pytest.mark.os_integration  # needs a browser installed on the host
def test_every_page_is_captured_from_the_demo_scenario(tmp_path: Path) -> None:
    written = capture_screenshots(DemoBackend(), tmp_path)
    assert {path.name for path in written} == _captured()
    for path in written:
        assert path.stat().st_size > 10_000, path.name


@pytest.mark.slow  # a real socket and a real server, about a second
def test_the_ui_waits_for_a_port_that_is_still_taken() -> None:
    # A restarted manager must not give up its UI because the old one still holds the port.
    port = free_port()
    held = socket.socket()
    held.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    held.bind(("127.0.0.1", port))
    held.listen()
    threading.Timer(0.4, held.close).start()
    server = UiServer(DemoBackend(), "127.0.0.1", port)
    try:
        assert server.start(wait_for_port=10, retry=0.2)
    finally:
        server.stop()


@pytest.mark.slow  # a real socket and a real server, about a second
# A lost attempt is an answer, not a crash: no server thread may die with a traceback.
@pytest.mark.filterwarnings("error::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_ui_that_lost_the_race_for_its_port_keeps_trying() -> None:
    port = free_port()
    held = socket.socket()
    held.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    held.bind(("127.0.0.1", port))
    held.listen()
    server = UiServer(DemoBackend(), "127.0.0.1", port)
    assert not server.start(wait_for_port=0)  # gave up at once, as watch does after a minute
    listening = threading.Event()
    server.keep_trying(retry=0.2, on_listening=listening.set)
    threading.Timer(0.5, held.close).start()
    try:
        assert listening.wait(10)
    finally:
        server.stop()


@pytest.mark.os_integration  # needs a browser installed on the host
def test_capturing_the_same_demo_twice_gives_the_same_images(tmp_path: Path) -> None:
    # Generate commits a screenshot whenever its bytes change: a page that ticks must not.
    first = capture_screenshots(DemoBackend(), tmp_path / "first")
    second = capture_screenshots(DemoBackend(), tmp_path / "second")
    pairs = zip(first, second, strict=True)
    assert [a.name for a, b in pairs if a.read_bytes() != b.read_bytes()] == []
