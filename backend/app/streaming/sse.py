"""SSE generator for workflow events.

Replays ``workflow_events`` rows on ``Last-Event-ID``, then attaches to the
live :class:`StreamPubSub` queue. The wire format is the legacy
``event: agent_event`` shape produced by :mod:`app.streaming.legacy` so the
existing frontend renders without changes.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

from sqlalchemy import select
from starlette.requests import Request

from app.db.models import WorkflowEvent
from app.db.session import session_scope
from app.streaming.events import WorkflowStreamEvent
from app.streaming.legacy import from_workflow_event_row, to_legacy_event
from app.streaming.pubsub import StreamPubSub


def _last_event_id(request: Request) -> int:
    raw = request.headers.get("last-event-id")
    if not raw:
        return 0
    try:
        return max(0, int(raw))
    except ValueError:
        return 0


def _format(event_id: int, event_dict: dict) -> str:
    return f"id: {event_id}\nevent: agent_event\ndata: {json.dumps(event_dict, default=str)}\n\n"


async def replay_for_work_item(work_item_id: int, after_id: int) -> AsyncIterator[tuple[int, dict]]:
    async with session_scope() as session:
        rows = (
            await session.scalars(
                select(WorkflowEvent)
                .where(
                    WorkflowEvent.work_item_id == work_item_id,
                    WorkflowEvent.id > after_id,
                )
                .order_by(WorkflowEvent.id)
            )
        ).all()
        for row in rows:
            yield row.id, from_workflow_event_row(row)


async def work_item_event_stream(
    request: Request,
    work_item_id: int,
    pubsub: StreamPubSub,
) -> AsyncIterator[str]:
    last_id = _last_event_id(request)

    async with pubsub.subscribe(work_item_id) as queue:
        async for event_id, payload in replay_for_work_item(work_item_id, last_id):
            yield _format(event_id, payload)
            last_id = max(last_id, event_id)

        while not await request.is_disconnected():
            try:
                event_id, event = await asyncio.wait_for(queue.get(), timeout=15.0)
            except TimeoutError:
                yield ": ping\n\n"
                continue
            payload = to_legacy_event(event, event_id=event_id, work_item_id=work_item_id)
            yield _format(event_id, payload)


async def project_event_stream(
    request: Request,
    project_id: int,
    pubsub: StreamPubSub,
) -> AsyncIterator[str]:
    """Project-level SSE: polls the workflow_events table for the project."""
    last_id = _last_event_id(request)
    while not await request.is_disconnected():
        async with session_scope() as session:
            from app.db.models import WorkItem

            rows = (
                await session.scalars(
                    select(WorkflowEvent)
                    .join(WorkItem, WorkflowEvent.work_item_id == WorkItem.id)
                    .where(WorkItem.project_id == project_id, WorkflowEvent.id > last_id)
                    .order_by(WorkflowEvent.id)
                )
            ).all()
        for row in rows:
            yield _format(row.id, from_workflow_event_row(row))
            last_id = row.id
        await asyncio.sleep(1.0)


__all__ = [
    "WorkflowStreamEvent",
    "project_event_stream",
    "replay_for_work_item",
    "work_item_event_stream",
]
