"""All HTTP and SSE routes for the kanban backend.

Endpoints mirror the frontend ``api.ts`` contract exactly. All routes are
async; long-running workflow execution kicks off ``WorkflowRunner`` tasks via
``asyncio.create_task`` rather than FastAPI ``BackgroundTasks``.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    get_agent_run_or_404,
    get_project_or_404,
    get_pubsub,
    get_review_finding_or_404,
    get_runner,
    get_session,
    get_work_item_or_404,
)
from app.api.human_events import record_human_action
from app.api.schemas import (
    AnswerQuestionsRequest,
    ApprovalRequest,
    CommentCreate,
    ProjectCreate,
    ProjectUpdate,
    RejectRequest,
    WorkItemCreate,
    WorkItemMove,
    WorkItemUpdate,
)
from app.db.enums import (
    AgentRunStatus,
    CommentAuthorType,
    DecisionSource,
    DecisionType,
    EventSeverity,
    FindingStatus,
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
from app.db.reads import (
    agent_decision_dict,
    agent_run_dict,
    comment_dict,
    file_change_dict,
    pending_human_input,
    project_summary,
    review_finding_dict,
    work_item_read,
    workflow_metrics,
)
from app.streaming.sse import project_event_stream, work_item_event_stream


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_not_done(target: WorkItemStatus | None) -> None:
    if target == WorkItemStatus.DONE:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Tickets can only enter Done through explicit human approval.",
        )


def _validate_ready_for_implementation(work_item: WorkItem, project: Project) -> None:
    missing = []
    if not work_item.execution_brief or not work_item.execution_brief.strip():
        missing.append("execution brief")
    if work_item.brief_approved_at is None:
        missing.append("approved execution brief")
    if not project.repo_path:
        missing.append("project repo path")
    if not project.base_branch:
        missing.append("project base branch")
    if missing:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"Cannot start implementation; missing {', '.join(missing)}.",
        )


async def _assert_no_active_run(session: AsyncSession, work_item_id: int) -> None:
    count = await session.scalar(
        select(func.count(AgentRun.id)).where(
            AgentRun.work_item_id == work_item_id,
            AgentRun.status.in_([AgentRunStatus.QUEUED, AgentRunStatus.RUNNING]),
        )
    )
    if (count or 0) > 0:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "An agent run is already active for this ticket"
        )


router = APIRouter()


# ---------------------------------------------------------------------------
# Health & filesystem
# ---------------------------------------------------------------------------


@router.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/filesystem/directories")
async def list_directories(path: str | None = None) -> dict[str, Any]:
    home = Path.home().resolve()
    target = Path(path).expanduser() if path and path.strip() else Path.home()
    try:
        resolved = target.resolve()
    except OSError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    if not resolved.is_relative_to(home):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Directory must be inside your home folder")
    relative_parts = resolved.relative_to(home).parts
    if any(part.startswith(".") for part in relative_parts):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Hidden directories are not browsable")
    if not resolved.exists() or not resolved.is_dir():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Directory does not exist: {resolved}")

    directories: list[dict[str, str]] = []
    for child in sorted(resolved.iterdir(), key=lambda item: item.name.casefold()):
        if child.name.startswith("."):
            continue
        try:
            child_path = child.resolve()
        except OSError:
            continue
        if not child_path.is_relative_to(home) or not child.is_dir():
            continue
        directories.append({"name": child.name, "path": str(child_path)})

    parent = resolved.parent if resolved != home and resolved.parent.is_relative_to(home) else None
    return {
        "path": str(resolved),
        "parent_path": str(parent) if parent else None,
        "directories": directories,
    }


# ---------------------------------------------------------------------------
# Projects
# ---------------------------------------------------------------------------


@router.get("/projects")
async def list_projects(session: AsyncSession = Depends(get_session)) -> list[dict[str, Any]]:
    rows = (
        await session.scalars(select(Project).order_by(Project.created_at.desc()))
    ).all()
    return [await project_summary(session, project) for project in rows]


@router.post("/projects", status_code=status.HTTP_201_CREATED)
async def create_project(
    payload: ProjectCreate, session: AsyncSession = Depends(get_session)
) -> dict[str, Any]:
    project = Project(**payload.model_dump())
    if project.agent_write_access_enabled:
        project.agent_write_access_approved_at = _utcnow()
    session.add(project)
    await session.flush()
    await session.refresh(project)
    return await project_summary(session, project)


@router.get("/projects/{project_id}")
async def get_project(project: Project = Depends(get_project_or_404)) -> dict[str, Any]:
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


@router.patch("/projects/{project_id}")
async def update_project(
    payload: ProjectUpdate,
    project: Project = Depends(get_project_or_404),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    data = payload.model_dump(exclude_unset=True)
    repo_changed = "repo_path" in data and data["repo_path"] != project.repo_path
    if repo_changed and "agent_write_access_enabled" not in data:
        project.agent_write_access_enabled = False
        project.agent_write_access_approved_at = None
    if "agent_write_access_enabled" in data:
        if data["agent_write_access_enabled"]:
            project.agent_write_access_approved_at = _utcnow()
        else:
            project.agent_write_access_approved_at = None
    for key, value in data.items():
        setattr(project, key, value)
    await session.flush()
    return await project_summary(session, project)


@router.get("/projects/{project_id}/branches")
async def list_project_branches(
    project: Project = Depends(get_project_or_404),
) -> dict[str, Any]:
    if not project.repo_path:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Configure a repo path before selecting a branch")
    repo = Path(project.repo_path).expanduser().resolve()
    if not repo.exists():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Repo path does not exist: {repo}")
    proc = await asyncio.create_subprocess_exec(
        "git", "for-each-ref", "--format=%(refname:short)", "refs/heads", "refs/remotes",
        cwd=str(repo),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate()
    if proc.returncode != 0:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            (stderr.decode("utf-8", errors="replace") or "Failed to list branches").strip(),
        )
    branches = sorted(
        {
            line.strip()
            for line in stdout.decode("utf-8", errors="replace").splitlines()
            if line.strip() and line.strip() != "HEAD" and not line.strip().endswith("/HEAD")
        },
        key=str.casefold,
    )
    return {"branches": branches}


# ---------------------------------------------------------------------------
# Work items
# ---------------------------------------------------------------------------


@router.get("/projects/{project_id}/work-items")
async def list_work_items(
    project: Project = Depends(get_project_or_404),
    session: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    rows = (
        await session.scalars(
            select(WorkItem)
            .where(WorkItem.project_id == project.id)
            .order_by(WorkItem.status, WorkItem.created_at)
        )
    ).all()
    return [await work_item_read(session, item) for item in rows]


@router.post("/projects/{project_id}/work-items", status_code=status.HTTP_201_CREATED)
async def create_work_item(
    payload: WorkItemCreate,
    project: Project = Depends(get_project_or_404),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    _ensure_not_done(payload.status)
    item = WorkItem(project_id=project.id, **payload.model_dump())
    session.add(item)
    await session.flush()
    await session.refresh(item)
    return await work_item_read(session, item)


@router.get("/work-items/{work_item_id}")
async def get_work_item_endpoint(
    item: WorkItem = Depends(get_work_item_or_404),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await work_item_read(session, item)


@router.patch("/work-items/{work_item_id}")
async def update_work_item(
    payload: WorkItemUpdate,
    item: WorkItem = Depends(get_work_item_or_404),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    data = payload.model_dump(exclude_unset=True)
    target = data.get("status")
    if target is not None:
        _ensure_not_done(target)
    if "execution_brief" in data and data["execution_brief"] != item.execution_brief:
        item.brief_approved_at = None
        if item.status == WorkItemStatus.READY:
            item.status = WorkItemStatus.PLANNING
    for key, value in data.items():
        setattr(item, key, value)
    await session.flush()
    return await work_item_read(session, item)


@router.post("/work-items/{work_item_id}/move")
async def move_work_item(
    payload: WorkItemMove,
    item: WorkItem = Depends(get_work_item_or_404),
    session: AsyncSession = Depends(get_session),
    pubsub=Depends(get_pubsub),
) -> dict[str, Any]:
    from app.runtime.processes import cancel_active_runs_for_work_item

    _ensure_not_done(payload.status)
    project = await session.get(Project, item.project_id)
    if payload.status == WorkItemStatus.READY and item.brief_approved_at is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "Approve the execution brief before moving to Ready"
        )
    if payload.status == WorkItemStatus.IN_DEVELOPMENT:
        _validate_ready_for_implementation(item, project)
    if payload.status == WorkItemStatus.BACKLOG:
        # Pause: kill any running subprocess and cancel queued/running runs.
        await cancel_active_runs_for_work_item(session, item.id, reason="Paused by moving to Backlog")
        item.current_agent_status = (
            "Paused · resume available" if item.workflow_thread_id else None
        )
    item.status = payload.status
    await session.flush()
    detail = f"Moved to {payload.status.value.replace('_', ' ').title()}"
    await record_human_action(
        session=session,
        work_item_id=item.id,
        node_id="move",
        label="Move",
        status="completed",
        detail=detail,
        pubsub=pubsub,
    )
    return await work_item_read(session, item)


@router.post("/work-items/{work_item_id}/approve-brief")
async def approve_brief(
    item: WorkItem = Depends(get_work_item_or_404),
    session: AsyncSession = Depends(get_session),
    pubsub=Depends(get_pubsub),
) -> dict[str, Any]:
    if not item.execution_brief or not item.execution_brief.strip():
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "Execution brief is required before approval"
        )
    item.brief_approved_at = _utcnow()
    item.status = WorkItemStatus.READY
    await session.flush()
    await record_human_action(
        session=session,
        work_item_id=item.id,
        node_id="approve_brief",
        label="Brief",
        status="completed",
        detail="Execution brief approved · ticket Ready",
        pubsub=pubsub,
    )
    return await work_item_read(session, item)


@router.post("/work-items/{work_item_id}/start-implementation")
async def start_implementation(
    item: WorkItem = Depends(get_work_item_or_404),
    session: AsyncSession = Depends(get_session),
    runner=Depends(get_runner),
    pubsub=Depends(get_pubsub),
) -> dict[str, Any]:
    project = await session.get(Project, item.project_id)
    _validate_ready_for_implementation(item, project)
    await _assert_no_active_run(session, item.id)
    item.status = WorkItemStatus.IN_DEVELOPMENT
    item.current_agent_status = "Implementation queued"
    item.workflow_thread_id = None
    await session.flush()
    await record_human_action(
        session=session,
        work_item_id=item.id,
        node_id="start_implementation",
        label="Implementation",
        status="running",
        detail="Implementation queued",
        pubsub=pubsub,
    )
    asyncio.create_task(runner.start(item.id))
    return {"work_item": await work_item_read(session, item), "message": "Implementation queued"}


@router.post("/work-items/{work_item_id}/resume-workflow")
async def resume_workflow_endpoint(
    item: WorkItem = Depends(get_work_item_or_404),
    session: AsyncSession = Depends(get_session),
    runner=Depends(get_runner),
    pubsub=Depends(get_pubsub),
) -> dict[str, Any]:
    if not item.workflow_thread_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "No workflow checkpoint exists for this ticket")
    await _assert_no_active_run(session, item.id)
    item.status = WorkItemStatus.IN_DEVELOPMENT
    item.current_agent_status = "Workflow resume queued"
    await session.flush()
    await record_human_action(
        session=session,
        work_item_id=item.id,
        node_id="resume_workflow",
        label="Resume",
        status="running",
        detail="Workflow resume queued",
        pubsub=pubsub,
    )
    asyncio.create_task(runner.resume(item.id, None))
    return {"work_item": await work_item_read(session, item), "message": "Workflow resume queued"}


@router.post("/work-items/{work_item_id}/answer-questions")
async def answer_questions(
    payload: AnswerQuestionsRequest,
    item: WorkItem = Depends(get_work_item_or_404),
    session: AsyncSession = Depends(get_session),
    runner=Depends(get_runner),
    pubsub=Depends(get_pubsub),
) -> dict[str, Any]:
    pending = await pending_human_input(session, item)
    if pending is None or pending.get("type") != "questions":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "No pending questions for this ticket")
    await _assert_no_active_run(session, item.id)
    session.add(
        TicketComment(
            work_item_id=item.id, author_type=CommentAuthorType.HUMAN, body=payload.answer
        )
    )
    item.status = WorkItemStatus.IN_DEVELOPMENT
    item.current_agent_status = "Answer received · resuming workflow"
    await session.flush()
    await record_human_action(
        session=session,
        work_item_id=item.id,
        node_id="ask_user",
        label="Questions",
        status="completed",
        detail="Answer received · resuming workflow",
        pubsub=pubsub,
    )
    asyncio.create_task(runner.resume(item.id, {"answer": payload.answer}))
    return await work_item_read(session, item)


@router.post("/work-items/{work_item_id}/grant-permissions")
async def grant_permissions(
    item: WorkItem = Depends(get_work_item_or_404),
    session: AsyncSession = Depends(get_session),
    runner=Depends(get_runner),
    pubsub=Depends(get_pubsub),
) -> dict[str, Any]:
    pending = await pending_human_input(session, item)
    if pending is None or pending.get("type") != "permission_request":
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "No pending permission request for this ticket"
        )
    await _assert_no_active_run(session, item.id)
    project = await session.get(Project, item.project_id)
    project.agent_write_access_enabled = True
    project.agent_write_access_approved_at = _utcnow()
    item.status = WorkItemStatus.IN_DEVELOPMENT
    item.current_agent_status = "Permission granted · resuming workflow"
    await session.flush()
    await record_human_action(
        session=session,
        work_item_id=item.id,
        node_id="claude_development",
        label="Develop",
        status="running",
        detail="Permission granted · resuming workflow",
        pubsub=pubsub,
    )
    asyncio.create_task(runner.resume(item.id, {"granted": True}))
    return await work_item_read(session, item)


@router.post("/work-items/{work_item_id}/approve-done")
async def approve_done(
    payload: ApprovalRequest,
    item: WorkItem = Depends(get_work_item_or_404),
    session: AsyncSession = Depends(get_session),
    pubsub=Depends(get_pubsub),
) -> dict[str, Any]:
    if item.status != WorkItemStatus.HUMAN_REVIEW:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "Only Human Review tickets can be approved Done"
        )
    body = payload.comment or "Approved as Done."
    author = CommentAuthorType.HUMAN if payload.comment else CommentAuthorType.SYSTEM
    session.add(TicketComment(work_item_id=item.id, author_type=author, body=body))
    item.status = WorkItemStatus.DONE
    item.current_agent_status = "Done · human approved"
    await session.flush()
    await record_human_action(
        session=session,
        work_item_id=item.id,
        node_id="human_review",
        label="Human Review",
        status="completed",
        detail="Human approved ticket as Done",
        severity=EventSeverity.SUCCESS,
        pubsub=pubsub,
    )
    return await work_item_read(session, item)


@router.post("/work-items/{work_item_id}/reject")
async def reject_work_item(
    payload: RejectRequest,
    item: WorkItem = Depends(get_work_item_or_404),
    session: AsyncSession = Depends(get_session),
    runner=Depends(get_runner),
    pubsub=Depends(get_pubsub),
) -> dict[str, Any]:
    if item.status != WorkItemStatus.HUMAN_REVIEW:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Only Human Review tickets can be rejected")
    await _assert_no_active_run(session, item.id)
    session.add(
        TicketComment(
            work_item_id=item.id, author_type=CommentAuthorType.HUMAN, body=payload.comment
        )
    )
    session.add(
        AgentDecision(
            work_item_id=item.id,
            decision_type=DecisionType.HUMAN_OVERRIDE,
            summary="Human rejected the result and requested revision.",
            rationale=payload.comment,
            source=DecisionSource.HUMAN,
            blocking=True,
        )
    )
    item.status = WorkItemStatus.IN_DEVELOPMENT
    item.current_agent_status = "Revision queued"
    item.workflow_thread_id = None  # restart fresh thread
    await session.flush()
    await record_human_action(
        session=session,
        work_item_id=item.id,
        node_id="human_review",
        label="Human Review",
        status="error",
        detail="Human rejected ticket · revision queued",
        severity=EventSeverity.WARNING,
        pubsub=pubsub,
    )
    asyncio.create_task(runner.start(item.id))
    return await work_item_read(session, item)


@router.post("/work-items/{work_item_id}/reset-agentic-work")
async def reset_agentic_work(
    item: WorkItem = Depends(get_work_item_or_404),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    from app.worktree.manager import WorktreeError, remove_worktree_for_work_item

    await _assert_no_active_run(session, item.id)
    project = await session.get(Project, item.project_id)

    # Remove on-disk worktree + branch BEFORE wiping the DB columns.
    try:
        await remove_worktree_for_work_item(
            repo_path=project.repo_path,
            base_branch=project.base_branch,
            project_id=project.id,
            branch_name=item.branch_name,
            worktree_path=item.worktree_path,
            work_item_id=item.id,
            title=item.title,
        )
    except WorktreeError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc

    # Wipe all agentic data including comments.
    for cls in (
        WorkflowEvent,
        AgentDecision,
        ReviewFinding,
        FileChange,
        AgentRun,
        TicketComment,
    ):
        for row in await session.scalars(select(cls).where(cls.work_item_id == item.id)):
            await session.delete(row)
    item.current_agent_status = None
    item.latest_event_summary = None
    item.workflow_thread_id = None
    item.review_round = 0
    item.branch_name = None
    item.worktree_path = None
    if item.brief_approved_at is not None:
        item.status = WorkItemStatus.READY
    elif item.execution_brief and item.execution_brief.strip():
        item.status = WorkItemStatus.PLANNING
    else:
        item.status = WorkItemStatus.BACKLOG
    await session.flush()
    return await work_item_read(session, item)


# ---------------------------------------------------------------------------
# Resources
# ---------------------------------------------------------------------------


@router.get("/work-items/{work_item_id}/comments")
async def list_comments(
    item: WorkItem = Depends(get_work_item_or_404),
    session: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    rows = (
        await session.scalars(
            select(TicketComment)
            .where(TicketComment.work_item_id == item.id)
            .order_by(TicketComment.created_at)
        )
    ).all()
    return [comment_dict(row) for row in rows]


@router.post("/work-items/{work_item_id}/comments", status_code=status.HTTP_201_CREATED)
async def add_comment(
    payload: CommentCreate,
    item: WorkItem = Depends(get_work_item_or_404),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    comment = TicketComment(work_item_id=item.id, author_type=payload.author_type, body=payload.body)
    session.add(comment)
    await session.flush()
    await session.refresh(comment)
    return comment_dict(comment)


@router.get("/work-items/{work_item_id}/events")
async def list_events(
    item: WorkItem = Depends(get_work_item_or_404),
    session: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    from app.streaming.legacy import from_workflow_event_row

    rows = (
        await session.scalars(
            select(WorkflowEvent)
            .where(WorkflowEvent.work_item_id == item.id)
            .order_by(WorkflowEvent.id)
        )
    ).all()
    return [from_workflow_event_row(row) for row in rows]


@router.get("/work-items/{work_item_id}/review-findings")
async def list_review_findings(
    item: WorkItem = Depends(get_work_item_or_404),
    session: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    rows = (
        await session.scalars(
            select(ReviewFinding)
            .where(ReviewFinding.work_item_id == item.id)
            .order_by(desc(ReviewFinding.created_at))
        )
    ).all()
    return [review_finding_dict(row) for row in rows]


@router.post("/review-findings/{finding_id}/resolve")
async def resolve_finding(
    finding: ReviewFinding = Depends(get_review_finding_or_404),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    finding.status = FindingStatus.RESOLVED
    await session.flush()
    return review_finding_dict(finding)


@router.post("/review-findings/{finding_id}/dismiss")
async def dismiss_finding(
    finding: ReviewFinding = Depends(get_review_finding_or_404),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    finding.status = FindingStatus.DISMISSED
    await session.flush()
    return review_finding_dict(finding)


@router.get("/work-items/{work_item_id}/decisions")
async def list_decisions(
    item: WorkItem = Depends(get_work_item_or_404),
    session: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    rows = (
        await session.scalars(
            select(AgentDecision)
            .where(AgentDecision.work_item_id == item.id)
            .order_by(desc(AgentDecision.blocking), desc(AgentDecision.created_at))
        )
    ).all()
    return [agent_decision_dict(row) for row in rows]


@router.get("/work-items/{work_item_id}/agent-runs")
async def list_agent_runs(
    item: WorkItem = Depends(get_work_item_or_404),
    session: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    rows = (
        await session.scalars(
            select(AgentRun)
            .where(AgentRun.work_item_id == item.id)
            .order_by(desc(AgentRun.created_at))
        )
    ).all()
    return [agent_run_dict(row) for row in rows]


@router.get("/work-items/{work_item_id}/file-changes")
async def list_file_changes(
    item: WorkItem = Depends(get_work_item_or_404),
    session: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    rows = (
        await session.scalars(
            select(FileChange)
            .where(FileChange.work_item_id == item.id)
            .order_by(FileChange.file_path)
        )
    ).all()
    return [file_change_dict(row) for row in rows]


@router.get("/work-items/{work_item_id}/workflow-metrics")
async def workflow_metrics_endpoint(
    item: WorkItem = Depends(get_work_item_or_404),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await workflow_metrics(session, item.id)


@router.post("/agent-runs/{agent_run_id}/cancel")
async def cancel_agent_run_endpoint(
    run: AgentRun = Depends(get_agent_run_or_404),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    from app.runtime.processes import cancel_agent_run as _cancel_agent_run

    cancelled = await _cancel_agent_run(session, run, "Cancelled by operator")
    # Re-surface as resumable if possible.
    item = await session.get(WorkItem, cancelled.work_item_id)
    if item is not None and item.status == WorkItemStatus.IN_DEVELOPMENT:
        item.status = WorkItemStatus.BLOCKED
        item.current_agent_status = (
            "Cancelled · resume available" if item.workflow_thread_id
            else "Cancelled · start required"
        )
    await session.flush()
    return agent_run_dict(cancelled)


# ---------------------------------------------------------------------------
# SSE
# ---------------------------------------------------------------------------


@router.get("/work-items/{work_item_id}/events/stream")
async def stream_work_item_events(
    work_item_id: int, request: Request, pubsub=Depends(get_pubsub)
) -> StreamingResponse:
    return StreamingResponse(
        work_item_event_stream(request, work_item_id, pubsub),
        media_type="text/event-stream",
    )


@router.get("/projects/{project_id}/events/stream")
async def stream_project_events(
    project_id: int, request: Request, pubsub=Depends(get_pubsub)
) -> StreamingResponse:
    return StreamingResponse(
        project_event_stream(request, project_id, pubsub),
        media_type="text/event-stream",
    )


def register_routes(app: FastAPI) -> None:
    app.include_router(router)
