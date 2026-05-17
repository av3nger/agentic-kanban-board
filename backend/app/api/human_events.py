"""Emit and persist :class:`TaskStreamEvent`s for human-driven actions.

These events make user actions (approve brief, move ticket, approve done,
reject) appear in the same trace timeline as workflow node activity.

The helper writes the ``WorkflowEvent`` row through the *caller's* session.
Opening a separate ``session_scope`` here would deadlock against the request
handler's row lock on the work item under Postgres — the pytest suite does
not catch this because SQLite + StaticPool serialises everything onto a
single connection.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.enums import EventSeverity, WorkflowEventKind
from app.db.models import WorkflowEvent
from app.streaming.events import TaskStatus, TaskStreamEvent
from app.streaming.pubsub import StreamPubSub


async def record_human_action(
    *,
    session: AsyncSession,
    work_item_id: int,
    node_id: str,
    label: str,
    status: TaskStatus,
    detail: str,
    pubsub: StreamPubSub,
    severity: EventSeverity = EventSeverity.INFO,
) -> None:
    """Persist a synthetic ``task`` event for a human action.

    The endpoint owns ``WorkItem.current_agent_status`` updates with cleaner
    copy than the workflow's auto-derived strings, so this helper does not
    touch the work item — it only writes the event row + publishes.
    """
    event = TaskStreamEvent(
        node_id=node_id,
        label=label,
        status=status,
        detail=detail,
        severity=severity,
    )
    row = WorkflowEvent(
        work_item_id=work_item_id,
        agent_run_id=None,
        kind=WorkflowEventKind.TASK,
        severity=severity,
        payload=event.model_dump(mode="json"),
        summary=detail,
    )
    session.add(row)
    await session.flush()
    await pubsub.publish(work_item_id, event, event_id=row.id)
