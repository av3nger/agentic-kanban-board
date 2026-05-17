"""Create the isolated git worktree for a work item."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from langgraph.types import Command

from app.db.session import session_scope
from app.workflow.context import emit_task, load_work_item
from app.workflow.state import WorkflowState
from app.worktree.manager import WorktreeError, WorktreeManager


async def prepare_worktree_node(state: WorkflowState) -> Command[Literal["plan", "block"]]:
    emit_task(node_id="prepare_worktree", label="Prepare Worktree", status="running")
    async with session_scope() as session:
        item = await load_work_item(session, state["work_item_id"])
        project = item.project
        if not project.repo_path or not project.base_branch:
            emit_task(
                node_id="prepare_worktree",
                label="Prepare Worktree",
                status="error",
                detail="Missing repo_path or base_branch",
            )
            return Command(
                goto="block",
                update={"block_reason": "Project repo_path/base_branch not configured"},
            )
        manager = WorktreeManager(
            repo_path=Path(project.repo_path).expanduser().resolve(),
            base_branch=project.base_branch,
            project_id=project.id,
        )
        try:
            branch, path = await manager.ensure(
                item.id, item.title, branch_name=item.branch_name
            )
        except WorktreeError as exc:
            emit_task(
                node_id="prepare_worktree",
                label="Prepare Worktree",
                status="error",
                detail=str(exc),
            )
            return Command(goto="block", update={"block_reason": str(exc)})

        item.branch_name = branch
        item.worktree_path = str(path)

    emit_task(
        node_id="prepare_worktree",
        label="Prepare Worktree",
        status="completed",
        detail=str(path),
    )
    return Command(goto="plan", update={"worktree_ready": True})
