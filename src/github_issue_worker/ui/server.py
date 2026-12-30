"""Serving the UI, and capturing its pages as screenshots from the demo scenario (F14.1, F14.7)."""

from __future__ import annotations

import contextlib
import logging
import socket
import threading
import time
from collections.abc import Callable
from pathlib import Path

import uvicorn

from github_issue_worker.ui.app import create_app
from github_issue_worker.ui.model import Backend

log = logging.getLogger(__name__)

SCREENSHOTS = (
    ("issues.png", "/", True),
    ("workers.png", "/workers", True),
    ("worker.png", "/workers/claude", True),
    ("log.png", "/workers/claude/log", False),
    ("issue.png", "/issues/acme/telemetry-gateway/214", True),
    ("repositories.png", "/repositories", False),
    ("fleet.png", "/fleet", False),
    ("settings.png", "/settings", True),
)
"""File, page, and whether the whole page is captured rather than one screen."""


def _serve(server: uvicorn.Server) -> None:
    # uvicorn ends a failed bind with sys.exit(); here that only ends this attempt's thread, which
    # UiServer reads as a lost race. uvicorn has logged the reason already.
    with contextlib.suppress(SystemExit):
        server.run()


class UiServer:
    """uvicorn in a background thread, so the manager's loop keeps the main thread."""

    def __init__(self, backend: Backend, host: str, port: int) -> None:
        self._config = uvicorn.Config(
            create_app(backend), host=host, port=port, log_level="warning"
        )
        self._server = uvicorn.Server(self._config)
        self._thread = threading.Thread(target=_serve, args=(self._server,), daemon=True)
        self.url = f"http://{'localhost' if host in ('127.0.0.1', '::1') else host}:{port}"

    def start(self, timeout: float = 10, wait_for_port: float = 0, retry: float = 1.0) -> bool:
        """Serve; while the port is still taken (a manager that is just stopping), keep trying
        for up to ``wait_for_port`` seconds."""
        give_up = time.monotonic() + wait_for_port
        while True:
            if self._thread.ident is not None:  # a thread runs once; every attempt needs its own
                self._server = uvicorn.Server(self._config)
                self._thread = threading.Thread(target=_serve, args=(self._server,), daemon=True)
            if self._attempt(timeout):
                return True
            if time.monotonic() + retry > give_up:
                return False
            time.sleep(retry)

    def keep_trying(
        self, retry: float = 15.0, on_listening: Callable[[], None] | None = None
    ) -> None:
        """Go on trying the port in the background for as long as the manager runs."""

        def loop() -> None:
            if self.start(wait_for_port=float("inf"), retry=retry) and on_listening:
                on_listening()

        threading.Thread(target=loop, daemon=True, name="ui-port").start()

    def _attempt(self, timeout: float) -> bool:
        self._thread.start()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._server.started:
                return True
            if not self._thread.is_alive():
                return False
            time.sleep(0.05)
        return False

    def stop(self) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=5)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


SCREENSHOT_CLOCK = "2026-10-30T14:20:00Z"
"""The browser's time while pages are captured; the pages tick against the demo's own clock."""


def capture_screenshots(backend: Backend, directory: Path) -> list[Path]:
    """Every page of ``backend`` (the demo scenario) as a PNG in ``directory``."""
    from playwright.sync_api import sync_playwright

    directory.mkdir(parents=True, exist_ok=True)
    server = UiServer(backend, "127.0.0.1", free_port())
    if not server.start():
        raise RuntimeError("the UI did not start")
    written = []
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            # Reduced motion shows the deck as it settles: readouts at their value, not counting.
            page = browser.new_page(
                viewport={"width": 1280, "height": 820},
                color_scheme="light",
                locale="en-US",
                reduced_motion="reduce",
            )
            # A frozen clock: the times the page ticks second by second read the same in every
            # capture, so an unchanged page gives the same image and Generate commits nothing.
            page.clock.install(time=SCREENSHOT_CLOCK)
            page.clock.pause_at(SCREENSHOT_CLOCK)
            for name, path, whole in SCREENSHOTS:
                page.goto(server.url + path, wait_until="networkidle")
                # Long enough for the zero-delay timer that ends the boot, short of the ticker.
                page.clock.run_for(100)
                target = directory / name
                page.screenshot(path=str(target), full_page=whole, animations="disabled")
                written.append(target)
            browser.close()
    finally:
        server.stop()
    return written
