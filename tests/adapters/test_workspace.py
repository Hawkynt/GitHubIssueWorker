from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from github_issue_worker.adapters.workspace import PushRejected, Workspace, WorkspaceError

pytestmark = pytest.mark.external_interop

REPO = "Hawkynt/ShiftDiff"


def git(*args: str, cwd: Path, check: bool = True) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=check)
    return result.stdout.strip()


def commit(cwd: Path, message: str, name: str = "file.txt") -> str:
    (cwd / name).write_text(message, encoding="utf-8")
    git("add", "-A", cwd=cwd)
    git("-c", "commit.gpgsign=false", "commit", "-q", "-m", message, cwd=cwd)
    return git("rev-parse", "HEAD", cwd=cwd)


@pytest.fixture
def identity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    config = tmp_path / "gitconfig"
    config.write_text("[user]\n\tname = Jane Doe\n\temail = jane@example.org\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    return config


@pytest.fixture
def remote(tmp_path: Path, identity: Path) -> Path:
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    seed = tmp_path / "seed"
    subprocess.run(["git", "clone", "-q", str(bare), str(seed)], check=True, capture_output=True)
    commit(seed, "+ initial")
    git("push", "-q", "origin", "HEAD:main", cwd=seed)
    return bare


@pytest.fixture
def workspace(tmp_path: Path, remote: Path) -> Workspace:
    return Workspace(
        cache=tmp_path / "cache", remote_url=lambda repo: str(remote), home=Path.home()
    )


def test_a_worktree_is_created_on_a_fresh_branch_from_the_base(workspace: Workspace) -> None:
    tree = workspace.worktree(REPO, issue=42, branch="issue/42-retry", base="main")
    assert git("branch", "--show-current", cwd=tree) == "issue/42-retry"
    assert (tree / "file.txt").read_text(encoding="utf-8") == "+ initial"
    assert git("config", "user.name", cwd=tree) == "Jane Doe"
    assert git("config", "user.email", cwd=tree) == "jane@example.org"


def test_the_worktree_is_reused_when_the_issue_continues(workspace: Workspace) -> None:
    tree = workspace.worktree(REPO, 42, "issue/42-retry", "main")
    commit(tree, "* local work")
    again = workspace.worktree(REPO, 42, "issue/42-retry", "main")
    assert again == tree
    assert "* local work" in git("log", "--format=%s", cwd=again)


def test_manager_files_are_never_committed(workspace: Workspace) -> None:
    tree = workspace.worktree(REPO, 42, "issue/42-retry", "main")
    (tree / ".ghiw").mkdir()
    (tree / ".ghiw" / "outcome.json").write_text("{}", encoding="utf-8")
    assert git("status", "--porcelain", cwd=tree) == ""


def test_a_plain_git_push_from_the_worktree_fails(workspace: Workspace) -> None:
    tree = workspace.worktree(REPO, 42, "issue/42-retry", "main")
    commit(tree, "* sneaky")
    pushed = subprocess.run(["git", "push", "origin", "HEAD"], cwd=tree, capture_output=True)
    assert pushed.returncode != 0


def test_commits_lists_what_the_branch_adds(workspace: Workspace) -> None:
    tree = workspace.worktree(REPO, 42, "issue/42-retry", "main")
    commit(tree, "+ first\n\nbody one", "a.txt")
    commit(tree, "* second\n\nbody two", "b.txt")
    commits = workspace.commits(tree, base="main")
    assert [c.message.split("\n")[0] for c in commits] == ["+ first", "* second"]


def test_the_fork_point_is_the_base_commit_the_branch_started_from(
    workspace: Workspace, remote: Path
) -> None:
    started = git("rev-parse", "refs/heads/main", cwd=remote)
    tree = workspace.worktree(REPO, 42, "issue/42-retry", "main")
    commit(tree, "+ work\n\nbody", "a.txt")
    assert workspace.fork_point(tree, "main") == started


def test_the_manager_pushes_with_a_lease(workspace: Workspace, remote: Path) -> None:
    tree = workspace.worktree(REPO, 42, "issue/42-retry", "main")
    first = commit(tree, "+ one\n\nbody", "a.txt")
    workspace.push(REPO, tree, "issue/42-retry", expected=None)
    assert git("rev-parse", "refs/heads/issue/42-retry", cwd=remote) == first

    second = commit(tree, "+ two\n\nbody", "b.txt")
    workspace.push(REPO, tree, "issue/42-retry", expected=first)
    assert workspace.remote_head(REPO, "issue/42-retry") == second

    commit(tree, "+ three\n\nbody", "c.txt")
    with pytest.raises(PushRejected):  # someone else's commit is on the branch now
        workspace.push(REPO, tree, "issue/42-retry", expected=first)


def test_remove_leaves_a_clean_state(workspace: Workspace, tmp_path: Path) -> None:
    tree = workspace.worktree(REPO, 42, "issue/42-retry", "main")
    commit(tree, "+ work\n\nbody", "a.txt")
    workspace.remove(REPO, 42, "issue/42-retry")

    clone = workspace.clone(REPO)
    assert not tree.exists()
    assert git("worktree", "list", "--porcelain", cwd=clone).count("worktree ") == 1
    assert git("branch", "--format=%(refname:short)", cwd=clone) == "main"


def test_rebase_onto_a_moved_base(workspace: Workspace, remote: Path, tmp_path: Path) -> None:
    tree = workspace.worktree(REPO, 42, "issue/42-retry", "main")
    commit(tree, "+ mine\n\nbody", "mine.txt")
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(remote), str(other)], check=True, capture_output=True)
    commit(other, "+ theirs", "theirs.txt")
    git("push", "-q", "origin", "HEAD:main", cwd=other)

    assert workspace.rebase(tree, base="main") is True
    assert (tree / "theirs.txt").exists() and (tree / "mine.txt").exists()


