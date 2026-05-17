"""Endpoints that represent human actions must emit a TaskStreamEvent."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.db.enums import WorkflowEventKind
from app.db.models import WorkflowEvent
from app.db.session import session_scope

pytestmark = pytest.mark.asyncio


async def _seed_with_brief(client) -> int:
    r = await client.post(
        "/projects",
        json={"name": "P", "repo_path": "/tmp", "base_branch": "main"},
    )
    pid = r.json()["id"]
    r = await client.post(f"/projects/{pid}/work-items", json={"title": "T"})
    wi = r.json()["id"]
    await client.patch(f"/work-items/{wi}", json={"execution_brief": "do thing"})
    return wi


async def _events(wi: int):
    async with session_scope() as session:
        rows = (
            await session.scalars(
                select(WorkflowEvent)
                .where(WorkflowEvent.work_item_id == wi)
                .order_by(WorkflowEvent.id)
            )
        ).all()
        return [(row.kind, (row.payload or {}).get("node_id"), row.summary) for row in rows]


async def test_approve_brief_emits_task_event(client) -> None:
    wi = await _seed_with_brief(client)
    r = await client.post(f"/work-items/{wi}/approve-brief")
    assert r.status_code == 200
    events = await _events(wi)
    assert (WorkflowEventKind.TASK, "approve_brief", "Execution brief approved · ticket Ready") in events


async def test_move_emits_task_event(client) -> None:
    wi = await _seed_with_brief(client)
    await client.post(f"/work-items/{wi}/approve-brief")
    r = await client.post(f"/work-items/{wi}/move", json={"status": "backlog"})
    assert r.status_code == 200
    events = await _events(wi)
    assert any(node == "move" for _, node, _ in events)


async def test_validate_pending_input_type(client) -> None:
    """Calling answer-questions or grant-permissions on a non-blocked ticket fails cleanly."""
    wi = await _seed_with_brief(client)
    r = await client.post(f"/work-items/{wi}/answer-questions", json={"answer": "x"})
    assert r.status_code == 400
    r = await client.post(f"/work-items/{wi}/grant-permissions")
    assert r.status_code == 400
