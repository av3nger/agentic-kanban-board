from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    AgentDecision,
    AgentEvent,
    AgentRun,
    AgentRunStatus,
    CommentAuthorType,
    DecisionSource,
    DecisionType,
    EventSeverity,
    FileChange,
    FindingStatus,
    Project,
    ReviewFinding,
    TestRun,
    TicketComment,
    WorkItem,
    WorkItemStatus,
)
from app.schemas import ProjectSummary, WorkItemRead


def get_project_or_404(db: Session, project_id: int) -> Project:
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found")
    return project


def get_work_item_or_404(db: Session, work_item_id: int) -> WorkItem:
    work_item = db.get(WorkItem, work_item_id)
    if work_item is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Work item not found")
    return work_item


def get_agent_run_or_404(db: Session, agent_run_id: int) -> AgentRun:
    run = db.get(AgentRun, agent_run_id)
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Agent run not found")
    return run


def get_review_finding_or_404(db: Session, finding_id: int) -> ReviewFinding:
    finding = db.get(ReviewFinding, finding_id)
    if finding is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Review finding not found")
    return finding


def _count(db: Session, statement) -> int:
    return int(db.scalar(statement) or 0)


def project_to_summary(db: Session, project: Project) -> ProjectSummary:
    summary = ProjectSummary.model_validate(project)
    summary.repo_configured = bool(project.repo_path and project.base_branch)
    summary.active_ticket_count = _count(
        db,
        select(func.count(WorkItem.id)).where(
            WorkItem.project_id == project.id,
            WorkItem.status.notin_([WorkItemStatus.DONE]),
        ),
    )
    summary.human_review_count = _count(
        db,
        select(func.count(WorkItem.id)).where(
            WorkItem.project_id == project.id,
            WorkItem.status == WorkItemStatus.HUMAN_REVIEW,
        ),
    )
    summary.blocked_count = _count(
        db,
        select(func.count(WorkItem.id)).where(
            WorkItem.project_id == project.id,
            WorkItem.status == WorkItemStatus.BLOCKED,
        ),
    )
    return summary


def work_item_to_read(db: Session, work_item: WorkItem) -> WorkItemRead:
    read = WorkItemRead.model_validate(work_item)
    read.comment_count = _count(
        db, select(func.count(TicketComment.id)).where(TicketComment.work_item_id == work_item.id)
    )
    read.review_finding_count = _count(
        db,
        select(func.count(ReviewFinding.id)).where(
            ReviewFinding.work_item_id == work_item.id,
            ReviewFinding.status == FindingStatus.OPEN,
        ),
    )
    read.open_blocking_finding_count = _count(
        db,
        select(func.count(ReviewFinding.id)).where(
            ReviewFinding.work_item_id == work_item.id,
            ReviewFinding.status == FindingStatus.OPEN,
            ReviewFinding.blocking.is_(True),
        ),
    )
    read.blocking_decision_count = _count(
        db,
        select(func.count(AgentDecision.id)).where(
            AgentDecision.work_item_id == work_item.id,
            AgentDecision.blocking.is_(True),
        ),
    )
    return read


def validate_ready_for_implementation(work_item: WorkItem) -> None:
    missing: list[str] = []
    if not work_item.execution_brief or not work_item.execution_brief.strip():
        missing.append("execution brief")
    if work_item.brief_approved_at is None:
        missing.append("approved execution brief")
    if not work_item.project.repo_path:
        missing.append("project repo path")
    if not work_item.project.base_branch:
        missing.append("project base branch")
    if missing:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"Cannot start implementation; missing {', '.join(missing)}.",
        )


def get_effective_worktree_root(project: Project) -> Path:
    if project.worktree_root and project.worktree_root.strip():
        return Path(project.worktree_root).expanduser().resolve()
    return (Path.home() / ".agentic-project-board" / "worktrees" / f"project-{project.id}").resolve()


def create_event(
    db: Session,
    work_item_id: int,
    event_type: str,
    message: str,
    *,
    severity: EventSeverity = EventSeverity.INFO,
    agent_run_id: int | None = None,
    payload_json: dict[str, Any] | None = None,
    current_agent_status: str | None = None,
) -> AgentEvent:
    work_item = db.get(WorkItem, work_item_id)
    if work_item is None:
        raise ValueError(f"Work item {work_item_id} no longer exists")

    event = AgentEvent(
        work_item_id=work_item_id,
        agent_run_id=agent_run_id,
        event_type=event_type,
        severity=severity,
        message=message,
        payload_json=payload_json,
    )
    work_item.latest_event_summary = message
    if current_agent_status is not None:
        work_item.current_agent_status = current_agent_status
    db.add(event)
    db.commit()
    db.refresh(event)
    return event