def test_a_conflicting_rebase_is_abandoned_cleanly(
    workspace: Workspace, remote: Path, tmp_path: Path
) -> None:
    tree = workspace.worktree(REPO, 42, "issue/42-retry", "main")
    commit(tree, "+ mine\n\nbody", "file.txt")
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(remote), str(other)], check=True, capture_output=True)
    commit(other, "+ theirs", "file.txt")
    git("push", "-q", "origin", "HEAD:main", cwd=other)

    assert workspace.rebase(tree, base="main") is False
    assert git("status", "--porcelain", cwd=tree) == ""
    assert (tree / "file.txt").read_text(encoding="utf-8") == "+ mine\n\nbody"


def test_no_identity_anywhere_is_an_error(
    tmp_path: Path, remote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = tmp_path / "empty-gitconfig"
    empty.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    workspace = Workspace(cache=tmp_path / "c2", remote_url=lambda r: str(remote), home=tmp_path)
    with pytest.raises(WorkspaceError, match=r"user\.name"):
        workspace.clone(REPO)


def test_remove_also_drops_branches_an_agent_left_behind(workspace: Workspace) -> None:
    kept = workspace.worktree(REPO, issue=7, branch="issue/7-kept", base="main")
    gone = workspace.worktree(REPO, issue=8, branch="issue/8-gone", base="main")
    git("branch", "backup/issue8-before-rebase", cwd=gone)
    workspace.remove(REPO, 8, "issue/8-gone")
    branches = git("branch", "--format=%(refname:short)", cwd=kept).split()
    assert "issue/8-gone" not in branches and "backup/issue8-before-rebase" not in branches
    assert "issue/7-kept" in branches  # still checked out in its worktree
    assert workspace.worktrees(REPO) == {7: "issue/7-kept"}


def test_the_journal_is_read_from_the_worktree_and_is_none_when_missing(tmp_path: Path) -> None:
    workspace = Workspace(tmp_path / "cache", lambda repository: "", tmp_path)
    assert workspace.journal(tmp_path) is None
    (tmp_path / ".ghiw").mkdir()
    (tmp_path / ".ghiw" / "journal.md").write_text("## Done\n- a\n", encoding="utf-8")
    assert workspace.journal(tmp_path) == "## Done\n- a\n"


def test_removal_checkpoint_restores_commits_dirty_files_and_journal_on_another_machine(
    workspace: Workspace, remote: Path, tmp_path: Path
) -> None:
    tree = workspace.worktree(REPO, 42, "issue/42-retry", "main")
    head = commit(tree, "+ committed work", "committed.txt")
    (tree / "file.txt").write_text("uncommitted change\n", encoding="utf-8")
    (tree / "new.bin").write_bytes(bytes(range(256)))
    (tree / ".ghiw").mkdir()
    (tree / ".ghiw" / "journal.md").write_text(
        "Continue the remaining scenarios.\n", encoding="utf-8"
    )
    (tree / ".ghiw" / "prompt.md").write_text("transient input", encoding="utf-8")
    status = git("status", "--porcelain", cwd=tree)
    checkpoint = workspace.checkpoint(REPO, 42, "issue/42-retry", "main")
    assert git("rev-parse", f"{checkpoint}^", cwd=remote) == head
    assert git("rev-parse", "HEAD", cwd=tree) == head
    assert git("status", "--porcelain", cwd=tree) == status
    assert workspace.remote_head(REPO, "issue/42-retry") is None

    other = Workspace(tmp_path / "other-machine", lambda repo: str(remote), Path.home())
    restored = other.worktree(REPO, 42, "issue/42-retry", "main")
    assert git("rev-parse", "HEAD", cwd=restored) == head
    assert (restored / "committed.txt").exists()
    assert (restored / "file.txt").read_text(encoding="utf-8") == "uncommitted change\n"
    assert (restored / "new.bin").read_bytes() == bytes(range(256))
    assert (restored / ".ghiw" / "journal.md").read_text(
        encoding="utf-8"
    ) == "Continue the remaining scenarios.\n"
    assert not (restored / ".ghiw" / "prompt.md").exists()
    assert "file.txt" in git("diff", "--name-only", cwd=restored)
    assert "?? new.bin" in git("status", "--porcelain", cwd=restored)


def test_checkpoint_preserves_deletions_and_does_not_modify_the_index(workspace: Workspace) -> None:
    tree = workspace.worktree(REPO, 9, "issue/9", "main")
    (tree / "staged.txt").write_text("staged", encoding="utf-8")
    git("add", "staged.txt", cwd=tree)
    (tree / "file.txt").unlink()
    before = git("status", "--porcelain", cwd=tree)
    workspace.checkpoint(REPO, 9, "issue/9", "main")
    assert git("status", "--porcelain", cwd=tree) == before


def test_checkpoint_retries_reuse_remote_checkpoint_when_local_worktree_is_missing(
    workspace: Workspace, remote: Path
) -> None:
    tree = workspace.worktree(REPO, 42, "issue/42", "main")
    commit(tree, "+ saved")
    saved = workspace.checkpoint(REPO, 42, "issue/42", "main")
    workspace.remove(REPO, 42, "issue/42")
    assert workspace.checkpoint(REPO, 42, "issue/42", "main") == saved


def test_checkpoint_restores_deleted_files_as_uncommitted_deletions(
    workspace: Workspace, remote: Path, tmp_path: Path
) -> None:
    tree = workspace.worktree(REPO, 9, "issue/9", "main")
    (tree / "file.txt").unlink()
    workspace.checkpoint(REPO, 9, "issue/9", "main")
    other = Workspace(tmp_path / "other-deletion", lambda repo: str(remote), Path.home())
    restored = other.worktree(REPO, 9, "issue/9", "main")
    assert not (restored / "file.txt").exists()
    assert (
        " D file.txt" in git("status", "--porcelain", cwd=restored)
        or git("status", "--porcelain", cwd=restored) == "D file.txt"
    )
    assert git("show", "HEAD:file.txt", cwd=restored) == "+ initial"


def test_checkpoint_publication_rejects_a_concurrent_wip_change_without_losing_local_work(
    workspace: Workspace, remote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = workspace.worktree(REPO, 9, "issue/9", "main")
    workspace.checkpoint(REPO, 9, "issue/9", "main")
    (tree / "new.txt").write_text("keep me", encoding="utf-8")
    original = workspace._git

    def race(cwd: Path, *args: str, **kwargs: Any) -> str:
        if args[0] == "push":
            git("update-ref", "refs/ghiw/wip/9", "refs/heads/main", cwd=remote)
        return original(cwd, *args, **kwargs)

    monkeypatch.setattr(workspace, "_git", race)
    with pytest.raises(WorkspaceError):
        workspace.checkpoint(REPO, 9, "issue/9", "main")
    assert (tree / "new.txt").read_text(encoding="utf-8") == "keep me"
    assert git("rev-parse", "refs/ghiw/wip/9", cwd=remote) == git("rev-parse", "main", cwd=remote)


def test_fresh_run_does_not_restore_a_prior_runs_checkpoint(workspace: Workspace) -> None:
    tree = workspace.worktree(REPO, 9, "issue/9", "main")
    (tree / "old.txt").write_text("old work", encoding="utf-8")
    workspace.checkpoint(REPO, 9, "issue/9", "main")
    workspace.remove(REPO, 9, "issue/9")
    fresh = workspace.worktree(REPO, 9, "issue/9", "main", resume=False)
    assert not (fresh / "old.txt").exists()


def test_removal_checkpoint_preserves_local_branch_commits_when_worktree_was_removed(
    workspace: Workspace, remote: Path
) -> None:
    tree = workspace.worktree(REPO, 9, "issue/9", "main")
    head = commit(tree, "+ unpushed work")
    clone = workspace.clone(REPO)
    git("worktree", "remove", str(tree), cwd=clone)
    saved = workspace.checkpoint(REPO, 9, "issue/9", "main")
    assert git("rev-parse", f"{saved}^", cwd=remote) == head


def test_checkpoint_includes_force_staged_ignored_source_without_changing_the_index(
    workspace: Workspace, remote: Path, tmp_path: Path
) -> None:
    tree = workspace.worktree(REPO, 9, "issue/9", "main")
    (tree / ".gitignore").write_text("ignored-source.txt\n", encoding="utf-8")
    (tree / "ignored-source.txt").write_text("intentionally staged", encoding="utf-8")
    git("add", "-f", "ignored-source.txt", cwd=tree)
    before = git("diff", "--cached", cwd=tree)
    workspace.checkpoint(REPO, 9, "issue/9", "main")
    other = Workspace(tmp_path / "other-staging", lambda repo: str(remote), Path.home())
    restored = other.worktree(REPO, 9, "issue/9", "main")
    assert (restored / "ignored-source.txt").read_text(encoding="utf-8") == "intentionally staged"
    assert git("diff", "--cached", cwd=tree) == before


def test_a_cached_clone_follows_a_changed_remote_url(tmp_path: Path, remote: Path) -> None:
    moved = tmp_path / "moved.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(remote), str(moved)], check=True)
    old = Workspace(tmp_path / "cache", lambda repo: str(remote), Path.home())
    clone = old.clone(REPO)

    new = Workspace(tmp_path / "cache", lambda repo: str(moved), Path.home())
    assert new.clone(REPO) == clone
    assert git("config", "remote.origin.url", cwd=clone) == str(moved)


def test_a_repository_has_a_clone_only_once_it_was_cloned(workspace: Workspace) -> None:
    assert not workspace.has_clone(REPO)
    workspace.clone(REPO)
    assert workspace.has_clone(REPO)
    assert not workspace.has_clone("Hawkynt/Other")


def test_a_moved_base_is_merged_in_keeping_the_branch_history(
    workspace: Workspace, remote: Path, tmp_path: Path
) -> None:
    tree = workspace.worktree(REPO, issue=7, branch="feature", base="main")
    mine = commit(tree, "+ mine", name="mine.txt")
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(remote), str(other)], check=True)
    commit(other, "+ base moved", name="base.txt")
    git("push", "-q", "origin", "HEAD:main", cwd=other)

    assert workspace.merge_in(tree, "main", "* main merged into the branch\n\n* takes it up")
    assert (tree / "base.txt").exists()
    assert git("rev-parse", "HEAD^1", cwd=tree) == mine  # nothing of the branch was rewritten
    added = workspace.commits_since(tree, mine)
    assert added[-1].message.startswith("* main merged into the branch")
    assert mine not in {c.sha for c in added}


