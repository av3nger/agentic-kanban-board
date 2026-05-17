"""Persist file changes from the worktree's git status."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from langgraph.types import Command
from sqlalchemy import delete

from app.db.enums import FileChangeType
from app.db.models import FileChange, WorkItem
from app.db.session import session_scope
from app.workflow.context import emit_task
from app.workflow.state import WorkflowState
from app.worktree.manager import collect_file_changes


async def collect_files_node(state: WorkflowState) -> Command[Literal["review"]]:
    emit_task(node_id="collect_file_changes", label="Collect File Changes", status="running")
    async with session_scope() as session:
        item = await session.get(WorkItem, state["work_item_id"])
        if item is None or not item.worktree_path:
            emit_task(
                node_id="collect_file_changes",
                label="Collect File Changes",
                status="skipped",
            )
            return Command(goto="review", update={"files_collected": True})
        worktree = Path(item.worktree_path)
        changes = await collect_file_changes(worktree)

        await session.execute(
            delete(FileChange).where(FileChange.work_item_id == item.id)
        )
        for change_type, file_path in changes:
            session.add(
                FileChange(
                    work_item_id=item.id,
                    file_path=file_path,
                    change_type=FileChangeType(change_type),
                )
            )

    emit_task(
        node_id="collect_file_changes",
        label="Collect File Changes",
        status="completed",
        detail=f"{len(changes)} changes",
    )
    return Command(goto="review", update={"files_collected": True})
