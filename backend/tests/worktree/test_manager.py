from __future__ import annotations

import pytest

from app.worktree.manager import (
    WorktreeError,
    diff_against_base,
    get_effective_worktree_root,
    remove_worktree_for_work_item,
)
from tests.helpers import init_git_repo, run_cmd

pytestmark = pytest.mark.asyncio


async def test_diff_against_base_includes_uncommitted_and_untracked_files(tmp_path) -> None:
    repo = tmp_path / "repo"
    await init_git_repo(repo)

    (repo / "README.md").write_text("initial\nchanged\n")
    (repo / "new.txt").write_text("new content\n")

    diff = await diff_against_base(repo, "main")

    assert "README.md" in diff
    assert "changed" in diff
    assert "new.txt" in diff
    assert "new content" in diff


async def test_remove_refuses_worktree_path_outside_agent_root(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    repo = tmp_path / "repo"
    await init_git_repo(repo)
    await run_cmd("git", "branch", "feature/keep", "main", cwd=repo)
    outside = tmp_path / "outside-worktree"
    await run_cmd("git", "worktree", "add", str(outside), "feature/keep", cwd=repo)

    with pytest.raises(WorktreeError, match="outside isolated worktree root"):
        await remove_worktree_for_work_item(
            repo_path=str(repo),
            base_branch="main",
            project_id=1,
            branch_name="feature/keep",
            worktree_path=str(outside),
        )

    assert outside.exists()


async def test_remove_refuses_plain_directory_inside_agent_root(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    repo = tmp_path / "repo"
    await init_git_repo(repo)
    plain_dir = get_effective_worktree_root(1) / "plain-dir"
    plain_dir.mkdir(parents=True)

    with pytest.raises(WorktreeError, match="not a git worktree"):
        await remove_worktree_for_work_item(
            repo_path=str(repo),
            base_branch="main",
            project_id=1,
            branch_name="agent/1-ticket",
            worktree_path=str(plain_dir),
        )

    assert plain_dir.exists()