def test_a_conflicting_merge_is_abandoned_cleanly(
    workspace: Workspace, remote: Path, tmp_path: Path
) -> None:
    tree = workspace.worktree(REPO, issue=8, branch="clash", base="main")
    commit(tree, "+ mine", name="file.txt")
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(remote), str(other)], check=True)
    commit(other, "+ theirs", name="file.txt")
    git("push", "-q", "origin", "HEAD:main", cwd=other)

    assert not workspace.merge_in(tree, "main", "* main merged")
    assert git("status", "--porcelain", cwd=tree) == ""


def test_a_fast_forward_push_never_overwrites_commits_it_does_not_have(
    workspace: Workspace, remote: Path, tmp_path: Path
) -> None:
    tree = workspace.worktree(REPO, issue=9, branch="theirs", base="main")
    commit(tree, "+ first", name="a.txt")
    first = workspace.push_fast_forward(REPO, tree, "theirs")
    assert git("rev-parse", "refs/heads/theirs", cwd=remote) == first

    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", "-b", "theirs", str(remote), str(other)], check=True)
    commit(other, "+ the author pushed meanwhile", name="b.txt")
    git("push", "-q", "origin", "HEAD:theirs", cwd=other)
    author = git("rev-parse", "HEAD", cwd=other)

    commit(tree, "+ second", name="c.txt")
    with pytest.raises(PushRejected):
        workspace.push_fast_forward(REPO, tree, "theirs")
    assert git("rev-parse", "refs/heads/theirs", cwd=remote) == author


