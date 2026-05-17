"""Per-node helpers: DB queries, run lifecycle, custom-stream emission.

Nodes use these helpers so they can stay tiny. Anything that needs the DB or
emits a typed event lives here.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from langgraph.config import get_stream_writer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.enums import (
    AgentRunStatus,
    AgentType,
    DecisionSource,
    DecisionType,
    EventSeverity,
    FindingStatus,
    WorkItemStatus,
)
from app.db.models import AgentRun, ReviewFinding, TicketComment, WorkItem
from app.db.session import session_scope
from app.streaming.events import (
    DecisionStreamEvent,
    FindingStreamEvent,
    HumanInputStreamEvent,
    PermissionInterrupt,
    QuestionsInterrupt,
    RunStatusStreamEvent,
    TaskStatus,
    TaskStreamEvent,
)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def emit(event: object) -> None:
    """Emit a typed stream event via LangGraph's custom stream writer."""
    writer = get_stream_writer()
    writer({"_kind": "stream_event", "event": event.model_dump() if hasattr(event, "model_dump") else event})


def emit_task(
    *,
    node_id: str,
    label: str,
    status: TaskStatus,
    detail: str | None = None,
    severity: EventSeverity = EventSeverity.INFO,
    elapsed_ms: int | None = None,
    exit_code: int | None = None,
    route_note: str | None = None,
) -> None:
    emit(
        TaskStreamEvent(
            node_id=node_id,
            label=label,
            status=status,
            detail=detail,
            severity=severity,
            elapsed_ms=elapsed_ms,
            exit_code=exit_code,
            route_note=route_note,
        )
    )


async def load_work_item(session: AsyncSession, work_item_id: int) -> WorkItem:
    item = await session.get(WorkItem, work_item_id)
    if item is None:
        raise RuntimeError(f"Work item {work_item_id} not found")
    # Eagerly load project so prompt rendering works.
    await session.refresh(item, attribute_names=["project"])
    return item


async def comments_block(session: AsyncSession, work_item_id: int) -> str:
    rows = (
        await session.scalars(
            select(TicketComment)
            .where(TicketComment.work_item_id == work_item_id)
            .order_by(TicketComment.created_at)
        )
    ).all()
    if not rows:
        return "No ticket comments."
    return "\n".join(f"- {row.author_type.value}: {row.body}" for row in rows)


async def open_findings_block(session: AsyncSession, work_item_id: int) -> str:
    rows = (
        await session.scalars(
            select(ReviewFinding)
            .where(
                ReviewFinding.work_item_id == work_item_id,
                ReviewFinding.status == FindingStatus.OPEN,
            )
            .order_by(ReviewFinding.created_at)
        )
    ).all()
    if not rows:
        return "No prior open Codex findings."
    return "\n".join(
        f"- [{row.severity.value}] {'BLOCKING' if row.blocking else 'advisory'} "
        f"{row.title}: {row.description}"
        for row in rows
    )


async def create_run(work_item_id: int, agent_type: AgentType, input_json: dict[str, Any]) -> int:
    """Create an AgentRun row and emit a ``run_status`` event. Returns the run id."""
    async with session_scope() as session:
        run = AgentRun(
            work_item_id=work_item_id,
            agent_type=agent_type,
            status=AgentRunStatus.RUNNING,
            input_json=input_json,
            started_at=utcnow(),
        )
        session.add(run)
        await session.flush()
        run_id = run.id
    emit(
        RunStatusStreamEvent(
            run_id=run_id, agent_type=agent_type, status=AgentRunStatus.RUNNING
        )
    )
    return run_id


async def complete_run(run_id: int, output_json: dict[str, Any] | None = None) -> None:
    async with session_scope() as session:
        run = await session.get(AgentRun, run_id)
        if run is None:
            return
        run.status = AgentRunStatus.COMPLETED
        run.output_json = output_json
        run.completed_at = utcnow()
        agent_type = run.agent_type
    emit(RunStatusStreamEvent(run_id=run_id, agent_type=agent_type, status=AgentRunStatus.COMPLETED))


