"""The issue's working copy, as the issue run needs it (F5)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True, slots=True)
class CommitInfo:
    sha: str
    message: str


class WorkspacePort(Protocol):
    def worktree(
        self, repository: str, issue: int, branch: str, base: str, resume: bool = True
    ) -> Path: ...
    def fork_worktree(self, repository: str, issue: int, base: str) -> Path:
        """A fork's pull request, checked out from ``refs/pull/<n>/head`` (F16.5)."""
        ...

    def change(self, worktree: Path, base: str, limit: int = 20_000) -> str:
        """What the branch changes against ``base``: the files, then the diff, cut at ``limit``."""
        ...

    def checkpoint(self, repository: str, issue: int, branch: str, base: str) -> str: ...
    def commits(self, worktree: Path, base: str) -> list[CommitInfo]: ...
    def head(self, worktree: Path) -> str: ...
    def fork_point(self, worktree: Path, base: str) -> str:
        """The base commit the branch started from, which the remote already has."""
        ...

    def take_up(self, worktree: Path, branch: str) -> None:
        """Fast-forward to what others pushed to ``branch``; a branch that diverged stays."""
        ...

    def rebase(self, worktree: Path, base: str) -> bool: ...
    def merge_in(self, worktree: Path, base: str, message: str) -> bool:
        """Merge the fetched ``base`` into the branch; False, aborted, on a conflict."""
        ...

    def commits_since(self, worktree: Path, revision: str) -> list[CommitInfo]:
        """The commits after ``revision`` up to HEAD, oldest first."""
        ...

    def files(self, worktree: Path, sha: str) -> frozenset[str]:
        """The files a commit changes; a renamed one under both names."""
        ...

    def cut(
        self,
        repository: str,
        source: Path,
        issue: int,
        branch: str,
        base: str,
        commits: Sequence[str],
    ) -> Path | None:
        """Put these commits of ``source`` alone onto ``branch`` in a worktree of ``issue``
        (F4.10); None, and no worktree, when they do not apply without the others."""
        ...

    def retain(self, worktree: Path, base: str, commits: Sequence[str]) -> bool:
        """Drop all commits but these from the branch; False, and unchanged, when they do not
        apply without the others."""
        ...

    def push_fast_forward(self, repository: str, worktree: Path, branch: str) -> str:
        """Push HEAD to ``branch`` only as a fast-forward; never overwrites anyone's commits."""
        ...

    def push(self, repository: str, worktree: Path, branch: str, expected: str | None) -> str: ...
    def remote_head(self, repository: str, branch: str) -> str | None: ...
    def remove(self, repository: str, issue: int, branch: str) -> None: ...
    def journal(self, worktree: Path) -> str | None:
        """The agent's journal in the worktree (``.ghiw/journal.md``), or None when it has none."""
        ...

    def worktrees(self, repository: str) -> dict[int, str]:
        """The issues that have a worktree on this machine, with the branch it has checked out."""
        ...