# --- F16.5: a pull request from a fork is worked on its own branch, pushed back to the fork -----

FORK = "someone/ShiftDiff"


@pytest.fixture
def fork(tmp_path: Path, remote: Path) -> tuple[Path, str]:
    """A fork whose ``main`` carries the author's commit, which the upstream sees only as
    ``refs/pull/7/head``, as GitHub shows it."""
    bare = tmp_path / "fork.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(remote), str(bare)], check=True)
    author = tmp_path / "author"
    subprocess.run(["git", "clone", "-q", str(bare), str(author)], check=True, capture_output=True)
    head = commit(author, "wip", name="feature.txt")
    git("push", "-q", "origin", "HEAD:main", cwd=author)
    git("push", "-q", str(remote), "HEAD:refs/pull/7/head", cwd=author)
    return bare, head


@pytest.fixture
def forked(tmp_path: Path, remote: Path, fork: tuple[Path, str]) -> Workspace:
    def url(repository: str) -> str:
        return str(fork[0] if repository == FORK else remote)

    return Workspace(cache=tmp_path / "cache", remote_url=url, home=Path.home())


def test_a_fork_pull_request_is_checked_out_from_its_pull_head(
    forked: Workspace, fork: tuple[Path, str]
) -> None:
    tree = forked.fork_worktree(REPO, 7, "main")
    assert git("rev-parse", "HEAD", cwd=tree) == fork[1]
    assert git("branch", "--show-current", cwd=tree) == "pull/7"
    assert forked.fork_worktree(REPO, 7, "main") == tree


