"""Git worktree management used by the workflow.

Each work item gets an isolated worktree under
``~/.agentic-project-board/worktrees/project-<id>/<work_item_id>-<slug>``.
The manager exposes async helpers since the workflow runs in an async loop.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path

from app.text_utils import slugify, truncate

UNTRACKED_REVIEW_FILE_LIMIT = 20
UNTRACKED_REVIEW_FILE_BYTES = 20_000
UNTRACKED_REVIEW_TOTAL_BYTES = 80_000


class WorktreeError(RuntimeError):
    """Raised when a git operation fails."""


def get_effective_worktree_root(project_id: int) -> Path:
    return (
        Path.home() / ".agentic-project-board" / "worktrees" / f"project-{project_id}"
    ).resolve()


async def _run_git(repo_path: Path, *args: str, timeout: int = 120) -> str:
    proc = await asyncio.create_subprocess_exec(
        "git",
        *args,
        cwd=str(repo_path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError as exc:
        proc.kill()
        await proc.wait()
        raise WorktreeError(f"git timed out: {' '.join(args)}") from exc
    if proc.returncode != 0:
        message = (stderr_b or stdout_b).decode("utf-8", errors="replace").strip()
        raise WorktreeError(message or f"git {args[0]} failed")
    return stdout_b.decode("utf-8", errors="replace")


@dataclass(frozen=True)
class WorktreeManager:
    repo_path: Path
    base_branch: str
    project_id: int

    async def ensure(self, work_item_id: int, title: str, *, branch_name: str | None) -> tuple[str, Path]:
        if not self.repo_path.exists():
            raise WorktreeError(f"Repo path does not exist: {self.repo_path}")
        await _run_git(self.repo_path, "rev-parse", "--is-inside-work-tree")
        await _run_git(self.repo_path, "rev-parse", "--verify", f"{self.base_branch}^{{commit}}")

        slug = slugify(title)
        branch = branch_name or f"agent/{work_item_id}-{slug}"
        worktree_root = get_effective_worktree_root(self.project_id)
        worktree_root.mkdir(parents=True, exist_ok=True)
        path = worktree_root / f"{work_item_id}-{slug}"

        # Branch
        result = await asyncio.create_subprocess_exec(
            "git", "show-ref", "--verify", "--quiet", f"refs/heads/{branch}",
            cwd=str(self.repo_path),
        )
        await result.wait()
        if result.returncode != 0:
            await _run_git(self.repo_path, "branch", branch, self.base_branch)

        # Worktree
        if path.exists() and not (path / ".git").exists():
            raise WorktreeError(f"Path exists but is not a git worktree: {path}")
        if not path.exists():
            await _run_git(self.repo_path, "worktree", "add", str(path), branch)

        return branch, path

    async def remove(
        self,
        *,
        branch_name: str | None,
        worktree_path: str | None,
        work_item_id: int | None = None,
        title: str | None = None,
    ) -> None:
        """Delete the worktree and the agent branch. Safe to call repeatedly.

        Refuses to operate on branches outside the ``agent/`` namespace so a
        misconfigured ``branch_name`` can't wipe the user's working branch.
        """
        if not self.repo_path.exists():
            return
        worktree_root = get_effective_worktree_root(self.project_id)
        branch_names = [branch_name] if branch_name else []
        target_paths: list[Path] = []

        if worktree_path:
            target_paths.append(Path(worktree_path).expanduser().resolve())
        if work_item_id is not None and title is not None:
            slug = slugify(title)
            default_branch = f"agent/{work_item_id}-{slug}"
            if default_branch not in branch_names:
                branch_names.append(default_branch)
            default_path = worktree_root / f"{work_item_id}-{slug}"
            if default_path not in target_paths:
                target_paths.append(default_path)

        for target_path in target_paths:
            if target_path == worktree_root or not target_path.is_relative_to(worktree_root):
                raise WorktreeError(f"Refusing to remove worktree outside isolated worktree root: {target_path}")

        for target_path in target_paths:
            if not target_path.exists():
                continue
            if not (target_path / ".git").exists():
                raise WorktreeError(f"Worktree path exists but is not a git worktree: {target_path}")
            current_branch = (await _run_git(target_path, "branch", "--show-current")).strip()
            if current_branch and current_branch not in branch_names:
                branch_names.append(current_branch)

        def safe_branch(name: str) -> bool:
            if work_item_id is not None:
                return name.startswith(f"agent/{work_item_id}-")
            return name.startswith("agent/")

        for name in branch_names:
            if name and not safe_branch(name):
                raise WorktreeError(f"Refusing to delete unsafe branch during reset: {name}")

        for target_path in target_paths:
            if target_path.exists():
                await _run_git(self.repo_path, "worktree", "remove", "--force", str(target_path))

        for name in dict.fromkeys(branch_names):
            if not name:
                continue
            exists = await asyncio.create_subprocess_exec(
                "git", "show-ref", "--verify", "--quiet", f"refs/heads/{name}",
                cwd=str(self.repo_path),
            )
            await exists.wait()
            if exists.returncode == 0:
                await _run_git(self.repo_path, "branch", "-D", name)


async def remove_worktree_for_work_item(
    *,
    repo_path: str | None,
    base_branch: str | None,
    project_id: int,
    branch_name: str | None,
    worktree_path: str | None,
    work_item_id: int | None = None,
    title: str | None = None,
) -> None:
    """Convenience wrapper used by the reset endpoint."""
    if not repo_path or not base_branch:
        return
    manager = WorktreeManager(
        repo_path=Path(repo_path).expanduser().resolve(),
        base_branch=base_branch,
        project_id=project_id,
    )
    await manager.remove(
        branch_name=branch_name,
        worktree_path=worktree_path,
        work_item_id=work_item_id,
        title=title,
    )


async def diff_against_base(worktree_path: Path, base_branch: str) -> str:
    """Return review input for committed, uncommitted, and untracked changes."""
    if not worktree_path.exists():
        return ""
    sections: list[str] = []
    try:
        status = await _run_git(worktree_path, "status", "--short")
    except WorktreeError:
        status = ""
    if status.strip():
        sections.append(f"Git status:\n{status.strip()}")

    for label, args in (
        ("Committed diff against base", ["diff", f"{base_branch}...HEAD", "--", ":(exclude)*.lock"]),
        ("Working tree diff", ["diff", "HEAD", "--", ":(exclude)*.lock"]),
    ):
        try:
            diff = await _run_git(worktree_path, *args)
        except WorktreeError:
            diff = ""
        if diff.strip():
            sections.append(f"{label}:\n{diff.strip()}")

    untracked = await _untracked_review_contents(worktree_path)
    if untracked:
        sections.append(f"Untracked files:\n{untracked}")

    review_input = "\n\n".join(sections)
    if len(review_input) > UNTRACKED_REVIEW_TOTAL_BYTES:
        review_input = truncate(review_input, UNTRACKED_REVIEW_TOTAL_BYTES) or review_input[:UNTRACKED_REVIEW_TOTAL_BYTES]
    return review_input


async def _untracked_review_contents(worktree_path: Path) -> str:
    try:
        output = await _run_git(worktree_path, "ls-files", "--others", "--exclude-standard", "-z")
    except WorktreeError:
        return ""
    paths = [path for path in output.split("\x00") if path and not path.endswith(".lock")]
    sections: list[str] = []
    total = 0
    for relative in paths[:UNTRACKED_REVIEW_FILE_LIMIT]:
        file_path = (worktree_path / relative).resolve()
        if not file_path.is_file() or not file_path.is_relative_to(worktree_path.resolve()):
            continue
        try:
            data = file_path.read_bytes()[:UNTRACKED_REVIEW_FILE_BYTES]
        except OSError:
            continue
        text = data.decode("utf-8", errors="replace")
        total += len(text)
        if total > UNTRACKED_REVIEW_TOTAL_BYTES:
            remaining = max(0, UNTRACKED_REVIEW_TOTAL_BYTES - (total - len(text)))
            text = text[:remaining]
        sections.append(f"--- {relative}\n{text.rstrip()}")
        if total >= UNTRACKED_REVIEW_TOTAL_BYTES:
            break
    return "\n\n".join(sections)


async def collect_file_changes(worktree_path: Path) -> list[tuple[str, str]]:
    """Return a list of ``(change_type, file_path)`` from ``git status --porcelain``."""
    if not worktree_path.exists():
        return []
    try:
        status = await _run_git(worktree_path, "status", "--porcelain", "-z")
    except WorktreeError:
        return []
    entries: list[tuple[str, str]] = []
    for raw in status.split("\x00"):
        line = raw.rstrip("\n")
        if len(line) < 4:
            continue
        code = line[:2]
        rest = line[3:]
        path = rest.split(" -> ", 1)[1] if " -> " in rest else rest
        if code == "??" or "A" in code:
            change_type = "added"
        elif "R" in code:
            change_type = "renamed"
        elif "D" in code:
            change_type = "deleted"
        else:
            change_type = "modified"
        entries.append((change_type, path))
    return entries
