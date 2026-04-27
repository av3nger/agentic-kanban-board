from __future__ import annotations

import os
import re
import signal
import subprocess
import time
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
    AgentType,
    CommentAuthorType,
    DecisionSource,
    DecisionType,
    EventSeverity,
    FileChange,
    FindingStatus,
    Project,
    ReviewFinding,
    TicketComment,
    WorkflowInterrupt,
    WorkflowInterruptStatus,
    WorkItem,
    WorkItemStatus,
    utcnow,
)
from app.sanitization import clean_visible_text, sanitize_visible_payload
from app.schemas import (
    BlockingFindingPreviewRead,
    DirectoryEntryRead,
    DirectoryListingRead,
    PendingHumanInputRead,
    ProjectSummary,
    WorkflowMetricsRead,
    WorkItemRead,
)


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
    read.open_blocking_finding_preview = [
        BlockingFindingPreviewRead.model_validate(finding)
        for finding in db.scalars(
            select(ReviewFinding)
            .where(
                ReviewFinding.work_item_id == work_item.id,
                ReviewFinding.status == FindingStatus.OPEN,
                ReviewFinding.blocking.is_(True),
            )
            .order_by(ReviewFinding.created_at.desc(), ReviewFinding.id.desc())
            .limit(3)
        ).all()
    ]
    read.blocking_decision_count = _count(
        db,
        select(func.count(AgentDecision.id)).where(
            AgentDecision.work_item_id == work_item.id,
            AgentDecision.blocking.is_(True),
        ),
    )
    read.pending_human_input = pending_human_input_for_work_item(db, work_item.id)
    read.can_resume_workflow = can_resume_workflow(db, work_item, read.pending_human_input is not None)
    return read


def _run_duration_seconds(run: AgentRun) -> float:
    if run.started_at is None or run.completed_at is None:
        return 0.0
    return max(0.0, round((run.completed_at - run.started_at).total_seconds(), 1))


def workflow_metrics_for_work_item(db: Session, work_item: WorkItem) -> WorkflowMetricsRead:
    runs = db.scalars(select(AgentRun).where(AgentRun.work_item_id == work_item.id)).all()
    runtime_by_type = {agent_type.value: 0.0 for agent_type in AgentType}
    total_runtime = 0.0
    for run in runs:
        duration = _run_duration_seconds(run)
        total_runtime += duration
        runtime_by_type[run.agent_type.value] = round(runtime_by_type.get(run.agent_type.value, 0.0) + duration, 1)

    total_runtime = round(total_runtime, 1)
    return WorkflowMetricsRead(
        work_item_id=work_item.id,
        agent_run_count=len(runs),
        agent_runtime_seconds=total_runtime,
        agent_runtime_seconds_by_type=runtime_by_type,
        event_count=_count(db, select(func.count(AgentEvent.id)).where(AgentEvent.work_item_id == work_item.id)),
        raw_output_event_count=_count(
            db,
            select(func.count(AgentEvent.id)).where(
                AgentEvent.work_item_id == work_item.id,
                AgentEvent.event_type == "graph_node_output",
            ),
        ),
    )


def _as_string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def pending_human_input_for_work_item(
    db: Session, work_item_id: int
) -> PendingHumanInputRead | None:
    interrupt = db.scalar(
        select(WorkflowInterrupt)
        .where(
            WorkflowInterrupt.work_item_id == work_item_id,
            WorkflowInterrupt.status == WorkflowInterruptStatus.PENDING,
        )
        .order_by(WorkflowInterrupt.created_at.desc(), WorkflowInterrupt.id.desc())
        .limit(1)
    )
    if interrupt is None:
        return None
    payload = interrupt.payload_json or {}
    return PendingHumanInputRead(
        id=interrupt.id,
        type=interrupt.interrupt_type,
        questions=_as_string_list(payload.get("questions")),
        payload_json=payload,
        created_at=interrupt.created_at,
    )


def get_pending_workflow_interrupt(
    db: Session, work_item_id: int, interrupt_type: str | None = None
) -> WorkflowInterrupt | None:
    statement = select(WorkflowInterrupt).where(
        WorkflowInterrupt.work_item_id == work_item_id,
        WorkflowInterrupt.status == WorkflowInterruptStatus.PENDING,
    )
    if interrupt_type is not None:
        statement = statement.where(WorkflowInterrupt.interrupt_type == interrupt_type)
    return db.scalar(statement.order_by(WorkflowInterrupt.created_at.desc(), WorkflowInterrupt.id.desc()).limit(1))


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
    return (Path.home() / ".agentic-project-board" / "worktrees" / f"project-{project.id}").resolve()