def test_a_fork_pull_request_is_pushed_back_to_the_forks_branch_only(
    forked: Workspace, fork: tuple[Path, str], remote: Path
) -> None:
    upstream = git("rev-parse", "refs/heads/main", cwd=remote)
    tree = forked.fork_worktree(REPO, 7, "main")
    commit(tree, "+ the worker's fix", name="fix.txt")
    head = forked.push_fast_forward(FORK, tree, "main")
    assert git("rev-parse", "refs/heads/main", cwd=fork[0]) == head
    assert git("rev-parse", "HEAD^", cwd=tree) == fork[1]  # on top of the author's commit
    assert git("rev-parse", "refs/heads/main", cwd=remote) == upstream
    assert forked.remote_head(FORK, "main") == head


def test_the_change_against_the_base_names_each_file_and_shows_the_diff(
    forked: Workspace,
) -> None:
    tree = forked.fork_worktree(REPO, 7, "main")
    change = forked.change(tree, "main")
    assert "feature.txt" in change.splitlines()[0]
    assert "+wip" in change


def test_a_long_change_is_cut_to_the_limit_and_says_so(forked: Workspace) -> None:
    tree = forked.fork_worktree(REPO, 7, "main")
    commit(tree, "x" * 5000, name="big.txt")
    change = forked.change(tree, "main", limit=1000)
    assert len(change) < 1200 and change.endswith("(the diff is cut here; run git diff for all)")


@pytest.fixture
def dry_workspace(tmp_path: Path, remote: Path) -> Workspace:
    return Workspace(
        cache=tmp_path / "cache",
        remote_url=lambda repo: str(remote),
        home=Path.home(),
        dry_run=True,
    )


def _remote_refs(remote: Path) -> str:
    return git("for-each-ref", "--format=%(refname) %(objectname)", cwd=remote)


def test_given_dry_run_when_the_branch_is_pushed_then_none_is_and_the_local_head_returns(
    dry_workspace: Workspace, remote: Path, caplog: pytest.LogCaptureFixture
) -> None:
    before = _remote_refs(remote)
    tree = dry_workspace.worktree(REPO, 42, "issue/42-retry", "main")
    head = commit(tree, "+ one\n\nbody", "a.txt")

    with caplog.at_level("INFO"):
        assert dry_workspace.push(REPO, tree, "issue/42-retry", expected=None) == head
        assert dry_workspace.push_fast_forward(REPO, tree, "issue/42-retry") == head

    assert _remote_refs(remote) == before
    assert caplog.text.count("dry run, not written: push") == 2
    assert "refs/heads/issue/42-retry" in caplog.text


