"""The local clone and the git calls behind the hidden ``refs/ghiw/*`` refs (F11.1, F11.10)."""

from __future__ import annotations

import json
import subprocess
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from github_issue_worker.adapters.home import account_home, tool_environment
from github_issue_worker.ports.claims import ClaimStoreError


class HiddenRefs:
    """Machine records as commits with one JSON file, in a clone of the watched repository."""

    def __init__(
        self,
        clone: Path | Callable[[], Path],
        remote: str = "origin",
        home: Path | None = None,
        push_url: str | None = None,
        sleep: Callable[[float], None] = time.sleep,
        attempts: int = 3,
    ) -> None:
        self._sleep = sleep
        self._attempts = attempts
        self._clone = clone
        self._clone_lock = threading.Lock()
        self._remote = remote
        self._home = home or account_home()
        # The workspace disables the clone's push URL so that agents cannot push: these refs go
        # to the explicit URL instead.
        self._push_url = push_url or remote

    def _working_copy(self) -> Path:
        """Open the cached clone only after the manager has checked access (F1.5)."""
        with self._clone_lock:
            if callable(self._clone):
                self._clone = self._clone()
            return self._clone

    def _commit_file(
        self,
        name: str,
        data: Mapping[str, Any],
        *,
        message: str,
        author: str,
        manager: str,
        parent: str | None = None,
    ) -> str:
        content = json.dumps(data, indent=2, sort_keys=True) + "\n"
        blob = self._run("hash-object", "-w", "--stdin", stdin=content).stdout.strip()
        tree = self._run("mktree", stdin=f"100644 blob {blob}\t{name}\n").stdout.strip()
        parents = ["-p", parent] if parent else []
        # Machine records outside refs/heads: unsigned, and authored by the manager or its worker
        # rather than by a person.
        email = f"{manager}@ghiw.invalid"
        env = {
            "GIT_AUTHOR_NAME": author,
            "GIT_AUTHOR_EMAIL": email,
            "GIT_COMMITTER_NAME": author,
            "GIT_COMMITTER_EMAIL": email,
        }
        args = ["commit-tree", "--no-gpg-sign", tree, *parents, "-m", message]
        return self._run(*args, env=env).stdout.strip()

    def _documents(self, listed: str) -> list[Any]:
        """The JSON files in the output of ``git cat-file --batch``."""
        # Each object is a header line and the file's content; the JSON decoder finds its end, so
        # the byte sizes in the headers are not needed on the decoded text.
        decoder = json.JSONDecoder()
        documents = []
        position = 0
        while (header := listed.find("\n", position)) != -1:
            if listed[position:header].endswith(" missing"):
                position = header + 1
                continue
            data, position = decoder.raw_decode(listed, header + 1)
            documents.append(data)
            while position < len(listed) and listed[position].isspace():
                position += 1
        return documents

    def _run(
        self,
        *args: str,
        stdin: str | None = None,
        env: dict[str, str] | None = None,
        check: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        # Bytes, not text mode: on Windows a text pipe turns "\n" into "\r\n", and `git mktree`
        # then named the claim file "claim.json\r" (seen on the Windows CI runner).
        raw = subprocess.run(
            ["git", *args],
            cwd=self._working_copy(),
            input=stdin.encode("utf-8") if stdin is not None else None,
            capture_output=True,
            start_new_session=True,
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            # Messages are parsed, so they must be git's English ones whatever the user's locale.
            env={
                **tool_environment(self._home),
                "LC_ALL": "C",
                "LANGUAGE": "C",
                "GIT_TERMINAL_PROMPT": "0",
                **(env or {}),
            },
            check=False,
        )
        result = subprocess.CompletedProcess(
            raw.args,
            raw.returncode,
            raw.stdout.decode("utf-8", "replace"),
            raw.stderr.decode("utf-8", "replace"),
        )
        if check and result.returncode != 0:
            raise ClaimStoreError(f"git {args[0]} failed: {result.stderr.strip()}")
        return result