async def fail_run(run_id: int, error: str, output_json: dict[str, Any] | None = None) -> None:
    async with session_scope() as session:
        run = await session.get(AgentRun, run_id)
        if run is None:
            return
        run.status = AgentRunStatus.FAILED
        run.error_text = error[:1600]
        run.output_json = output_json
        run.completed_at = utcnow()
        agent_type = run.agent_type
    emit(
        RunStatusStreamEvent(
            run_id=run_id, agent_type=agent_type, status=AgentRunStatus.FAILED, error=error[:1600]
        )
    )


async def record_decision(
    *,
    work_item_id: int,
    run_id: int | None,
    summary: str,
    decision_type: DecisionType,
    source: DecisionSource,
    blocking: bool = False,
    rationale: str | None = None,
) -> None:
    """Persist a decision and emit a ``decision`` event."""
    from app.db.models import AgentDecision

    async with session_scope() as session:
        decision = AgentDecision(
            work_item_id=work_item_id,
            agent_run_id=run_id,
            decision_type=decision_type,
            summary=summary,
            rationale=rationale,
            source=source,
            blocking=blocking,
        )
        session.add(decision)
        await session.flush()
        decision_id = decision.id
    emit(
        DecisionStreamEvent(
            decision_id=decision_id,
            decision_type=decision_type,
            summary=summary,
            rationale=rationale,
            source=source,
            blocking=blocking,
        )
    )


async def record_finding(
    *,
    work_item_id: int,
    run_id: int | None,
    title: str,
    description: str,
    severity: str,
    blocking: bool,
    file_path: str | None,
    line_number: int | None,
    suggested_fix: str | None,
) -> None:
    from app.db.enums import FindingSeverity, FindingStatus
    from app.db.models import ReviewFinding

    async with session_scope() as session:
        finding = ReviewFinding(
            work_item_id=work_item_id,
            agent_run_id=run_id,
            title=title,
            description=description,
            severity=FindingSeverity(severity),
            blocking=blocking,
            status=FindingStatus.OPEN,
            file_path=file_path,
            line_number=line_number,
            suggested_fix=suggested_fix,
        )
        session.add(finding)
        await session.flush()
        finding_id = finding.id
    emit(
        FindingStreamEvent(
            finding_id=finding_id,
            title=title,
            description=description,
            severity=FindingSeverity(severity),
            blocking=blocking,
            status=FindingStatus.OPEN,
            file_path=file_path,
            line_number=line_number,
            suggested_fix=suggested_fix,
        )
    )


async def supersede_open_findings(work_item_id: int) -> None:
    """Resolve prior open findings before recording a fresh Codex review."""
    async with session_scope() as session:
        rows = (
            await session.scalars(
                select(ReviewFinding).where(
                    ReviewFinding.work_item_id == work_item_id,
                    ReviewFinding.status == FindingStatus.OPEN,
                )
            )
        ).all()
        for finding in rows:
            finding.status = FindingStatus.RESOLVED


def emit_human_input(
    *,
    interrupt_id: str,
    payload: QuestionsInterrupt | PermissionInterrupt,
) -> None:
    emit(HumanInputStreamEvent(interrupt_id=interrupt_id, payload=payload))


async def set_work_item_status(
    work_item_id: int,
    status: WorkItemStatus,
    *,
    current_agent_status: str | None = None,
    latest_event_summary: str | None = None,
) -> None:
    """Atomically transition a work item's lifecycle status."""
    async with session_scope() as session:
        item = await session.get(WorkItem, work_item_id)
        if item is None:
            return
        item.status = status
        if current_agent_status is not None:
            item.current_agent_status = current_agent_status
        if latest_event_summary is not None:
            item.latest_event_summary = latest_event_summary
