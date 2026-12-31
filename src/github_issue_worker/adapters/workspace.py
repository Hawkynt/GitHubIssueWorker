"""Clones, worktrees and branches on the manager's machine (F5).

One cached clone per repository, one ``git worktree`` per issue, and nothing left behind once the
issue's pull request is done. Commits use the maintainer's own identity and signing settings,
copied into the clone because the account home may carry none (F5.4). The clone's push URL is
disabled: agents run without permission prompts, and only the manager pushes, to an explicit URL
and with a lease (F7.2).
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path

from github_issue_worker.adapters.home import tool_environment
from github_issue_worker.application.dry_run import would
from github_issue_worker.ports.agents import JOURNAL_FILE
from github_issue_worker.ports.workspace import CommitInfo

__all__ = ["CommitInfo", "PushRejected", "Workspace", "WorkspaceError"]

log = logging.getLogger(__name__)

_IDENTITY = (
    "user.name",
    "user.email",
    "user.signingkey",
    "gpg.format",
    "gpg.program",
    "gpg.ssh.program",
    "gpg.ssh.allowedsignersfile",
    "commit.gpgsign",
    "tag.gpgsign",
)
_PUSH_DISABLED = "ghiw-push-disabled://only-the-manager-pushes"


class WorkspaceError(Exception):
    pass


SEPARATOR, NEWLINE, NUL = chr(0x1E), chr(10), chr(0)
"""What ``git log --format=%H%x00%B%x1e`` puts between and inside records."""


class PushRejected(WorkspaceError):
    """The remote branch is not where this worker last left it."""


class Workspace:
    def __init__(
        self,
        cache: Path,
        remote_url: Callable[[str], str],
        home: Path,
        *,
        dry_run: bool = False,
    ) -> None:
        self._cache = cache
        self._remote_url = remote_url
        self._home = home
        self.dry_run = dry_run
        """Push nothing and log each push instead (F10.4); the cache itself is still written."""

    # --- layout ----------------------------------------------------------------------------------

    def _root(self, repository: str) -> Path:
        owner, name = repository.split("/", 1)
        return self._cache / owner / name

    def worktree_path(self, repository: str, issue: int) -> Path:
        return self._root(repository) / "issues" / str(issue)

    # --- clone -----------------------------------------------------------------------------------

    def has_clone(self, repository: str) -> bool:
        """Whether this machine has cloned the repository, without cloning it."""
        return (self._root(repository) / "clone" / ".git").exists()

    def clone(self, repository: str) -> Path:
        """The repository's cached clone, created on first use and fetched every time."""
        clone = self._root(repository) / "clone"
        url = self._remote_url(repository)
        if not (clone / ".git").exists():
            identity = self._identity()
            clone.parent.mkdir(parents=True, exist_ok=True)
            self._git(clone.parent, "clone", "--quiet", url, str(clone))
            for key, value in identity.items():
                self._git(clone, "config", key, value)
            self._git(clone, "config", "remote.origin.pushurl", _PUSH_DISABLED)
            exclude = clone / ".git" / "info" / "exclude"
            exclude.parent.mkdir(parents=True, exist_ok=True)
            with exclude.open("a", encoding="utf-8") as stream:
                stream.write("\n.ghiw/\n")
        elif self._try(clone, "config", "remote.origin.url").stdout.strip() != url:
            # A clone made with an earlier remote URL, e.g. over SSH, follows the current one.
            self._git(clone, "config", "remote.origin.url", url)
        self._git(clone, "fetch", "--quiet", "--prune", "origin")
        return clone

    def _identity(self) -> dict[str, str]:
        """The maintainer's identity and signing settings, as the manager's git sees them."""
        # Global and system scope only: a plain `git config --get` would read the local config of
        # whatever repository the manager happens to be started in.
        found: dict[str, str] = {}
        for env in (None, tool_environment(self._home)):
            for scope in ("--global", "--system"):
                for key in _IDENTITY:
                    if key in found:
                        continue
                    result = subprocess.run(
                        ["git", "config", scope, "--get", key],
                        capture_output=True,
                        text=True,
                        env=env,
                        start_new_session=True,
                        creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
                    )
                    if result.returncode == 0 and result.stdout.strip():
                        found[key] = result.stdout.strip()
        if "user.name" not in found or "user.email" not in found:
            raise WorkspaceError(
                "no git identity: set user.name and user.email (git config --global ...)"
            )
        return found

    # --- worktrees -------------------------------------------------------------------------------

    def worktree(
        self, repository: str, issue: int, branch: str, base: str, resume: bool = True
    ) -> Path:
        """The issue's worktree on ``branch``: reused when it exists, else created from the remote
        branch when another machine already pushed it, else from ``base``."""
        clone = self.clone(repository)
        path = self.worktree_path(repository, issue)
        if (path / ".git").exists():
            return path

        self._git(clone, "worktree", "prune")
        remote_branch = f"refs/remotes/origin/{branch}"
        start = remote_branch if self._has_ref(clone, remote_branch) else f"origin/{base}"
        local_branch = f"refs/heads/{branch}"
        if resume and self._has_ref(clone, local_branch):
            start = local_branch
        checkpoint = self._fetch_checkpoint(repository, issue, clone) if resume else None
        if checkpoint:
            start = f"{checkpoint}^"
        path.parent.mkdir(parents=True, exist_ok=True)
        self._git(clone, "worktree", "add", "--quiet", "-B", branch, str(path), start)
        if checkpoint:
            self._git(path, "restore", f"--source={checkpoint}", "--worktree", "--", ".")
        return path

    def fork_worktree(self, repository: str, issue: int, base: str) -> Path:
        """A fork's pull request checked out from ``refs/pull/<n>/head`` on the local branch
        ``pull/<n>`` (F16.5); its pushes go to the fork's branch, never to this repository."""
        clone = self.clone(repository)
        path = self.worktree_path(repository, issue)
        if (path / ".git").exists():
            return path
        self._git(clone, "worktree", "prune")
        seen = f"refs/ghiw-seen/pull/{issue}"
        self._git(
            clone,
            "fetch",
            "--quiet",
            "--no-tags",
            self._remote_url(repository),
            f"+refs/pull/{issue}/head:{seen}",
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        self._git(clone, "worktree", "add", "--quiet", "-B", f"pull/{issue}", str(path), seen)
        return path

    def change(self, worktree: Path, base: str, limit: int = 20_000) -> str:
        """What the branch changes against ``base``: the files, then the diff, cut at ``limit``."""
        span = f"origin/{base}...HEAD"
        text = (
            self._git(worktree, "diff", "--stat", span).rstrip()
            + "\n\n"
            + self._git(worktree, "diff", span)
        ).strip()
        if len(text) > limit:
            text = text[:limit].rstrip() + "\n(the diff is cut here; run git diff for all)"
        return text

    def _fetch_checkpoint(self, repository: str, issue: int, clone: Path) -> str | None:
        ref = f"refs/ghiw/wip/{issue}"
        remote = self._git(clone, "ls-remote", self._remote_url(repository), ref).split()
        if not remote:
            return None
        seen = f"refs/ghiw-seen/wip/{issue}"
        self._git(
            clone, "fetch", "--quiet", "--no-tags", self._remote_url(repository), f"+{ref}:{seen}"
        )
        return self._git(clone, "rev-parse", seen).strip()

    def checkpoint(self, repository: str, issue: int, branch: str, base: str) -> str:
        """Publish branch commits, dirty files and journal without changing HEAD or the index.

        A temporary index builds the snapshot tree. Only the journal is included from the
        ignored run directory; prompts, transient outcomes and credentials are not checkpoints.
        """
        clone = self.clone(repository)
        ref = f"refs/ghiw/wip/{issue}"
        previous = self._git(clone, "ls-remote", self._remote_url(repository), ref).split()
        expected = previous[0] if previous else ""
        path = self.worktree_path(repository, issue)
        if not (path / ".git").exists():
            if expected:
                return expected
            path = self.worktree(repository, issue, branch, base)
        with tempfile.TemporaryDirectory(prefix="ghiw-checkpoint-") as scratch:
            index = Path(scratch) / "index"
            source = Path(self._git(path, "rev-parse", "--git-path", "index").strip())
            if not source.is_absolute():
                source = path / source
            shutil.copyfile(source, index)
            env = {"GIT_INDEX_FILE": str(index)}
            self._git(path, "add", "-A", "--", ".", env=env)
            if (path / ".ghiw" / "journal.md").is_file():
                self._git(path, "add", "-f", "--", ".ghiw/journal.md", env=env)
            tree = self._git(path, "write-tree", env=env).strip()
            snapshot = self._git(
                path,
                "commit-tree",
                "--no-gpg-sign",
                tree,
                "-p",
                self.head(path),
                "-m",
                f"* checkpoint issue #{issue}",
            ).strip()
        if self.dry_run:
            would(f"push {snapshot} to {repository} {ref}")
            return snapshot
        self._git(
            path,
            "push",
            "--quiet",
            f"--force-with-lease={ref}:{expected}",
            self._remote_url(repository),
            f"{snapshot}:{ref}",
        )
        return snapshot

    def commits(self, worktree: Path, base: str) -> list[CommitInfo]:
        """The commits the branch adds on top of ``base``, oldest first."""
        return self._log(worktree, f"origin/{base}..HEAD")

    def commits_since(self, worktree: Path, revision: str) -> list[CommitInfo]:
        """The commits after ``revision`` up to HEAD, oldest first."""
        return self._log(worktree, f"{revision}..HEAD")

    def _log(self, worktree: Path, span: str) -> list[CommitInfo]:
        out = self._git(worktree, "log", "--reverse", "--format=%H%x00%B%x1e", span)
        commits = []
        for record in out.split(SEPARATOR):
            record = record.strip(NEWLINE)
            if record:
                sha, _, message = record.partition(NUL)
                commits.append(CommitInfo(sha=sha.strip(), message=message.strip()))
        return commits

    def head(self, worktree: Path) -> str:
        return self._git(worktree, "rev-parse", "HEAD").strip()

    def journal(self, worktree: Path) -> str | None:
        path = worktree / JOURNAL_FILE
        try:
            return path.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            return None

    def fork_point(self, worktree: Path, base: str) -> str:
        """The last commit the branch shares with the fetched ``base``: one GitHub already has."""
        return self._git(worktree, "merge-base", "HEAD", f"origin/{base}").strip()

    def merge_in(self, worktree: Path, base: str, message: str) -> bool:
        """Merge the freshly fetched ``base`` into the branch, keeping its history (F16.6). A
        conflict is aborted and reported as False."""
        self._git(worktree, "fetch", "--quiet", "origin")
        merged = self._try(worktree, "merge", "--quiet", "--no-ff", "-m", message, f"origin/{base}")
        if merged.returncode != 0:
            self._try(worktree, "merge", "--abort")
            return False
        return True

    def files(self, worktree: Path, sha: str) -> frozenset[str]:
        out = self._git(
            worktree,
            "diff-tree",
            "-r",
            "-m",
            "-z",
            "--root",
            "--no-commit-id",
            "--no-renames",
            "--name-only",
            sha,
        )
        return frozenset(name for name in out.split(NUL) if name)

    def cut(
        self,
        repository: str,
        source: Path,
        issue: int,
        branch: str,
        base: str,
        commits: Sequence[str],
    ) -> Path | None:
        """A worktree left by an earlier attempt is made anew: its commits came from ``source``."""
        clone = self._root(repository) / "clone"
        path = self.worktree_path(repository, issue)
        self._try(clone, "worktree", "remove", "--force", str(path))
        self._git(clone, "worktree", "prune")
        start = self.fork_point(source, base)
        self._git(clone, "worktree", "add", "--quiet", "-B", branch, str(path), start)
        if self._pick(path, commits):
            return path
        self._try(clone, "worktree", "remove", "--force", str(path))
        self._try(clone, "branch", "-D", branch)
        return None

    def retain(self, worktree: Path, base: str, commits: Sequence[str]) -> bool:
        before = self.head(worktree)
        self._git(worktree, "reset", "--quiet", "--hard", self.fork_point(worktree, base))
        if self._pick(worktree, commits):
            return True
        self._git(worktree, "reset", "--quiet", "--hard", before)
        return False

    def _pick(self, worktree: Path, commits: Sequence[str]) -> bool:
        """Copy commits onto the branch, signed like any other; a conflict is aborted."""
        picked = self._try(worktree, "cherry-pick", "--allow-empty", *commits)
        if picked.returncode != 0:
            log.warning("%s: commits not separated: %s", worktree, picked.stderr.strip())
            self._try(worktree, "cherry-pick", "--abort")
        return picked.returncode == 0

    def push_fast_forward(self, repository: str, worktree: Path, branch: str) -> str:
        if self.dry_run:
            return self._would_push(repository, worktree, branch)
        pushed = self._try(
            worktree,
            "push",
            "--quiet",
            "--porcelain",
            self._remote_url(repository),
            f"HEAD:refs/heads/{branch}",
        )
        if pushed.returncode != 0:
            output = pushed.stdout + pushed.stderr
            if "[rejected]" in output or "non-fast-forward" in output or "fetch first" in output:
                raise PushRejected(f"{branch} moved on GitHub; it is never overwritten")
            raise WorkspaceError(f"git push failed: {output.strip()}")
        return self.head(worktree)

    def take_up(self, worktree: Path, branch: str) -> None:
        """Fast-forward to what others pushed to ``branch`` since this worktree was left, such as
        regenerated files or the merge train's own merge commits. A diverged branch stays."""
        self._git(worktree, "fetch", "--quiet", "origin")
        self._try(worktree, "merge", "--quiet", "--ff-only", f"origin/{branch}")

    def rebase(self, worktree: Path, base: str) -> bool:
        """Rebase onto the freshly fetched ``base``. A conflict is aborted and reported as False."""
        self._git(worktree, "fetch", "--quiet", "origin")
        rebased = self._try(worktree, "rebase", "--quiet", f"origin/{base}")
        if rebased.returncode != 0:
            self._try(worktree, "rebase", "--abort")
            return False
        return True

    # --- remote ----------------------------------------------------------------------------------

    def push(self, repository: str, worktree: Path, branch: str, expected: str | None) -> str:
        """Push HEAD to ``branch`` only if the remote branch is still ``expected`` (None: none)."""
        if self.dry_run:
            return self._would_push(repository, worktree, branch)
        ref = f"refs/heads/{branch}"
        pushed = self._try(
            worktree,
            "push",
            "--quiet",
            "--porcelain",
            f"--force-with-lease={ref}:{expected or ''}",
            self._remote_url(repository),
            f"HEAD:{ref}",
        )
        if pushed.returncode != 0:
            output = pushed.stdout + pushed.stderr
            if "stale info" in output or "[rejected]" in output:
                raise PushRejected(f"{branch} changed on the remote: {output.strip()}")
            raise WorkspaceError(f"pushing {branch} failed: {output.strip()}")
        return self.head(worktree)

    def _would_push(self, repository: str, worktree: Path, branch: str) -> str:
        head = self.head(worktree)
        would(f"push {head} to {repository} refs/heads/{branch}")
        return head

    def remote_head(self, repository: str, branch: str) -> str | None:
        out = self._git(
            self._cache, "ls-remote", self._remote_url(repository), f"refs/heads/{branch}"
        )
        return out.split()[0] if out.strip() else None

    # --- clean-up --------------------------------------------------------------------------------

    def remove(self, repository: str, issue: int, branch: str) -> None:
        """Clean state after a pull request (F5.5): no worktree, no local branch."""
        clone = self._root(repository) / "clone"
        if not clone.exists():
            return
        path = self.worktree_path(repository, issue)
        self._try(clone, "worktree", "remove", "--force", str(path))
        self._git(clone, "worktree", "prune")
        self._try(clone, "branch", "-D", branch)
        # Branches an agent made on the side (backups before a rebase, ...) are left over once
        # their worktree is gone; everything of value was pushed. A checked-out branch stays.
        checked_out = set(self._checked_out(clone).values())
        for name in self._git(clone, "branch", "--format=%(refname:short)").split():
            if name not in checked_out:
                self._try(clone, "branch", "-D", name)

    def worktrees(self, repository: str) -> dict[int, str]:
        clone = self._root(repository) / "clone"
        if not clone.exists():
            return {}
        issues = (self._root(repository) / "issues").resolve()
        found = {}
        for path, branch in self._checked_out(clone).items():
            if path.parent == issues and path.name.isdigit():
                found[int(path.name)] = branch
        return found

    def _checked_out(self, clone: Path) -> dict[Path, str]:
        """Every worktree of the clone, the clone itself included, with its branch."""
        found: dict[Path, str] = {}
        path: Path | None = None
        for line in self._git(clone, "worktree", "list", "--porcelain").splitlines():
            if line.startswith("worktree "):
                path = Path(line.removeprefix("worktree ")).resolve()
            elif line.startswith("branch ") and path is not None:
                found[path] = line.removeprefix("branch refs/heads/")
        return found

    # --- git ----------------------------------------------------------------------------------

    def _has_ref(self, cwd: Path, ref: str) -> bool:
        return self._try(cwd, "rev-parse", "--verify", "--quiet", ref).returncode == 0

    def _try(
        self, cwd: Path, *args: str, env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        cwd.mkdir(parents=True, exist_ok=True)
        return subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",  # what git writes everywhere; the default is Windows' code page
            errors="replace",
            start_new_session=True,
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            env={
                **tool_environment(self._home),
                "LC_ALL": "C",
                "GIT_TERMINAL_PROMPT": "0",
                **(env or {}),
            },
            check=False,
        )

    def _git(self, cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
        result = self._try(cwd, *args, env=env)
        if result.returncode != 0:
            raise WorkspaceError(f"git {args[0]} failed: {result.stderr.strip()}")
        return result.stdout
