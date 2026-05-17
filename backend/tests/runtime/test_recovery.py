"""Boot-time recovery cancels zombie runs and surfaces work items as resumable."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.db.enums import AgentRunStatus, AgentType, WorkItemStatus
from app.db.models import AgentRun, WorkItem
from app.db.session import session_scope
from app.runtime.processes import recover_interrupted_workflows

pytestmark = pytest.mark.asyncio


async def test_recovery_cancels_zombie_runs_and_blocks_work_item(client) -> None:
    # Use the running app to seed the schema, then poke directly at the DB.
    r = await client.post(
        "/projects", json={"name": "P", "repo_path": "/tmp", "base_branch": "main"}
    )
    pid = r.json()["id"]
    r = await client.post(f"/projects/{pid}/work-items", json={"title": "T"})
    wi = r.json()["id"]

    # Pretend a previous server died mid-run.
    async with session_scope() as session:
        item = await session.get(WorkItem, wi)
        item.status = WorkItemStatus.IN_DEVELOPMENT
        item.workflow_thread_id = "wt-old"
        run = AgentRun(
            work_item_id=wi,
            agent_type=AgentType.CLAUDE,
            status=AgentRunStatus.RUNNING,
        )
        session.add(run)

    await recover_interrupted_workflows()

    async with session_scope() as session:
        item = await session.get(WorkItem, wi)
        assert item.status == WorkItemStatus.BLOCKED
        assert item.current_agent_status == "Interrupted · resume available"
        runs = (
            await session.scalars(
                select(AgentRun).where(AgentRun.work_item_id == wi)
            )
        ).all()
        assert all(run.status == AgentRunStatus.CANCELLED for run in runs)