def list_project_branches(project: Project) -> list[str]:
    if not project.repo_path:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Configure a repo path before selecting a branch")

    repo_path = Path(project.repo_path).expanduser().resolve()
    if not repo_path.exists():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Repo path does not exist: {repo_path}")

    rev_parse = subprocess.run(
        ["git", "rev-parse", "--is-inside-work-tree"],
        cwd=repo_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if rev_parse.returncode != 0:
        detail = (rev_parse.stderr or rev_parse.stdout or "Path is not a git repository").strip()
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail)

    result = subprocess.run(
        ["git", "for-each-ref", "--format=%(refname:short)", "refs/heads", "refs/remotes"],
        cwd=repo_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "Failed to list branches").strip()
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail)

    branches = {
        branch.strip()
        for branch in result.stdout.splitlines()
        if branch.strip() and branch.strip() != "HEAD" and not branch.strip().endswith("/HEAD")
    }
    return sorted(branches, key=str.casefold)


def list_filesystem_directories(path: str | None = None) -> DirectoryListingRead:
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

    if not resolved.exists():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Directory does not exist: {resolved}")
    if not resolved.is_dir():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Path is not a directory: {resolved}")

    directories: list[DirectoryEntryRead] = []
    try:
        children = list(resolved.iterdir())
    except OSError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Cannot read directory: {exc}") from exc

    for child in sorted(children, key=lambda item: item.name.casefold()):
        if child.name.startswith("."):
            continue
        try:
            child_path = child.resolve()
            if not child_path.is_relative_to(home):
                continue
            child_relative_parts = child_path.relative_to(home).parts
            if child.is_dir() and not any(part.startswith(".") for part in child_relative_parts):
                directories.append(DirectoryEntryRead(name=child.name, path=str(child_path)))
        except OSError:
            continue

    parent = resolved.parent if resolved != home and resolved.parent.is_relative_to(home) else None
    return DirectoryListingRead(
        path=str(resolved),
        parent_path=str(parent) if parent else None,
        directories=directories,
    )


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
    message = clean_visible_text(message)
    payload_json = sanitize_visible_payload(payload_json) if payload_json is not None else None
    current_agent_status = (
        clean_visible_text(current_agent_status) if current_agent_status is not None else None
    )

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


def _active_agent_runs(db: Session, work_item_id: int) -> list[AgentRun]:
    return list(
        db.scalars(
            select(AgentRun).where(
                AgentRun.work_item_id == work_item_id,
                AgentRun.status.in_([AgentRunStatus.QUEUED, AgentRunStatus.RUNNING]),
            )
        ).all()
    )


def _has_active_agent_run(db: Session, work_item_id: int) -> bool:
    return bool(_active_agent_runs(db, work_item_id))


def _terminate_process(process_pid: int | None) -> bool:
    if process_pid is None:
        return False

    terminated = False

    def process_exists() -> bool:
        try:
            os.kill(process_pid, 0)
            return True
        except ProcessLookupError:
            return False
        except OSError:
            return True

    def send_signal(sig: signal.Signals) -> bool:
        try:
            os.killpg(process_pid, sig)
            return True
        except ProcessLookupError:
            return False
        except OSError:
            try:
                os.kill(process_pid, sig)
                return True
            except ProcessLookupError:
                return False
            except OSError:
                return False

    terminated = send_signal(signal.SIGTERM)
    if not terminated:
        return False

    deadline = time.monotonic() + 0.5
    while process_exists() and time.monotonic() < deadline:
        time.sleep(0.05)

    if process_exists():
        send_signal(signal.SIGKILL)
    return True


def cancel_agent_run(db: Session, run: AgentRun, reason: str = "Cancelled by operator") -> AgentRun:
    if run.status in {AgentRunStatus.COMPLETED, AgentRunStatus.FAILED, AgentRunStatus.CANCELLED}:
        return run
    run.status = AgentRunStatus.CANCELLED
    run.completed_at = utcnow()
    if not run.error_text:
        run.error_text = reason
    db.commit()
    db.refresh(run)
    process_terminated = _terminate_process(run.process_pid)
    create_event(
        db,
        run.work_item_id,
        "cancelled",
        f"Cancelled {run.agent_type.value} run #{run.id}",
        severity=EventSeverity.WARNING,
        agent_run_id=run.id,
        payload_json={"process_pid": run.process_pid, "process_terminated": process_terminated},
    )
    return run


def can_resume_workflow(
    db: Session, work_item: WorkItem, has_pending_human_input: bool | None = None
) -> bool:
    if work_item.status == WorkItemStatus.DONE:
        return False
    if work_item.status not in {WorkItemStatus.BACKLOG, WorkItemStatus.BLOCKED}:
        return False
    if not work_item.workflow_thread_id:
        return False
    if has_pending_human_input is None:
        has_pending_human_input = get_pending_workflow_interrupt(db, work_item.id) is not None
    if has_pending_human_input:
        return False
    return not _has_active_agent_run(db, work_item.id)


