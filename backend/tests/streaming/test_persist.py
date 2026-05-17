"""Verify persist_stream_event also refreshes WorkItem fields."""

from __future__ import annotations

import pytest

from app.artifacts.models import PlanArtifact
from app.db.enums import (
    DecisionSource,
    DecisionType,
    FindingSeverity,
    FindingStatus,
)
from app.db.models import WorkItem
from app.db.session import session_scope
from app.streaming.events import (
    ArtifactStreamEvent,
    DecisionStreamEvent,
    FindingStreamEvent,
    HumanInputStreamEvent,
    PermissionInterrupt,
    QuestionsInterrupt,
    TaskStreamEvent,
    TerminalStreamEvent,
)
from app.streaming.persist import persist_stream_event

pytestmark = pytest.mark.asyncio


async def _seed_work_item(client) -> int:
    r = await client.post(
        "/projects",
        json={"name": "P", "repo_path": "/tmp", "base_branch": "main"},
    )
    pid = r.json()["id"]
    r = await client.post(f"/projects/{pid}/work-items", json={"title": "T"})
    return r.json()["id"]


async def test_task_event_updates_status_and_summary(client) -> None:
    wi = await _seed_work_item(client)
    await persist_stream_event(
        wi,
        TaskStreamEvent(node_id="claude_plan", label="Plan", status="running", detail="working"),
    )
    async with session_scope() as session:
        item = await session.get(WorkItem, wi)
        assert item.current_agent_status == "Plan · running"
        assert item.latest_event_summary == "working"


async def test_artifact_event_updates_summary(client) -> None:
    wi = await _seed_work_item(client)
    await persist_stream_event(
        wi,
        ArtifactStreamEvent(
            node_id="claude_plan",
            artifact_type="plan",
            plan=PlanArtifact(summary="ready", steps=["a"]),
            summary_text="Plan ready: ready",
        ),
    )
    async with session_scope() as session:
        item = await session.get(WorkItem, wi)
        assert item.current_agent_status == "Plan · ready"
        assert item.latest_event_summary == "Plan ready: ready"


async def test_human_input_event_updates_status(client) -> None:
    wi = await _seed_work_item(client)
    await persist_stream_event(
        wi,
        HumanInputStreamEvent(
            interrupt_id="x",
            payload=QuestionsInterrupt(questions=["q?"]),
        ),
    )
    async with session_scope() as session:
        item = await session.get(WorkItem, wi)
        assert item.current_agent_status == "Waiting for your answer"


async def test_permission_human_input_updates_status(client) -> None:
    wi = await _seed_work_item(client)
    await persist_stream_event(
        wi,
        HumanInputStreamEvent(
            interrupt_id="y",
            payload=PermissionInterrupt(message="grant", worktree_path="/tmp/w"),
        ),
    )
    async with session_scope() as session:
        item = await session.get(WorkItem, wi)
        assert item.current_agent_status == "Waiting for write permission"


async def test_terminal_event_does_not_overwrite_status(client) -> None:
    """Terminal chunks update summary only; status would flicker if updated per line."""
    wi = await _seed_work_item(client)
    async with session_scope() as session:
        item = await session.get(WorkItem, wi)
        item.current_agent_status = "Plan · running"
    await persist_stream_event(
        wi, TerminalStreamEvent(node_id="claude_plan", chunk="hello\n", stream="stdout")
    )
    async with session_scope() as session:
        item = await session.get(WorkItem, wi)
        assert item.current_agent_status == "Plan · running"


async def test_decision_and_finding_events_do_not_change_status(client) -> None:
    wi = await _seed_work_item(client)
    async with session_scope() as session:
        item = await session.get(WorkItem, wi)
        item.current_agent_status = "Plan · running"
    await persist_stream_event(
        wi,
        DecisionStreamEvent(
            decision_type=DecisionType.ASSUMPTION,
            summary="x",
            source=DecisionSource.CLAUDE,
        ),
    )
    await persist_stream_event(
        wi,
        FindingStreamEvent(
            finding_id=1,
            title="bug",
            severity=FindingSeverity.HIGH,
            blocking=True,
            status=FindingStatus.OPEN,
        ),
    )
    async with session_scope() as session:
        item = await session.get(WorkItem, wi)
        assert item.current_agent_status == "Plan · running"
