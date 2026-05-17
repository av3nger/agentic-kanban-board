"""FastAPI dependencies."""

from __future__ import annotations

from collections.abc import AsyncIterator

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AgentRun, Project, ReviewFinding, WorkItem
from app.db.session import async_session_factory


async def get_session() -> AsyncIterator[AsyncSession]:
    async with async_session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


def get_pubsub(request: Request):
    return request.app.state.pubsub


def get_runner(request: Request):
    return request.app.state.runner


async def get_project_or_404(
    project_id: int, session: AsyncSession = Depends(get_session)
) -> Project:
    project = await session.get(Project, project_id)
    if project is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found")
    return project


async def get_work_item_or_404(
    work_item_id: int, session: AsyncSession = Depends(get_session)
) -> WorkItem:
    item = await session.get(WorkItem, work_item_id)
    if item is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Work item not found")
    return item


async def get_agent_run_or_404(
    agent_run_id: int, session: AsyncSession = Depends(get_session)
) -> AgentRun:
    run = await session.get(AgentRun, agent_run_id)
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Agent run not found")
    return run


async def get_review_finding_or_404(
    finding_id: int, session: AsyncSession = Depends(get_session)
) -> ReviewFinding:
    finding = await session.get(ReviewFinding, finding_id)
    if finding is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Review finding not found")
    return finding