def validate_resume_ready(db: Session, work_item: WorkItem) -> None:
    validate_ready_for_implementation(work_item)
    if not work_item.workflow_thread_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "No workflow checkpoint exists for this ticket")
    if get_pending_workflow_interrupt(db, work_item.id) is not None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Answer pending questions before resuming workflow")
    assert_no_active_agent_run(db, work_item.id)
    if work_item.status == WorkItemStatus.DONE:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Done tickets cannot be resumed")


def pause_agentic_work(db: Session, work_item: WorkItem) -> WorkItem:
    for run in _active_agent_runs(db, work_item.id):
        cancel_agent_run(db, run, "Paused by moving ticket to Backlog")
    work_item.status = WorkItemStatus.BACKLOG
    work_item.current_agent_status = "Paused · resume available" if work_item.workflow_thread_id else None
    db.commit()
    db.refresh(work_item)
    create_event(
        db,
        work_item.id,
        "workflow_paused",
        "Workflow paused; resume available" if work_item.workflow_thread_id else "Moved to backlog",
        severity=EventSeverity.WARNING if work_item.workflow_thread_id else EventSeverity.INFO,
        current_agent_status=work_item.current_agent_status,
    )
    return work_item


def mark_cancelled_workflow_resumable(db: Session, work_item: WorkItem) -> WorkItem:
    if work_item.status == WorkItemStatus.DONE or _has_active_agent_run(db, work_item.id):
        return work_item
    if work_item.workflow_thread_id:
        work_item.status = WorkItemStatus.BLOCKED
        work_item.current_agent_status = "Cancelled · resume available"
    else:
        work_item.status = WorkItemStatus.BLOCKED
        work_item.current_agent_status = "Cancelled · start required"
    db.commit()
    db.refresh(work_item)
    create_event(
        db,
        work_item.id,
        "workflow_cancelled",
        work_item.current_agent_status or "Workflow cancelled",
        severity=EventSeverity.WARNING,
        current_agent_status=work_item.current_agent_status,
    )
    return work_item


def recover_interrupted_workflows(db: Session) -> None:
    active_runs = list(
        db.scalars(
            select(AgentRun).where(AgentRun.status.in_([AgentRunStatus.QUEUED, AgentRunStatus.RUNNING]))
        ).all()
    )
    affected_work_item_ids = {run.work_item_id for run in active_runs}
    for run in active_runs:
        run.status = AgentRunStatus.CANCELLED
        run.completed_at = utcnow()
        if not run.error_text:
            run.error_text = "Interrupted by server restart"
        _terminate_process(run.process_pid)
    db.commit()

    for work_item_id in affected_work_item_ids:
        work_item = db.get(WorkItem, work_item_id)
        if work_item is None or work_item.status == WorkItemStatus.DONE:
            continue
        if get_pending_workflow_interrupt(db, work_item_id) is not None:
            work_item.status = WorkItemStatus.BLOCKED
            work_item.current_agent_status = "Development · waiting for your answer"
            db.commit()
            continue
        work_item.status = WorkItemStatus.BLOCKED
        work_item.current_agent_status = "Interrupted · resume available"
        db.commit()
        create_event(
            db,
            work_item_id,
            "workflow_interrupted",
            "Workflow was interrupted by server restart; resume is available",
            severity=EventSeverity.WARNING,
            current_agent_status="Interrupted · resume available",
        )


def _reset_git_command(repo_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repo_path,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _reset_failure(message: str) -> HTTPException:
    return HTTPException(status.HTTP_400_BAD_REQUEST, message)


def _repo_path_for_reset(project: Project) -> Path:
    if not project.repo_path:
        raise _reset_failure("Cannot reset filesystem work because the project repo path is not configured.")
    repo_path = Path(project.repo_path).expanduser().resolve()
    if not repo_path.exists():
        raise _reset_failure(f"Cannot reset filesystem work because the repo path does not exist: {repo_path}")
    result = _reset_git_command(repo_path, "rev-parse", "--is-inside-work-tree")
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "Path is not a git repository").strip()
        raise _reset_failure(f"Cannot reset filesystem work: {detail}")
    return repo_path


def _safe_reset_worktree_path(project: Project, worktree_path: str) -> Path:
    root = get_effective_worktree_root(project).resolve()
    path = Path(worktree_path).expanduser().resolve()
    if path == root or not path.is_relative_to(root):
        raise _reset_failure(f"Refusing to remove worktree outside isolated worktree root: {path}")
    return path