def test_given_a_dry_run_when_a_checkpoint_is_taken_then_nothing_is_pushed_and_it_is_logged(
    dry_workspace: Workspace, remote: Path, caplog: pytest.LogCaptureFixture
) -> None:
    before = _remote_refs(remote)
    tree = dry_workspace.worktree(REPO, 42, "issue/42-retry", "main")
    commit(tree, "+ one\n\nbody", "a.txt")

    with caplog.at_level("INFO"):
        snapshot = dry_workspace.checkpoint(REPO, 42, "issue/42-retry", "main")

    assert snapshot
    assert _remote_refs(remote) == before
    assert "dry run, not written: push" in caplog.text and "refs/ghiw/wip/42" in caplog.text


def test_commits_others_pushed_are_taken_up_and_a_diverged_branch_stays(
    workspace: Workspace, tmp_path: Path
) -> None:
    # F7.9: the screenshot job or the merge train may push while no worker holds the issue.
    tree = workspace.worktree(REPO, 42, "issue/42-retry", "main")
    commit(tree, "+ retry")
    workspace.push(REPO, tree, "issue/42-retry", None)
    seed = tmp_path / "seed"
    git("fetch", "-q", "origin", cwd=seed)
    git("checkout", "-q", "issue/42-retry", cwd=seed)
    pushed = commit(seed, "* screenshots", "shot.txt")
    git("push", "-q", "origin", "HEAD", cwd=seed)

    workspace.take_up(tree, "issue/42-retry")
    assert workspace.head(tree) == pushed

    own = commit(tree, "+ more", "more.txt")
    commit(seed, "* other screenshots", "shot.txt")
    git("push", "-q", "origin", "HEAD", cwd=seed)
    workspace.take_up(tree, "issue/42-retry")
    assert workspace.head(tree) == own


def test_commits_are_cut_onto_a_branch_of_their_own(workspace: Workspace, remote: Path) -> None:
    tree = workspace.worktree(REPO, 1, "issue/1-a", "main")
    one = commit(tree, "+ one (#1)", "a.txt")
    two = commit(tree, "# two (#2)\n\n# a crash", "b.txt")
    more = commit(tree, "+ more (#2)", "ü b.txt")
    git("mv", "a.txt", "c.txt", cwd=tree)
    moved = commit(tree, "* moved (#1)", "d.txt")
    assert workspace.files(tree, more) == {"ü b.txt"}
    assert workspace.files(tree, moved) == {"a.txt", "c.txt", "d.txt"}

    part = workspace.cut(REPO, tree, 2, "issue/2-b", "main", [two, more])
    assert part == workspace.worktree_path(REPO, 2)
    again = workspace.cut(REPO, tree, 2, "issue/2-b", "main", [two, more])  # after a crash
    assert again == part and git("branch", "--show-current", cwd=part) == "issue/2-b"
    messages = [c.message for c in workspace.commits(part, "main")]
    assert messages == ["# two (#2)\n\n# a crash", "+ more (#2)"]
    assert not (part / "a.txt").exists() and (part / "b.txt").exists()

    assert workspace.retain(tree, "main", [one, moved])
    kept = [c.message for c in workspace.commits(tree, "main")]
    assert kept == ["+ one (#1)", "* moved (#1)"] and not (tree / "b.txt").exists()
    workspace.push(REPO, part, "issue/2-b", expected=None)
    assert workspace.remote_head(REPO, "issue/2-b") == workspace.head(part)


def test_commits_that_need_others_are_not_cut_and_nothing_is_lost(workspace: Workspace) -> None:
    tree = workspace.worktree(REPO, 1, "issue/1-a", "main")
    commit(tree, "+ one (#1)", "a.txt")
    head = commit(tree, "+ two (#2)", "a.txt")
    assert workspace.cut(REPO, tree, 2, "issue/2-b", "main", [head]) is None
    assert not workspace.worktree_path(REPO, 2).exists()
    assert not workspace.retain(tree, "main", [head])
    assert workspace.head(tree) == head and git("status", "--porcelain", cwd=tree) == ""
