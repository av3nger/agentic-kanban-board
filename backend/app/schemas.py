from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.models import (
    AgentRunStatus,
    AgentType,
    CommentAuthorType,
    DecisionSource,
    DecisionType,
    EventSeverity,
    FileChangeType,
    FindingSeverity,
    FindingStatus,
    Priority,
    ProjectType,
    TestRunStatus,
    WorkItemStatus,
)


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ProjectBase(BaseModel):
    name: str = Field(min_length=1, max_length=240)
    description: str | None = None
    project_type: ProjectType = ProjectType.INTERNAL
    repo_path: str | None = None
    base_branch: str | None = None
    test_command: str | None = None
    worktree_root: str | None = None


class ProjectCreate(ProjectBase):
    pass


class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=240)
    description: str | None = None
    project_type: ProjectType | None = None
    repo_path: str | None = None
    base_branch: str | None = None
    test_command: str | None = None
    worktree_root: str | None = None


class ProjectRead(ProjectBase, ORMModel):
    id: int
    created_at: datetime
    updated_at: datetime


class ProjectSummary(ProjectRead):
    repo_configured: bool = False
    active_ticket_count: int = 0
    human_review_count: int = 0
    blocked_count: int = 0


class WorkItemBase(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    description: str | None = None
    priority: Priority = Priority.MEDIUM


class WorkItemCreate(WorkItemBase):
    status: WorkItemStatus = WorkItemStatus.BACKLOG
    sort_order: int = 0


class WorkItemUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    description: str | None = None
    priority: Priority | None = None
    status: WorkItemStatus | None = None
    execution_brief: str | None = None
    current_agent_status: str | None = None
    latest_event_summary: str | None = None
    max_review_rounds: int | None = Field(default=None, ge=0, le=10)
    sort_order: int | None = None


class WorkItemMove(BaseModel):
    status: WorkItemStatus
    sort_order: int | None = None


class WorkItemRead(WorkItemBase, ORMModel):
    id: int
    project_id: int
    status: WorkItemStatus
    execution_brief: str | None
    brief_approved_at: datetime | None
    current_agent_status: str | None
    latest_event_summary: str | None
    review_round: int
    max_review_rounds: int
    branch_name: str | None
    worktree_path: str | None
    sort_order: int
    created_at: datetime
    updated_at: datetime
    comment_count: int = 0
    review_finding_count: int = 0
    blocking_decision_count: int = 0
    open_blocking_finding_count: int = 0


class CommentCreate(BaseModel):
    author_type: CommentAuthorType = CommentAuthorType.HUMAN
    body: str = Field(min_length=1)


class CommentRead(ORMModel):
    id: int
    work_item_id: int
    author_type: CommentAuthorType
    body: str
    created_at: datetime
    updated_at: datetime


class AgentEventCreate(BaseModel):
    event_type: str = Field(min_length=1, max_length=120)
    severity: EventSeverity = EventSeverity.INFO
    message: str = Field(min_length=1)
    payload_json: dict[str, Any] | None = None
    agent_run_id: int | None = None


class AgentEventRead(ORMModel):
    id: int
    work_item_id: int
    agent_run_id: int | None
    event_type: str
    severity: EventSeverity
    message: str
    payload_json: dict[str, Any] | None
    created_at: datetime


class AgentRunRead(ORMModel):
    id: int
    work_item_id: int
    agent_type: AgentType
    status: AgentRunStatus
    input_json: dict[str, Any] | None
    output_json: dict[str, Any] | None
    error_text: str | None
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ReviewFindingRead(ORMModel):
    id: int
    work_item_id: int
    agent_run_id: int | None
    title: str
    description: str
    severity: FindingSeverity
    blocking: bool
    status: FindingStatus
    file_path: str | None
    line_number: int | None
    suggested_fix: str | None
    created_at: datetime
    updated_at: datetime


class AgentDecisionRead(ORMModel):
    id: int
    work_item_id: int
    agent_run_id: int | None
    decision_type: DecisionType
    summary: str
    rationale: str | None
    source: DecisionSource
    blocking: bool
    created_at: datetime
    updated_at: datetime


class TestRunRead(ORMModel):
    id: int
    work_item_id: int
    agent_run_id: int | None
    command: str
    status: TestRunStatus
    stdout: str | None
    stderr: str | None
    exit_code: int | None
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class FileChangeRead(ORMModel):
    id: int
    work_item_id: int
    agent_run_id: int | None
    file_path: str
    change_type: FileChangeType
    diff_summary: str | None
    created_at: datetime
    updated_at: datetime


class ApprovalRequest(BaseModel):
    comment: str | None = None


class RejectRequest(BaseModel):
    comment: str = Field(min_length=1)


class StartImplementationResponse(BaseModel):
    work_item: WorkItemRead
    message: str
