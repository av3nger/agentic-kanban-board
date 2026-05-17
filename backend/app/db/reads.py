"""Read-side helpers: build the JSON shapes the frontend consumes."""

from __future__ import annotations

from typing import Any

from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.enums import (
    AgentRunStatus,
    AgentType,
    FindingStatus,
    WorkflowEventKind,
    WorkItemStatus,
)
from app.db.models import (
    AgentDecision,
    AgentRun,
    FileChange,
    Project,
    ReviewFinding,
    TicketComment,
    WorkflowEvent,
    WorkItem,
)


async def _count(session: AsyncSession, statement: Any) -> int:
    return int(await session.scalar(statement) or 0)


async def project_summary(session: AsyncSession, project: Project) -> dict[str, Any]:
    active = await _count(
        session,
        select(func.count(WorkItem.id)).where(
            WorkItem.project_id == project.id,
            WorkItem.status != WorkItemStatus.DONE,
        ),
    )
    review = await _count(
        session,
        select(func.count(WorkItem.id)).where(
            WorkItem.project_id == project.id,
            WorkItem.status == WorkItemStatus.HUMAN_REVIEW,
        ),
    )
    blocked = await _count(
        session,
        select(func.count(WorkItem.id)).where(
            WorkItem.project_id == project.id,
            WorkItem.status == WorkItemStatus.BLOCKED,
        ),
    )
    return {
        **_project_dict(project),
        "repo_configured": bool(project.repo_path and project.base_branch),
        "active_ticket_count": active,
        "human_review_count": review,
        "blocked_count": blocked,
    }


def _project_dict(project: Project) -> dict[str, Any]:
    return {
        "id": project.id,
        "name": project.name,
        "description": project.description,
        "repo_path": project.repo_path,
        "base_branch": project.base_branch,
        "agent_write_access_enabled": project.agent_write_access_enabled,
        "agent_write_access_approved_at": project.agent_write_access_approved_at,
        "created_at": project.created_at,
        "updated_at": project.updated_at,
    }


async def pending_human_input(
    session: AsyncSession, work_item: WorkItem
) -> dict[str, Any] | None:
    """Look up the latest unresolved ``human_input`` event for a blocked work item."""
    if work_item.status != WorkItemStatus.BLOCKED:
        return None
    row = await session.scalar(
        select(WorkflowEvent)
        .where(
            WorkflowEvent.work_item_id == work_item.id,
            WorkflowEvent.kind == WorkflowEventKind.HUMAN_INPUT,
        )
        .order_by(desc(WorkflowEvent.id))
        .limit(1)
    )
    if row is None:
        return None
    later_event_count = await _count(
        session,
        select(func.count(WorkflowEvent.id)).where(
            WorkflowEvent.work_item_id == work_item.id,
            WorkflowEvent.id > row.id,
        ),
    )
    if later_event_count:
        return None
    payload = row.payload or {}
    inner = payload.get("payload") or {}
    type_ = inner.get("type", "questions")
    questions = list(inner.get("questions") or [])
    return {
        "id": row.id,
        "type": type_,
        "questions": [str(q) for q in questions],
        "payload_json": inner,
        "created_at": row.created_at,
    }


async def can_resume_workflow(
    session: AsyncSession, work_item: WorkItem, has_pending: bool
) -> bool:
    if work_item.status == WorkItemStatus.DONE:
        return False
    if work_item.status not in {WorkItemStatus.BACKLOG, WorkItemStatus.BLOCKED}:
        return False
    if not work_item.workflow_thread_id:
        return False
    if has_pending:
        return False
    active = await _count(
        session,
        select(func.count(AgentRun.id)).where(
            AgentRun.work_item_id == work_item.id,
            AgentRun.status.in_([AgentRunStatus.QUEUED, AgentRunStatus.RUNNING]),
        ),
    )
    return active == 0


