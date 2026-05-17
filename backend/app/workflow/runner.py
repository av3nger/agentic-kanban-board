"""Drive the LangGraph workflow and project its stream into the persistence + SSE pipeline."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from app.db.enums import AgentRunStatus, EventSeverity, WorkflowEventKind, WorkItemStatus
from app.db.models import AgentRun, WorkflowEvent, WorkItem
from app.db.session import session_scope
from app.runtime.processes import terminate_pid
from app.streaming.persist import persist_stream_event
from app.streaming.projector import project_chunk
from app.streaming.pubsub import StreamPubSub
from app.workflow.checkpointer import workflow_checkpointer
from app.workflow.graph import build_workflow_graph


async def _ensure_thread_id(work_item_id: int) -> str:
    async with session_scope() as session:
        item = await session.get(WorkItem, work_item_id)
        if item is None:
            raise RuntimeError(f"Work item {work_item_id} not found")
        if not item.workflow_thread_id:
            item.workflow_thread_id = f"work-item-{work_item_id}-{uuid.uuid4().hex}"
        return item.workflow_thread_id


def _config(thread_id: str) -> dict[str, Any]:
    return {"configurable": {"thread_id": thread_id}, "recursion_limit": 80}


class WorkflowRunner:
    """High-level driver: ``start`` for fresh runs, ``resume`` for replies."""

    def __init__(self, pubsub: StreamPubSub) -> None:
        self.pubsub = pubsub

    async def start(self, work_item_id: int) -> None:
        thread_id = await _ensure_thread_id(work_item_id)
        await self._drive(work_item_id, thread_id, {"work_item_id": work_item_id})

    async def resume(self, work_item_id: int, resume_value: Any) -> None:
        thread_id = await _ensure_thread_id(work_item_id)
        from langgraph.types import Command

        await self._drive(work_item_id, thread_id, Command(resume=resume_value))

    async def _drive(self, work_item_id: int, thread_id: str, graph_input: Any) -> None:
        try:
            async with workflow_checkpointer() as checkpointer:
                graph = build_workflow_graph(checkpointer)
                async for chunk in graph.astream(
                    graph_input,
                    _config(thread_id),
                    stream_mode=["updates", "custom"],
                ):
                    event = project_chunk(chunk)
                    if event is None:
                        continue
                    event_id = await persist_stream_event(work_item_id, event)
                    await self.pubsub.publish(work_item_id, event, event_id=event_id)
        except Exception as exc:
            await _mark_workflow_failed(work_item_id, exc)
            return


async def _mark_workflow_failed(work_item_id: int, exc: Exception) -> None:
    message = f"Workflow failed: {exc}"
    async with session_scope() as session:
        item = await session.get(WorkItem, work_item_id)
        if item is not None and item.status != WorkItemStatus.DONE:
            item.status = WorkItemStatus.BLOCKED
            item.current_agent_status = "Blocked · workflow failed"
            item.latest_event_summary = message
        active_runs = (
            await session.scalars(
                select(AgentRun).where(
                    AgentRun.work_item_id == work_item_id,
                    AgentRun.status.in_([AgentRunStatus.QUEUED, AgentRunStatus.RUNNING]),
                )
            )
        ).all()
        for run in active_runs:
            if run.process_pid is not None:
                terminate_pid(run.process_pid)
            run.status = AgentRunStatus.FAILED
            run.error_text = message[:1600]
            run.completed_at = datetime.now(timezone.utc)
        session.add(
            WorkflowEvent(
                work_item_id=work_item_id,
                kind=WorkflowEventKind.TASK,
                severity=EventSeverity.ERROR,
                payload={
                    "kind": "task",
                    "node_id": "workflow",
                    "label": "Workflow",
                    "status": "error",
                    "detail": message,
                    "severity": "error",
                },
                summary=message,
            )
        )
