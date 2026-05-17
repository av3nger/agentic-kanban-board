"""Persist :class:`WorkflowStreamEvent` instances as ``workflow_events`` rows.

Also refreshes ``WorkItem.current_agent_status`` and
``WorkItem.latest_event_summary`` so the board card and ticket hero stay in
sync with the live workflow.
"""

from __future__ import annotations

from app.db.enums import EventSeverity, WorkflowEventKind
from app.db.models import WorkflowEvent, WorkItem
from app.db.session import session_scope
from app.streaming.events import (
    ArtifactStreamEvent,
    DecisionStreamEvent,
    FindingStreamEvent,
    HumanInputStreamEvent,
    RunStatusStreamEvent,
    StateStreamEvent,
    TaskStreamEvent,
    TerminalStreamEvent,
    WorkflowStreamEvent,
)


def _summary_for(event: WorkflowStreamEvent) -> str | None:
    if isinstance(event, TaskStreamEvent):
        return event.detail or event.label
    if isinstance(event, ArtifactStreamEvent):
        return event.summary_text
    if isinstance(event, TerminalStreamEvent):
        return event.chunk[-200:].strip() or None
    if isinstance(event, HumanInputStreamEvent):
        if event.payload.type == "questions":
            return f"{len(event.payload.questions)} pending questions"
        return event.payload.message
    if isinstance(event, DecisionStreamEvent):
        return event.summary
    if isinstance(event, FindingStreamEvent):
        return event.title
    if isinstance(event, RunStatusStreamEvent):
        return f"{event.agent_type.value} run {event.status.value}"
    if isinstance(event, StateStreamEvent):
        return event.work_item.latest_event_summary
    return None


def _kind_for(event: WorkflowStreamEvent) -> WorkflowEventKind:
    return WorkflowEventKind(event.kind)


def _severity_for(event: WorkflowStreamEvent) -> EventSeverity:
    if isinstance(event, TaskStreamEvent):
        return event.severity
    if isinstance(event, FindingStreamEvent):
        if event.severity in {"critical", "high"} and event.blocking:
            return EventSeverity.ERROR
        return EventSeverity.WARNING
    if isinstance(event, RunStatusStreamEvent) and event.error:
        return EventSeverity.ERROR
    return EventSeverity.INFO


_TASK_STATUS_LABEL = {
    "pending": "queued",
    "running": "running",
    "completed": "done",
    "error": "error",
    "skipped": "skipped",
}


def _agent_status_for(event: WorkflowStreamEvent) -> str | None:
    """Short single-line text for ``WorkItem.current_agent_status``.

    Skips ``terminal`` / ``decision`` / ``finding`` / ``run_status`` so the
    board card doesn't flicker on every subprocess line or audit row.
    """
    if isinstance(event, TaskStreamEvent):
        return f"{event.label} · {_TASK_STATUS_LABEL[event.status]}"
    if isinstance(event, ArtifactStreamEvent):
        return f"{event.artifact_type.replace('_', ' ').title()} · ready"
    if isinstance(event, HumanInputStreamEvent):
        if event.payload.type == "questions":
            return "Waiting for your answer"
        return "Waiting for write permission"
    if isinstance(event, StateStreamEvent):
        return event.work_item.current_agent_status
    return None


async def persist_stream_event(work_item_id: int, event: WorkflowStreamEvent) -> int:
    payload = event.model_dump(mode="json")
    summary = _summary_for(event)
    status_text = _agent_status_for(event)
    row = WorkflowEvent(
        work_item_id=work_item_id,
        agent_run_id=getattr(event, "run_id", None),
        kind=_kind_for(event),
        severity=_severity_for(event),
        payload=payload,
        summary=summary,
    )
    async with session_scope() as session:
        session.add(row)
        if summary or status_text:
            item = await session.get(WorkItem, work_item_id)
            if item is not None:
                if summary:
                    item.latest_event_summary = summary
                if status_text:
                    item.current_agent_status = status_text
        await session.flush()
        return row.id