async def work_item_read(session: AsyncSession, work_item: WorkItem) -> dict[str, Any]:
    pending = await pending_human_input(session, work_item)
    can_resume = await can_resume_workflow(session, work_item, pending is not None)

    comment_count = await _count(
        session,
        select(func.count(TicketComment.id)).where(TicketComment.work_item_id == work_item.id),
    )
    open_findings = await _count(
        session,
        select(func.count(ReviewFinding.id)).where(
            ReviewFinding.work_item_id == work_item.id,
            ReviewFinding.status == FindingStatus.OPEN,
        ),
    )
    blocking_count = await _count(
        session,
        select(func.count(ReviewFinding.id)).where(
            ReviewFinding.work_item_id == work_item.id,
            ReviewFinding.status == FindingStatus.OPEN,
            ReviewFinding.blocking.is_(True),
        ),
    )
    blocking_decisions = await _count(
        session,
        select(func.count(AgentDecision.id)).where(
            AgentDecision.work_item_id == work_item.id,
            AgentDecision.blocking.is_(True),
        ),
    )
    blocking_findings = (
        await session.scalars(
            select(ReviewFinding)
            .where(
                ReviewFinding.work_item_id == work_item.id,
                ReviewFinding.status == FindingStatus.OPEN,
                ReviewFinding.blocking.is_(True),
            )
            .order_by(desc(ReviewFinding.created_at))
            .limit(3)
        )
    ).all()
    return {
        "id": work_item.id,
        "project_id": work_item.project_id,
        "title": work_item.title,
        "description": work_item.description,
        "status": work_item.status.value,
        "execution_brief": work_item.execution_brief,
        "brief_approved_at": work_item.brief_approved_at,
        "current_agent_status": work_item.current_agent_status,
        "latest_event_summary": work_item.latest_event_summary,
        "review_round": work_item.review_round,
        "max_review_rounds": work_item.max_review_rounds,
        "branch_name": work_item.branch_name,
        "worktree_path": work_item.worktree_path,
        "created_at": work_item.created_at,
        "updated_at": work_item.updated_at,
        "comment_count": comment_count,
        "review_finding_count": open_findings,
        "blocking_decision_count": blocking_decisions,
        "open_blocking_finding_count": blocking_count,
        "open_blocking_finding_preview": [
            {
                "id": f.id,
                "title": f.title,
                "severity": f.severity.value,
                "file_path": f.file_path,
                "suggested_fix": f.suggested_fix,
            }
            for f in blocking_findings
        ],
        "can_resume_workflow": can_resume,
        "pending_human_input": pending,
    }


async def workflow_metrics(session: AsyncSession, work_item_id: int) -> dict[str, Any]:
    runs = (
        await session.scalars(
            select(AgentRun).where(AgentRun.work_item_id == work_item_id)
        )
    ).all()
    runtime_by_type = {agent_type.value: 0.0 for agent_type in AgentType}
    total = 0.0
    for run in runs:
        if run.started_at is None or run.completed_at is None:
            continue
        seconds = max(0.0, round((run.completed_at - run.started_at).total_seconds(), 1))
        total += seconds
        runtime_by_type[run.agent_type.value] = round(
            runtime_by_type.get(run.agent_type.value, 0.0) + seconds, 1
        )
    event_count = await _count(
        session, select(func.count(WorkflowEvent.id)).where(WorkflowEvent.work_item_id == work_item_id)
    )
    raw_output = await _count(
        session,
        select(func.count(WorkflowEvent.id)).where(
            WorkflowEvent.work_item_id == work_item_id,
            WorkflowEvent.kind == WorkflowEventKind.TERMINAL,
        ),
    )
    return {
        "work_item_id": work_item_id,
        "agent_run_count": len(runs),
        "agent_runtime_seconds": round(total, 1),
        "agent_runtime_seconds_by_type": runtime_by_type,
        "event_count": event_count,
        "raw_output_event_count": raw_output,
    }


def file_change_dict(change: FileChange) -> dict[str, Any]:
    return {
        "id": change.id,
        "work_item_id": change.work_item_id,
        "agent_run_id": change.agent_run_id,
        "file_path": change.file_path,
        "change_type": change.change_type.value,
        "diff_summary": change.diff_summary,
        "created_at": change.created_at,
        "updated_at": change.updated_at,
    }


def review_finding_dict(finding: ReviewFinding) -> dict[str, Any]:
    return {
        "id": finding.id,
        "work_item_id": finding.work_item_id,
        "agent_run_id": finding.agent_run_id,
        "title": finding.title,
        "description": finding.description,
        "severity": finding.severity.value,
        "blocking": finding.blocking,
        "status": finding.status.value,
        "file_path": finding.file_path,
        "line_number": finding.line_number,
        "suggested_fix": finding.suggested_fix,
        "created_at": finding.created_at,
        "updated_at": finding.updated_at,
    }


def agent_run_dict(run: AgentRun) -> dict[str, Any]:
    return {
        "id": run.id,
        "work_item_id": run.work_item_id,
        "agent_type": run.agent_type.value,
        "status": run.status.value,
        "input_json": run.input_json,
        "output_json": run.output_json,
        "error_text": run.error_text,
        "process_pid": run.process_pid,
        "started_at": run.started_at,
        "completed_at": run.completed_at,
        "created_at": run.created_at,
        "updated_at": run.updated_at,
    }


def agent_decision_dict(decision: AgentDecision) -> dict[str, Any]:
    return {
        "id": decision.id,
        "work_item_id": decision.work_item_id,
        "agent_run_id": decision.agent_run_id,
        "decision_type": decision.decision_type.value,
        "summary": decision.summary,
        "rationale": decision.rationale,
        "source": decision.source.value,
        "blocking": decision.blocking,
        "created_at": decision.created_at,
        "updated_at": decision.updated_at,
    }


def comment_dict(comment: TicketComment) -> dict[str, Any]:
    return {
        "id": comment.id,
        "work_item_id": comment.work_item_id,
        "author_type": comment.author_type.value,
        "body": comment.body,
        "created_at": comment.created_at,
        "updated_at": comment.updated_at,
    }
