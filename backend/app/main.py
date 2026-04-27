from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.database import SessionLocal, get_db, init_db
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
    TicketComment,
    WorkflowInterruptStatus,
    WorkItem,
    WorkItemStatus,
    utcnow,
)
from app.schemas import (
    AgentDecisionRead,
    AgentEventRead,
    AgentRunRead,
    AnswerQuestionsRequest,
    ApprovalRequest,
    CommentCreate,
    CommentRead,
    DirectoryListingRead,
    FileChangeRead,
    ProjectBranchesRead,
    ProjectCreate,
    ProjectRead,
    ProjectSummary,
    ProjectUpdate,
    RejectRequest,
    ReviewFindingRead,
    StartImplementationResponse,
    WorkflowMetricsRead,
    WorkItemCreate,
    WorkItemMove,
    WorkItemRead,
    WorkItemUpdate,
)
from app.services import (
    assert_no_active_agent_run,
    create_comment,
    create_decision,
    create_event,
    create_graph_event,
    ensure_not_done_transition,
    get_agent_run_or_404,
    get_pending_workflow_interrupt,
    get_project_or_404,
    get_review_finding_or_404,
    get_work_item_or_404,
    list_filesystem_directories,
    list_project_branches,
    mark_cancelled_workflow_resumable,
    pause_agentic_work,
    project_to_summary,
    recover_interrupted_workflows,
    reset_agentic_work,
    validate_ready_for_implementation,
    validate_resume_ready,
    work_item_to_read,
    workflow_metrics_for_work_item,
)
from app.services import (
    cancel_agent_run as cancel_agent_run_service,
)
from app.workflow import (
    continue_workflow,
    execute_workflow,
    resume_workflow,
    resume_workflow_with_payload,
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    with SessionLocal() as db:
        recover_interrupted_workflows(db)
    yield


app = FastAPI(title="Agentic Project Board", version="0.1.0", lifespan=lifespan)

cors_origins = [origin.strip() for origin in os.getenv("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",")]
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/filesystem/directories", response_model=DirectoryListingRead)
def list_directories(path: str | None = None) -> DirectoryListingRead:
    return list_filesystem_directories(path)


@app.get("/projects", response_model=list[ProjectSummary])
def list_projects(db: Session = Depends(get_db)) -> list[ProjectSummary]:
    projects = db.scalars(select(Project).order_by(Project.created_at.desc())).all()
    return [project_to_summary(db, project) for project in projects]


@app.post("/projects", response_model=ProjectRead, status_code=status.HTTP_201_CREATED)
def create_project(payload: ProjectCreate, db: Session = Depends(get_db)) -> Project:
    project = Project(**payload.model_dump())
    if project.agent_write_access_enabled:
        project.agent_write_access_approved_at = utcnow()
    db.add(project)
    db.commit()
    db.refresh(project)
    return project


@app.get("/projects/{project_id}", response_model=ProjectRead)
def get_project(project_id: int, db: Session = Depends(get_db)) -> Project:
    return get_project_or_404(db, project_id)


@app.get("/projects/{project_id}/branches", response_model=ProjectBranchesRead)
def get_project_branches(project_id: int, db: Session = Depends(get_db)) -> ProjectBranchesRead:
    project = get_project_or_404(db, project_id)
    return ProjectBranchesRead(branches=list_project_branches(project))


@app.patch("/projects/{project_id}", response_model=ProjectRead)
def update_project(project_id: int, payload: ProjectUpdate, db: Session = Depends(get_db)) -> Project:
    project = get_project_or_404(db, project_id)
    data = payload.model_dump(exclude_unset=True)
    repo_changed = "repo_path" in data and data["repo_path"] != project.repo_path
    if repo_changed and "agent_write_access_enabled" not in data:
        project.agent_write_access_enabled = False
        project.agent_write_access_approved_at = None
    if "agent_write_access_enabled" in data:
        if data["agent_write_access_enabled"]:
            project.agent_write_access_approved_at = utcnow()
        else:
            project.agent_write_access_approved_at = None
    for key, value in data.items():
        setattr(project, key, value)
    db.commit()
    db.refresh(project)
    return project


@app.get("/projects/{project_id}/work-items", response_model=list[WorkItemRead])
def list_work_items(project_id: int, db: Session = Depends(get_db)) -> list[WorkItemRead]:
    get_project_or_404(db, project_id)
    items = db.scalars(
        select(WorkItem)
        .where(WorkItem.project_id == project_id)
        .order_by(WorkItem.status, WorkItem.created_at)
    ).all()
    return [work_item_to_read(db, item) for item in items]


def _last_event_id_from_request(request: Request) -> int | None:
    value = request.headers.get("last-event-id")
    if value is None:
        return None
    try:
        return max(0, int(value))
    except ValueError:
        return 0


def _is_low_level_claude_debug_event(event: AgentEvent) -> bool:
    if event.event_type != "graph_node_output":
        return False
    return (
        event.message.startswith("Claude hook event:")
        or event.message.startswith("Claude used ")
        or event.message == "Claude received tool result"
        or event.message.startswith("Claude stream event:")
    )


def _is_raw_graph_output_event(event: AgentEvent) -> bool:
    if event.event_type != "graph_node_output":
        return False
    payload = event.payload_json or {}
    if payload.get("display") == "artifact" or payload.get("artifact_type"):
        return False
    return isinstance(payload.get("chunk"), str)


def _event_visible_by_default(event: AgentEvent, include_debug: bool) -> bool:
    return include_debug or not (
        _is_low_level_claude_debug_event(event) or _is_raw_graph_output_event(event)
    )


@app.get("/projects/{project_id}/events/stream")
async def stream_project_events(
    project_id: int,
    request: Request,
    once: bool = False,
    include_debug: bool = False,
) -> StreamingResponse:
    with SessionLocal() as db:
        get_project_or_404(db, project_id)

    async def event_generator():
        last_id = _last_event_id_from_request(request)
        if last_id is None:
            with SessionLocal() as db:
                last_id = (
                    db.scalar(
                        select(AgentEvent.id)
                        .join(WorkItem, AgentEvent.work_item_id == WorkItem.id)
                        .where(WorkItem.project_id == project_id)
                        .order_by(desc(AgentEvent.id))
                        .limit(1)
                    )
                    or 0
                )
                db.rollback()
        while not await request.is_disconnected():
            with SessionLocal() as db:
                events = db.scalars(
                    select(AgentEvent)
                    .join(WorkItem, AgentEvent.work_item_id == WorkItem.id)
                    .where(WorkItem.project_id == project_id, AgentEvent.id > last_id)
                    .order_by(AgentEvent.id)
                ).all()
                payloads = [
                    (event.id, AgentEventRead.model_validate(event).model_dump_json())
                    for event in events
                    if _event_visible_by_default(event, include_debug)
                ]
                latest_seen = events[-1].id if events else last_id
                db.rollback()
            for event_id, data in payloads:
                yield f"id: {event_id}\nevent: agent_event\ndata: {data}\n\n"
            last_id = latest_seen
            if once:
                return
            await asyncio.sleep(1)

    return StreamingResponse(event_generator(), media_type="text/event-stream")


@app.post("/projects/{project_id}/work-items", response_model=WorkItemRead, status_code=status.HTTP_201_CREATED)
def create_work_item(project_id: int, payload: WorkItemCreate, db: Session = Depends(get_db)) -> WorkItemRead:
    get_project_or_404(db, project_id)
    ensure_not_done_transition(payload.status)
    item = WorkItem(project_id=project_id, **payload.model_dump())
    db.add(item)
    db.commit()
    db.refresh(item)
    create_event(db, item.id, "workflow_started", "Ticket created", severity=EventSeverity.INFO)
    db.refresh(item)
    return work_item_to_read(db, item)


@app.get("/work-items/{work_item_id}", response_model=WorkItemRead)
def get_work_item(work_item_id: int, db: Session = Depends(get_db)) -> WorkItemRead:
    item = get_work_item_or_404(db, work_item_id)
    return work_item_to_read(db, item)


@app.get("/work-items/{work_item_id}/workflow-metrics", response_model=WorkflowMetricsRead)
def get_workflow_metrics(work_item_id: int, db: Session = Depends(get_db)) -> WorkflowMetricsRead:
    item = get_work_item_or_404(db, work_item_id)
    return workflow_metrics_for_work_item(db, item)


@app.patch("/work-items/{work_item_id}", response_model=WorkItemRead)
def update_work_item(work_item_id: int, payload: WorkItemUpdate, db: Session = Depends(get_db)) -> WorkItemRead:
    item = get_work_item_or_404(db, work_item_id)
    data = payload.model_dump(exclude_unset=True)
    target_status = data.get("status")
    if target_status is not None:
        ensure_not_done_transition(target_status)
        if target_status == WorkItemStatus.IN_DEVELOPMENT:
            validate_ready_for_implementation(item)

    if "execution_brief" in data and data["execution_brief"] != item.execution_brief:
        item.brief_approved_at = None
        if item.status == WorkItemStatus.READY:
            item.status = WorkItemStatus.PLANNING

    for key, value in data.items():
        setattr(item, key, value)
    db.commit()
    db.refresh(item)
    return work_item_to_read(db, item)


@app.post("/work-items/{work_item_id}/move", response_model=WorkItemRead)
def move_work_item(work_item_id: int, payload: WorkItemMove, db: Session = Depends(get_db)) -> WorkItemRead:
    item = get_work_item_or_404(db, work_item_id)
    ensure_not_done_transition(payload.status)
    if payload.status == WorkItemStatus.BACKLOG:
        return work_item_to_read(db, pause_agentic_work(db, item))
    if payload.status == WorkItemStatus.READY and item.brief_approved_at is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Approve the execution brief before moving to Ready")
    if payload.status == WorkItemStatus.IN_DEVELOPMENT:
        validate_ready_for_implementation(item)
    item.status = payload.status
    db.commit()
    create_event(db, item.id, "moved", f"Moved to {payload.status.value.replace('_', ' ')}")
    db.refresh(item)
    return work_item_to_read(db, item)


@app.post("/work-items/{work_item_id}/approve-brief", response_model=WorkItemRead)
def approve_brief(work_item_id: int, db: Session = Depends(get_db)) -> WorkItemRead:
    item = get_work_item_or_404(db, work_item_id)
    if not item.execution_brief or not item.execution_brief.strip():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Execution brief is required before approval")
    item.brief_approved_at = utcnow()
    item.status = WorkItemStatus.READY
    db.commit()
    create_event(
        db,
        item.id,
        "brief_approved",
        "Execution brief approved; ticket is Ready",
        severity=EventSeverity.SUCCESS,
    )
    db.refresh(item)
    return work_item_to_read(db, item)


@app.post("/work-items/{work_item_id}/start-implementation", response_model=StartImplementationResponse)
def start_implementation(
    work_item_id: int,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
) -> StartImplementationResponse:
    item = get_work_item_or_404(db, work_item_id)
    validate_ready_for_implementation(item)
    assert_no_active_agent_run(db, work_item_id)
    item.status = WorkItemStatus.IN_DEVELOPMENT
    item.current_agent_status = "Implementation queued"
    item.workflow_thread_id = None
    db.commit()
    create_event(db, item.id, "workflow_started", "Implementation queued", current_agent_status="Implementation queued")
    background_tasks.add_task(execute_workflow, work_item_id)
    db.refresh(item)
    return StartImplementationResponse(work_item=work_item_to_read(db, item), message="Implementation queued")


@app.post("/work-items/{work_item_id}/resume-workflow", response_model=StartImplementationResponse)
def resume_existing_workflow(
    work_item_id: int,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
) -> StartImplementationResponse:
    item = get_work_item_or_404(db, work_item_id)
    validate_resume_ready(db, item)
    item.status = WorkItemStatus.IN_DEVELOPMENT
    item.current_agent_status = "Workflow resume queued"
    db.commit()
    create_event(
        db,
        item.id,
        "workflow_resume_queued",
        "Workflow resume queued from last checkpoint",
        current_agent_status="Workflow resume queued",
    )
    background_tasks.add_task(continue_workflow, work_item_id)
    db.refresh(item)
    return StartImplementationResponse(work_item=work_item_to_read(db, item), message="Workflow resume queued")


@app.post("/work-items/{work_item_id}/answer-questions", response_model=WorkItemRead)
def answer_questions(
    work_item_id: int,
    payload: AnswerQuestionsRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
) -> WorkItemRead:
    item = get_work_item_or_404(db, work_item_id)
    interrupt = get_pending_workflow_interrupt(db, work_item_id, "questions")
    if interrupt is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "No pending questions for this ticket")
    assert_no_active_agent_run(db, work_item_id)

    create_comment(db, item.id, payload.answer, author_type=CommentAuthorType.HUMAN)
    interrupt.status = WorkflowInterruptStatus.ANSWERED
    interrupt.response_json = {"answer": payload.answer}
    interrupt.answered_at = utcnow()
    item.status = WorkItemStatus.IN_DEVELOPMENT
    item.current_agent_status = "Answer received · resuming workflow"
    db.commit()
    create_event(
        db,
        item.id,
        "questions_answered",
        "Human answered pending agent questions; workflow queued to resume",
        severity=EventSeverity.SUCCESS,
        current_agent_status="Answer received · resuming workflow",
    )
    background_tasks.add_task(resume_workflow, work_item_id, payload.answer)
    db.refresh(item)
    return work_item_to_read(db, item)


@app.post("/work-items/{work_item_id}/grant-permissions", response_model=WorkItemRead)
def grant_permissions(
    work_item_id: int,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
) -> WorkItemRead:
    item = get_work_item_or_404(db, work_item_id)
    interrupt = get_pending_workflow_interrupt(db, work_item_id, "permission_request")
    if interrupt is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "No pending permission request for this ticket")
    assert_no_active_agent_run(db, work_item_id)

    item.project.agent_write_access_enabled = True
    item.project.agent_write_access_approved_at = utcnow()
    interrupt.status = WorkflowInterruptStatus.ANSWERED
    interrupt.response_json = {"granted": True}
    interrupt.answered_at = utcnow()
    item.status = WorkItemStatus.IN_DEVELOPMENT
    item.current_agent_status = "Permission granted · resuming workflow"
    db.commit()
    create_event(
        db,
        item.id,
        "permission_granted",
        "Human granted Claude write access to isolated worktrees; workflow queued to resume",
        severity=EventSeverity.SUCCESS,
        current_agent_status="Permission granted · resuming workflow",
    )
    background_tasks.add_task(
        resume_workflow_with_payload,
        work_item_id,
        {"granted": True},
        "Implementation workflow resumed after write permission was granted",
    )
    db.refresh(item)
    return work_item_to_read(db, item)


@app.post("/work-items/{work_item_id}/approve-done", response_model=WorkItemRead)
def approve_done(work_item_id: int, payload: ApprovalRequest, db: Session = Depends(get_db)) -> WorkItemRead:
    item = get_work_item_or_404(db, work_item_id)
    if item.status != WorkItemStatus.HUMAN_REVIEW:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Only Human Review tickets can be approved Done")
    if payload.comment:
        create_comment(db, item.id, payload.comment, author_type=CommentAuthorType.HUMAN)
    else:
        create_comment(db, item.id, "Approved as Done.", author_type=CommentAuthorType.SYSTEM)
    item.status = WorkItemStatus.DONE
    item.current_agent_status = "Done · human approved"
    db.commit()
    create_event(
        db,
        item.id,
        "approved",
        "Human approved ticket as Done",
        severity=EventSeverity.SUCCESS,
        current_agent_status="Done · human approved",
    )
    create_graph_event(
        db,
        item.id,
        "human_review",
        "Human Review",
        "success",
        "Human approved ticket as Done",
        severity=EventSeverity.SUCCESS,
        current_agent_status="Done · human approved",
    )
    db.refresh(item)
    return work_item_to_read(db, item)


@app.post("/work-items/{work_item_id}/reject", response_model=WorkItemRead)
def reject_work_item(
    work_item_id: int,
    payload: RejectRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
) -> WorkItemRead:
    item = get_work_item_or_404(db, work_item_id)
    if item.status != WorkItemStatus.HUMAN_REVIEW:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Only Human Review tickets can be rejected")
    assert_no_active_agent_run(db, work_item_id)
    create_comment(db, item.id, payload.comment, author_type=CommentAuthorType.HUMAN)
    create_decision(
        db,
        item.id,
        "Human rejected the result and requested revision.",
        decision_type=DecisionType.HUMAN_OVERRIDE,
        source=DecisionSource.HUMAN,
        blocking=True,
        rationale=payload.comment,
    )
    item.status = WorkItemStatus.IN_DEVELOPMENT
    item.current_agent_status = "Revision queued"
    item.workflow_thread_id = None
    db.commit()
    create_event(
        db,
        item.id,
        "rejected",
        "Human rejected ticket; revision queued",
        severity=EventSeverity.WARNING,
        current_agent_status="Revision queued",
    )
    create_graph_event(
        db,
        item.id,
        "human_review",
        "Human Review",
        "error",
        "Human rejected ticket; revision queued",
        severity=EventSeverity.WARNING,
        current_agent_status="Revision queued",
    )
    background_tasks.add_task(execute_workflow, work_item_id)
    db.refresh(item)
    return work_item_to_read(db, item)


@app.post("/work-items/{work_item_id}/reset-agentic-work", response_model=WorkItemRead)
def reset_work_item_agentic_work(work_item_id: int, db: Session = Depends(get_db)) -> WorkItemRead:
    item = get_work_item_or_404(db, work_item_id)
    reset_agentic_work(db, item)
    return work_item_to_read(db, item)


@app.get("/work-items/{work_item_id}/comments", response_model=list[CommentRead])
def list_comments(work_item_id: int, db: Session = Depends(get_db)) -> list[TicketComment]:
    get_work_item_or_404(db, work_item_id)
    return list(
        db.scalars(
            select(TicketComment)
            .where(TicketComment.work_item_id == work_item_id)
            .order_by(TicketComment.created_at)
        ).all()
    )


@app.post("/work-items/{work_item_id}/comments", response_model=CommentRead, status_code=status.HTTP_201_CREATED)
def add_comment(work_item_id: int, payload: CommentCreate, db: Session = Depends(get_db)) -> TicketComment:
    get_work_item_or_404(db, work_item_id)
    return create_comment(db, work_item_id, payload.body, author_type=payload.author_type)


@app.get("/work-items/{work_item_id}/events", response_model=list[AgentEventRead])
def list_events(
    work_item_id: int,
    include_debug: bool = False,
    db: Session = Depends(get_db),
) -> list[AgentEvent]:
    get_work_item_or_404(db, work_item_id)
    events = list(
        db.scalars(
            select(AgentEvent).where(AgentEvent.work_item_id == work_item_id).order_by(AgentEvent.created_at)
        ).all()
    )
    return [event for event in events if _event_visible_by_default(event, include_debug)]


@app.get("/work-items/{work_item_id}/events/stream")
async def stream_events(
    work_item_id: int,
    request: Request,
    once: bool = False,
    include_debug: bool = False,
) -> StreamingResponse:
    async def event_generator():
        last_id = _last_event_id_from_request(request) or 0
        with SessionLocal() as db:
            if db.get(WorkItem, work_item_id) is None:
                db.rollback()
                yield "event: error\ndata: {\"detail\":\"Work item not found\"}\n\n"
                return
            db.rollback()
        while not await request.is_disconnected():
            with SessionLocal() as db:
                events = db.scalars(
                    select(AgentEvent)
                    .where(AgentEvent.work_item_id == work_item_id, AgentEvent.id > last_id)
                    .order_by(AgentEvent.id)
                ).all()
                payloads = [
                    (event.id, AgentEventRead.model_validate(event).model_dump_json())
                    for event in events
                    if _event_visible_by_default(event, include_debug)
                ]
                latest_seen = events[-1].id if events else last_id
                db.rollback()
            for event_id, data in payloads:
                yield f"id: {event_id}\nevent: agent_event\ndata: {data}\n\n"
            last_id = latest_seen
            if once:
                return
            await asyncio.sleep(1)

    return StreamingResponse(event_generator(), media_type="text/event-stream")


@app.get("/work-items/{work_item_id}/review-findings", response_model=list[ReviewFindingRead])
def list_review_findings(work_item_id: int, db: Session = Depends(get_db)) -> list[ReviewFinding]:
    get_work_item_or_404(db, work_item_id)
    return list(
        db.scalars(
            select(ReviewFinding)
            .where(ReviewFinding.work_item_id == work_item_id)
            .order_by(ReviewFinding.created_at.desc())
        ).all()
    )


@app.post("/review-findings/{finding_id}/resolve", response_model=ReviewFindingRead)
def resolve_review_finding(finding_id: int, db: Session = Depends(get_db)) -> ReviewFinding:
    finding = get_review_finding_or_404(db, finding_id)
    finding.status = FindingStatus.RESOLVED
    db.commit()
    db.refresh(finding)
    create_event(db, finding.work_item_id, "review_finding_resolved", f"Resolved finding: {finding.title}")
    return finding


@app.post("/review-findings/{finding_id}/dismiss", response_model=ReviewFindingRead)
def dismiss_review_finding(finding_id: int, db: Session = Depends(get_db)) -> ReviewFinding:
    finding = get_review_finding_or_404(db, finding_id)
    finding.status = FindingStatus.DISMISSED
    db.commit()
    db.refresh(finding)
    create_event(db, finding.work_item_id, "review_finding_dismissed", f"Dismissed finding: {finding.title}")
    return finding


@app.get("/work-items/{work_item_id}/decisions", response_model=list[AgentDecisionRead])
def list_decisions(work_item_id: int, db: Session = Depends(get_db)) -> list[AgentDecision]:
    get_work_item_or_404(db, work_item_id)
    return list(
        db.scalars(
            select(AgentDecision)
            .where(AgentDecision.work_item_id == work_item_id)
            .order_by(desc(AgentDecision.blocking), AgentDecision.created_at.desc())
        ).all()
    )


@app.get("/work-items/{work_item_id}/agent-runs", response_model=list[AgentRunRead])
def list_agent_runs(work_item_id: int, db: Session = Depends(get_db)) -> list[AgentRun]:
    get_work_item_or_404(db, work_item_id)
    return list(
        db.scalars(
            select(AgentRun).where(AgentRun.work_item_id == work_item_id).order_by(AgentRun.created_at.desc())
        ).all()
    )


@app.post("/agent-runs/{agent_run_id}/cancel", response_model=AgentRunRead)
def cancel_agent_run(agent_run_id: int, db: Session = Depends(get_db)) -> AgentRun:
    run = get_agent_run_or_404(db, agent_run_id)
    if run.status in {AgentRunStatus.COMPLETED, AgentRunStatus.FAILED, AgentRunStatus.CANCELLED}:
        return run
    cancelled_run = cancel_agent_run_service(db, run)
    work_item = db.get(WorkItem, cancelled_run.work_item_id)
    if work_item is not None:
        mark_cancelled_workflow_resumable(db, work_item)
    return cancelled_run


@app.get("/work-items/{work_item_id}/file-changes", response_model=list[FileChangeRead])
def list_file_changes(work_item_id: int, db: Session = Depends(get_db)) -> list[FileChange]:
    get_work_item_or_404(db, work_item_id)
    return list(
        db.scalars(
            select(FileChange).where(FileChange.work_item_id == work_item_id).order_by(FileChange.file_path)
        ).all()
    )