def _safe_agent_branch_name(work_item: WorkItem, branch_name: str) -> bool:
    return branch_name.startswith(f"agent/{work_item.id}-")


def _reset_slugify(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", value.strip().lower()).strip("-")
    return slug[:48] or "ticket"


def _default_agent_branch_name(work_item: WorkItem) -> str:
    return f"agent/{work_item.id}-{_reset_slugify(work_item.title)}"


def _default_agent_worktree_path(work_item: WorkItem) -> Path:
    return get_effective_worktree_root(work_item.project) / f"{work_item.id}-{_reset_slugify(work_item.title)}"


def _current_worktree_branch(worktree_path: Path) -> str | None:
    result = subprocess.run(
        ["git", "branch", "--show-current"],
        cwd=worktree_path,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if result.returncode != 0:
        return None
    branch_name = result.stdout.strip()
    return branch_name or None


def _delete_agent_branch(repo_path: Path, work_item: WorkItem, branch_name: str) -> None:
    if not _safe_agent_branch_name(work_item, branch_name):
        raise _reset_failure(f"Refusing to delete unsafe branch during reset: {branch_name}")
    exists = _reset_git_command(repo_path, "show-ref", "--verify", "--quiet", f"refs/heads/{branch_name}")
    if exists.returncode != 0:
        return
    deleted = _reset_git_command(repo_path, "branch", "-D", branch_name)
    if deleted.returncode != 0:
        detail = (deleted.stderr or deleted.stdout or f"Failed to delete branch {branch_name}").strip()
        raise _reset_failure(f"Cannot delete reset branch `{branch_name}`: {detail}")


def _remove_agentic_filesystem_work(work_item: WorkItem) -> None:
    branch_names = [work_item.branch_name] if work_item.branch_name else []
    default_branch_name = _default_agent_branch_name(work_item)
    if default_branch_name not in branch_names:
        branch_names.append(default_branch_name)
    for branch_name in branch_names:
        if not _safe_agent_branch_name(work_item, branch_name):
            raise _reset_failure(f"Refusing to delete unsafe branch during reset: {branch_name}")

    worktree_paths: list[Path] = []
    if work_item.worktree_path:
        worktree_paths.append(_safe_reset_worktree_path(work_item.project, work_item.worktree_path))
    default_worktree_path = _default_agent_worktree_path(work_item)
    if default_worktree_path not in worktree_paths:
        worktree_paths.append(default_worktree_path)

    repo_path: Path | None = None
    for worktree_path in worktree_paths:
        if not worktree_path.exists():
            continue
        if not (worktree_path / ".git").exists():
            raise _reset_failure(f"Worktree path exists but is not a git worktree: {worktree_path}")
        current_branch = _current_worktree_branch(worktree_path)
        if current_branch and not _safe_agent_branch_name(work_item, current_branch):
            raise _reset_failure(f"Refusing to delete unsafe branch during reset: {current_branch}")
        if current_branch and current_branch not in branch_names:
            branch_names.append(current_branch)
        repo_path = _repo_path_for_reset(work_item.project)
        removed = _reset_git_command(repo_path, "worktree", "remove", "--force", str(worktree_path))
        if removed.returncode != 0:
            detail = (removed.stderr or removed.stdout or f"Failed to remove worktree {worktree_path}").strip()
            raise _reset_failure(f"Cannot remove reset worktree: {detail}")

    for branch_name in branch_names:
        repo_path = repo_path or _repo_path_for_reset(work_item.project)
        _delete_agent_branch(repo_path, work_item, branch_name)


def reset_agentic_work(db: Session, work_item: WorkItem) -> WorkItem:
    assert_no_active_agent_run(db, work_item.id)
    _remove_agentic_filesystem_work(work_item)

    db.query(AgentEvent).filter(AgentEvent.work_item_id == work_item.id).delete(synchronize_session=False)
    db.query(AgentDecision).filter(AgentDecision.work_item_id == work_item.id).delete(synchronize_session=False)
    db.query(WorkflowInterrupt).filter(WorkflowInterrupt.work_item_id == work_item.id).delete(
        synchronize_session=False
    )
    db.query(ReviewFinding).filter(ReviewFinding.work_item_id == work_item.id).delete(synchronize_session=False)
    db.query(FileChange).filter(FileChange.work_item_id == work_item.id).delete(synchronize_session=False)
    db.query(AgentRun).filter(AgentRun.work_item_id == work_item.id).delete(synchronize_session=False)
    db.query(TicketComment).filter(TicketComment.work_item_id == work_item.id).delete(synchronize_session=False)

    work_item.current_agent_status = None
    work_item.latest_event_summary = None
    work_item.workflow_thread_id = None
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