GRAPH_NODE_EVENT_TYPES = {
    "running": "graph_node_started",
    "output": "graph_node_output",
    "success": "graph_node_completed",
    "error": "graph_node_failed",
    "skipped": "graph_node_skipped",
}


def create_graph_event(
    db: Session,
    work_item_id: int,
    node_id: str,
    node_label: str,
    status: str,
    message: str,
    *,
    severity: EventSeverity = EventSeverity.INFO,
    agent_run_id: int | None = None,
    payload_json: dict[str, Any] | None = None,
    current_agent_status: str | None = None,
) -> AgentEvent:
    payload = {
        "node_id": node_id,
        "node_label": node_label,
        "status": status,
        **(payload_json or {}),
    }
    return create_event(
        db,
        work_item_id,
        GRAPH_NODE_EVENT_TYPES.get(status, "graph_node_output"),
        message,
        severity=severity,
        agent_run_id=agent_run_id,
        payload_json=payload,
        current_agent_status=current_agent_status or f"{node_label} · {status}",
    )


def create_comment(
    db: Session,
    work_item_id: int,
    body: str,
    *,
    author_type: CommentAuthorType = CommentAuthorType.HUMAN,
) -> TicketComment:
    comment = TicketComment(work_item_id=work_item_id, author_type=author_type, body=body)
    db.add(comment)
    db.commit()
    db.refresh(comment)
    return comment


def create_decision(
    db: Session,
    work_item_id: int,
    summary: str,
    *,
    decision_type: DecisionType,
    source: DecisionSource,
    blocking: bool = False,
    rationale: str | None = None,
    agent_run_id: int | None = None,
) -> AgentDecision:
    decision = AgentDecision(
        work_item_id=work_item_id,
        agent_run_id=agent_run_id,
        decision_type=decision_type,
        summary=summary,
        rationale=rationale,
        source=source,
        blocking=blocking,
    )
    db.add(decision)
    db.commit()
    db.refresh(decision)
    return decision


def assert_no_active_agent_run(db: Session, work_item_id: int) -> None:
    active = db.scalar(
        select(func.count(AgentRun.id)).where(
            AgentRun.work_item_id == work_item_id,
            AgentRun.status.in_([AgentRunStatus.QUEUED, AgentRunStatus.RUNNING]),
        )
    )
    if active:
        raise HTTPException(status.HTTP_409_CONFLICT, "An agent run is already active for this ticket")


def reset_agentic_work(db: Session, work_item: WorkItem) -> WorkItem:
    assert_no_active_agent_run(db, work_item.id)

    db.query(AgentEvent).filter(AgentEvent.work_item_id == work_item.id).delete(synchronize_session=False)
    db.query(AgentDecision).filter(AgentDecision.work_item_id == work_item.id).delete(synchronize_session=False)
    db.query(ReviewFinding).filter(ReviewFinding.work_item_id == work_item.id).delete(synchronize_session=False)
    db.query(FileChange).filter(FileChange.work_item_id == work_item.id).delete(synchronize_session=False)
    db.query(TestRun).filter(TestRun.work_item_id == work_item.id).delete(synchronize_session=False)
    db.query(AgentRun).filter(AgentRun.work_item_id == work_item.id).delete(synchronize_session=False)
    db.query(TicketComment).filter(
        TicketComment.work_item_id == work_item.id,
        TicketComment.author_type.in_([CommentAuthorType.AGENT, CommentAuthorType.SYSTEM]),
    ).delete(synchronize_session=False)

    work_item.current_agent_status = None
    work_item.latest_event_summary = None
    work_item.review_round = 0
    work_item.branch_name = None
    work_item.worktree_path = None
    if work_item.brief_approved_at is not None:
        work_item.status = WorkItemStatus.READY
    elif work_item.execution_brief and work_item.execution_brief.strip():
        work_item.status = WorkItemStatus.PLANNING
    else:
        work_item.status = WorkItemStatus.BACKLOG
    db.commit()
    db.refresh(work_item)
    return work_item


def ensure_not_done_transition(target_status: WorkItemStatus) -> None:
    if target_status == WorkItemStatus.DONE:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Tickets can only enter Done through explicit human approval.",
        )
