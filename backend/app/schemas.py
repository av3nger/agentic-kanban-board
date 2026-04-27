from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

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
    WorkItemStatus,
)
from app.sanitization import (
    clean_optional_visible_text,
    clean_visible_text,
    sanitize_visible_payload,
)


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ProjectBase(BaseModel):
    name: str = Field(min_length=1, max_length=240)
    description: str | None = None
    repo_path: str | None = None
    base_branch: str | None = None
    agent_write_access_enabled: bool = False


class ProjectCreate(ProjectBase):
    pass


class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=240)
    description: str | None = None
    repo_path: str | None = None
    base_branch: str | None = None
    agent_write_access_enabled: bool | None = None


class ProjectRead(ProjectBase, ORMModel):
    id: int
    agent_write_access_approved_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ProjectSummary(ProjectRead):
    repo_configured: bool = False
    active_ticket_count: int = 0
    human_review_count: int = 0
    blocked_count: int = 0


class ProjectBranchesRead(BaseModel):
    branches: list[str] = Field(default_factory=list)


class DirectoryEntryRead(BaseModel):
    name: str
    path: str


class DirectoryListingRead(BaseModel):
    path: str
    parent_path: str | None = None
    directories: list[DirectoryEntryRead] = Field(default_factory=list)


class PendingHumanInputRead(BaseModel):
    id: int
    type: str
    questions: list[str] = Field(default_factory=list)
    payload_json: dict[str, Any] | None = None
    created_at: datetime

    @field_validator("questions")
    @classmethod
    def sanitize_questions(cls, value: list[str]) -> list[str]:
        return [clean_visible_text(question) for question in value]

    @field_validator("payload_json")
    @classmethod
    def sanitize_payload_json(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        return sanitize_visible_payload(value) if value is not None else None


class BlockingFindingPreviewRead(ORMModel):
    id: int
    title: str
    severity: FindingSeverity
    file_path: str | None = None
    suggested_fix: str | None = None


class WorkItemBase(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    description: str | None = None


class WorkItemCreate(WorkItemBase):
    status: WorkItemStatus = WorkItemStatus.BACKLOG


class WorkItemUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    description: str | None = None
    status: WorkItemStatus | None = None
    execution_brief: str | None = None
    current_agent_status: str | None = None
    latest_event_summary: str | None = None
    max_review_rounds: int | None = Field(default=None, ge=0, le=2)


class WorkItemMove(BaseModel):
    status: WorkItemStatus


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
    created_at: datetime
    updated_at: datetime
    comment_count: int = 0
    review_finding_count: int = 0
    blocking_decision_count: int = 0
    open_blocking_finding_count: int = 0
    open_blocking_finding_preview: list[BlockingFindingPreviewRead] = Field(default_factory=list)
    can_resume_workflow: bool = False
    pending_human_input: PendingHumanInputRead | None = None

    @field_validator("current_agent_status", "latest_event_summary")
    @classmethod
    def sanitize_visible_status(cls, value: str | None) -> str | None:
        return clean_optional_visible_text(value)


class WorkflowMetricsRead(BaseModel):
    work_item_id: int
    agent_run_count: int
    agent_runtime_seconds: float
    agent_runtime_seconds_by_type: dict[str, float] = Field(default_factory=dict)
    event_count: int
    raw_output_event_count: int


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


class AgentEventRead(ORMModel):
    id: int
    work_item_id: int
    agent_run_id: int | None
    event_type: str
    severity: EventSeverity
    message: str
    payload_json: dict[str, Any] | None
    created_at: datetime

    @field_validator("message")
    @classmethod
    def sanitize_message(cls, value: str) -> str:
        return clean_visible_text(value)

    @field_validator("payload_json")
    @classmethod
    def sanitize_payload_json(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        return sanitize_visible_payload(value) if value is not None else None


class AgentRunRead(ORMModel):
    id: int
    work_item_id: int
    agent_type: AgentType
    status: AgentRunStatus
    input_json: dict[str, Any] | None
    output_json: dict[str, Any] | None
    error_text: str | None
    process_pid: int | None
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime

    @field_validator("error_text")
    @classmethod
    def sanitize_error_text(cls, value: str | None) -> str | None:
        return clean_optional_visible_text(value)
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


class AnswerQuestionsRequest(BaseModel):
    answer: str = Field(min_length=1)


class RejectRequest(BaseModel):
    comment: str = Field(min_length=1)


class StartImplementationResponse(BaseModel):
    work_item: WorkItemRead
    message: str
