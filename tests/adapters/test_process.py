from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from github_issue_worker.adapters.process import SCRUBBED, converse, run_invocation
from github_issue_worker.ports.agents import Invocation

PY = sys.executable


def test_stdout_stderr_and_exit_code_come_back(tmp_path: Path) -> None:
    code = "import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)"
    result = run_invocation(Invocation(argv=[PY, "-c", code], cwd=tmp_path), timeout=10)
    assert (result.exit_code, result.stdout.strip(), result.stderr.strip()) == (3, "out", "err")
    assert not result.timed_out


def test_the_prompt_arrives_on_stdin_and_stdin_is_then_closed(tmp_path: Path) -> None:
    code = "import sys; print(sys.stdin.read().upper())"
    invocation = Invocation(argv=[PY, "-c", code], cwd=tmp_path, stdin="fix issue 42")
    assert run_invocation(invocation, timeout=10).stdout.strip() == "FIX ISSUE 42"


def test_it_runs_in_the_worktree(tmp_path: Path) -> None:
    invocation = Invocation(argv=[PY, "-c", "import os; print(os.getcwd())"], cwd=tmp_path)
    assert Path(run_invocation(invocation, timeout=10).stdout.strip()) == tmp_path


def test_outward_credentials_are_scrubbed_and_ssh_is_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in SCRUBBED:
        monkeypatch.setenv(name, "secret")
    monkeypatch.setenv("KEEP_ME", "yes")
    code = (
        "import os, json; d = os.environ['GH_CONFIG_DIR'];"
        " print(json.dumps({**os.environ, 'seen': [os.path.isdir(d), os.listdir(d)]}))"
    )
    invocation = Invocation(argv=[PY, "-c", code], cwd=tmp_path, env={"CODEX_HOME": "/x"})
    env = json.loads(run_invocation(invocation, timeout=10).stdout)
    assert not (set(SCRUBBED) - {"GH_CONFIG_DIR"}) & set(env)
    assert {"GH_TOKEN", "GITHUB_TOKEN", "GH_CONFIG_DIR", "SSH_AUTH_SOCK"} <= set(SCRUBBED)
    assert env["GIT_SSH_COMMAND"] == "false"
    # Unsetting GH_CONFIG_DIR is not enough: gh falls back to ~/.config/gh, which a live Codex run
    # used successfully. It must point at an empty directory instead.
    assert env["seen"] == [True, []]
    assert not Path(env["GH_CONFIG_DIR"]).exists()  # removed again after the run
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["KEEP_ME"] == "yes" and env["CODEX_HOME"] == "/x"


def test_a_run_past_its_timeout_is_killed(tmp_path: Path) -> None:
    invocation = Invocation(argv=[PY, "-c", "import time; time.sleep(30)"], cwd=tmp_path)
    result = run_invocation(invocation, timeout=0.5)
    assert result.timed_out
    assert result.exit_code != 0


def test_output_is_streamed_to_the_log_while_the_agent_runs(tmp_path: Path) -> None:
    # A handshake, not a sleep: under load (two workers running full suites) a fixed delay lost.
    log = tmp_path / "logs" / "run.ndjson"
    go = tmp_path / "go"
    # The first line arrives in two writes, as an unbuffered print() writes text and end apart.
    code = (
        "import pathlib, sys, time\n"
        "sys.stdout.write('fi'); sys.stdout.flush(); time.sleep(0.3)\n"
        "print('rst', flush=True)\n"
        f"while not pathlib.Path({str(go)!r}).exists(): time.sleep(0.01)\n"
        "print('second')"
    )
    seen: list[str] = []

    import threading
    import time

    budget = 60  # one budget for both sides, so the watcher never gives up before the run does

    def peek() -> None:
        deadline = time.monotonic() + budget
        while time.monotonic() < deadline:
            text = log.read_text(encoding="utf-8") if log.exists() else ""
            if text.endswith("\n"):  # a whole line; a write may have landed only partly yet
                seen.append(text)
                break
            time.sleep(0.01)
        go.touch()

    watcher = threading.Thread(target=peek)
    watcher.start()
    invocation = Invocation(argv=[PY, "-c", code], cwd=tmp_path)
    result = run_invocation(invocation, timeout=budget, log=log)
    watcher.join()
    assert seen == ["first\n"]  # readable while the run is still going
    assert result.stdout == "first\nsecond\n"
    assert log.read_text(encoding="utf-8") == "first\nsecond\n"


def test_a_named_run_can_be_killed_from_outside(tmp_path: Path) -> None:
    import threading
    import time

    from github_issue_worker.adapters.process import terminate

    invocation = Invocation(argv=[PY, "-c", "import time; time.sleep(30)"], cwd=tmp_path)
    results = []
    runner = threading.Thread(
        target=lambda: results.append(run_invocation(invocation, timeout=60, name="codex"))
    )
    runner.start()
    time.sleep(0.5)
    assert terminate("codex") is True
    runner.join(timeout=10)
    assert results and results[0].killed
    assert terminate("codex") is False  # nothing left to kill


def test_output_observations_arrive_before_the_process_finishes(tmp_path: Path) -> None:
    acknowledgement = tmp_path / "observed"
    code = (
        "import pathlib, time\n"
        f"ack = pathlib.Path({str(acknowledgement)!r})\n"
        "print('first', flush=True)\n"
        "while not ack.exists(): time.sleep(0.01)\n"
        "print('second', flush=True)\n"
    )
    seen: list[str] = []

    def observe(text: str) -> None:
        if text:
            seen.append(text)
        if "first\n" in text:
            acknowledgement.touch()

    result = run_invocation(
        Invocation(argv=[PY, "-c", code], cwd=tmp_path), timeout=5, on_output=observe
    )
    assert not result.timed_out
    assert "".join(seen) == result.stdout == "first\nsecond\n"


def test_live_output_uses_the_same_universal_newlines_as_the_finished_log(tmp_path: Path) -> None:
    seen: list[str] = []
    result = run_invocation(
        Invocation(
            argv=[PY, "-c", "import sys; sys.stdout.buffer.write(b'first\\r\\nsecond\\r\\n')"],
            cwd=tmp_path,
        ),
        timeout=5,
        on_output=seen.append,
    )
    assert "".join(seen) == result.stdout == "first\nsecond\n"


def test_a_conversation_keeps_stdin_open_until_the_answer(tmp_path: Path) -> None:
    code = (
        "import sys, threading, os\n"
        "print('noise ' + sys.stdin.readline().strip(), flush=True)\n"
        "threading.Timer(0.2, lambda: print('answer', flush=True)).start()\n"
        "sys.stdin.read()\n"
        "open('closed', 'w').close()\n"
        "os._exit(0)\n"  # as codex app-server: end of input drops what is still unanswered
    )
    invocation = Invocation(argv=[PY, "-c", code], cwd=tmp_path, stdin="question\n")
    assert converse(invocation, 10, lambda line: line == "answer") == "answer"
    assert (tmp_path / "closed").exists()  # it was let to end by itself


def test_a_conversation_without_an_answer_ends_with_the_process_or_the_timeout(
    tmp_path: Path,
) -> None:
    leaves = Invocation(argv=[PY, "-c", "print('bye')"], cwd=tmp_path, stdin="question\n")
    assert converse(leaves, 10, lambda line: line == "answer") is None
    silent = Invocation(argv=[PY, "-c", "import sys; sys.stdin.read()"], cwd=tmp_path)
    assert converse(silent, 0.3, lambda line: True) is None
