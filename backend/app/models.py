from __future__ import annotations

import enum
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, Enum, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ProjectType(str, enum.Enum):
    FIXED_SCOPE = "fixed_scope"
    RETAINER = "retainer"
    INTERNAL = "internal"
    MAINTENANCE = "maintenance"
    RESEARCH = "research"


class WorkItemStatus(str, enum.Enum):
    BACKLOG = "backlog"
    PLANNING = "planning"
    READY = "ready"
    IN_DEVELOPMENT = "in_development"
    AGENT_REVIEW = "agent_review"
    HUMAN_REVIEW = "human_review"
    DONE = "done"
    BLOCKED = "blocked"


class Priority(str, enum.Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class CommentAuthorType(str, enum.Enum):
    HUMAN = "human"
    AGENT = "agent"
    SYSTEM = "system"


class AgentType(str, enum.Enum):
    CLAUDE = "claude"
    CODEX = "codex"
    TEST_RUNNER = "test_runner"
    SYSTEM = "system"


class AgentRunStatus(str, enum.Enum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class EventSeverity(str, enum.Enum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    SUCCESS = "success"


class FindingSeverity(str, enum.Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class FindingStatus(str, enum.Enum):
    OPEN = "open"
    RESOLVED = "resolved"
    DISMISSED = "dismissed"


class DecisionType(str, enum.Enum):
    ASSUMPTION = "assumption"
    IMPLEMENTATION_CHOICE = "implementation_choice"
    TEST_CHOICE = "test_choice"
    REVIEW_FINDING = "review_finding"
    UNRESOLVED_QUESTION = "unresolved_question"
    HUMAN_OVERRIDE = "human_override"


class DecisionSource(str, enum.Enum):
    PLANNING = "planning"
    CLAUDE = "claude"
    CODEX = "codex"
    HUMAN = "human"
    SYSTEM = "system"


class TestRunStatus(str, enum.Enum):
    RUNNING = "running"
    PASSED = "passed"
    FAILED = "failed"
    SKIPPED = "skipped"


class FileChangeType(str, enum.Enum):
    ADDED = "added"
    MODIFIED = "modified"
    DELETED = "deleted"
    RENAMED = "renamed"


def enum_column(enum_cls: type[enum.Enum], name: str):
    return Enum(enum_cls, name=name, native_enum=False, validate_strings=True)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Project(Base, TimestampMixin):
    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(240), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    project_type: Mapped[ProjectType] = mapped_column(
        enum_column(ProjectType, "project_type"), default=ProjectType.INTERNAL, nullable=False
    )
    repo_path: Mapped[str | None] = mapped_column(Text)
    base_branch: Mapped[str | None] = mapped_column(String(240))
    test_command: Mapped[str | None] = mapped_column(Text)
    worktree_root: Mapped[str | None] = mapped_column(Text)

    work_items: Mapped[list[WorkItem]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )


class WorkItem(Base, TimestampMixin):
    __tablename__ = "work_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[WorkItemStatus] = mapped_column(
        enum_column(WorkItemStatus, "work_item_status"),
        default=WorkItemStatus.BACKLOG,
        nullable=False,
        index=True,
    )
    priority: Mapped[Priority] = mapped_column(
        enum_column(Priority, "priority"), default=Priority.MEDIUM, nullable=False
    )
    execution_brief: Mapped[str | None] = mapped_column(Text)
    brief_approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    current_agent_status: Mapped[str | None] = mapped_column(String(240))
    latest_event_summary: Mapped[str | None] = mapped_column(Text)
    review_round: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_review_rounds: Mapped[int] = mapped_column(Integer, default=2, nullable=False)
    branch_name: Mapped[str | None] = mapped_column(String(300))
    worktree_path: Mapped[str | None] = mapped_column(Text)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    project: Mapped[Project] = relationship(back_populates="work_items")
    comments: Mapped[list[TicketComment]] = relationship(
        back_populates="work_item", cascade="all, delete-orphan"
    )
    agent_runs: Mapped[list[AgentRun]] = relationship(
        back_populates="work_item", cascade="all, delete-orphan"
    )
    events: Mapped[list[AgentEvent]] = relationship(
        back_populates="work_item", cascade="all, delete-orphan"
    )
    review_findings: Mapped[list[ReviewFinding]] = relationship(
        back_populates="work_item", cascade="all, delete-orphan"
    )
    decisions: Mapped[list[AgentDecision]] = relationship(
        back_populates="work_item", cascade="all, delete-orphan"
    )
    test_runs: Mapped[list[TestRun]] = relationship(
        back_populates="work_item", cascade="all, delete-orphan"
    )
    file_changes: Mapped[list[FileChange]] = relationship(
        back_populates="work_item", cascade="all, delete-orphan"
    )


class TicketComment(Base, TimestampMixin):
    __tablename__ = "ticket_comments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    work_item_id: Mapped[int] = mapped_column(ForeignKey("work_items.id", ondelete="CASCADE"), index=True)
    author_type: Mapped[CommentAuthorType] = mapped_column(
        enum_column(CommentAuthorType, "comment_author_type"), nullable=False
    )
    body: Mapped[str] = mapped_column(Text, nullable=False)

    work_item: Mapped[WorkItem] = relationship(back_populates="comments")


class AgentRun(Base, TimestampMixin):
    __tablename__ = "agent_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    work_item_id: Mapped[int] = mapped_column(ForeignKey("work_items.id", ondelete="CASCADE"), index=True)
    agent_type: Mapped[AgentType] = mapped_column(enum_column(AgentType, "agent_type"), nullable=False)
    status: Mapped[AgentRunStatus] = mapped_column(
        enum_column(AgentRunStatus, "agent_run_status"), default=AgentRunStatus.QUEUED, nullable=False
    )
    input_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    output_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    error_text: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    work_item: Mapped[WorkItem] = relationship(back_populates="agent_runs")
    events: Mapped[list[AgentEvent]] = relationship(back_populates="agent_run")


class AgentEvent(Base):
    __tablename__ = "agent_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    work_item_id: Mapped[int] = mapped_column(ForeignKey("work_items.id", ondelete="CASCADE"), index=True)
    agent_run_id: Mapped[int | None] = mapped_column(ForeignKey("agent_runs.id", ondelete="SET NULL"))
    event_type: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    severity: Mapped[EventSeverity] = mapped_column(
        enum_column(EventSeverity, "event_severity"), default=EventSeverity.INFO, nullable=False
    )
    message: Mapped[str] = mapped_column(Text, nullable=False)
    payload_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    work_item: Mapped[WorkItem] = relationship(back_populates="events")
    agent_run: Mapped[AgentRun | None] = relationship(back_populates="events")


class ReviewFinding(Base, TimestampMixin):
    __tablename__ = "review_findings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    work_item_id: Mapped[int] = mapped_column(ForeignKey("work_items.id", ondelete="CASCADE"), index=True)
    agent_run_id: Mapped[int | None] = mapped_column(ForeignKey("agent_runs.id", ondelete="SET NULL"))
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[FindingSeverity] = mapped_column(
        enum_column(FindingSeverity, "finding_severity"), default=FindingSeverity.MEDIUM, nullable=False
    )
    blocking: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    status: Mapped[FindingStatus] = mapped_column(
        enum_column(FindingStatus, "finding_status"), default=FindingStatus.OPEN, nullable=False
    )
    file_path: Mapped[str | None] = mapped_column(Text)
    line_number: Mapped[int | None] = mapped_column(Integer)
    suggested_fix: Mapped[str | None] = mapped_column(Text)

    work_item: Mapped[WorkItem] = relationship(back_populates="review_findings")


class AgentDecision(Base, TimestampMixin):
    __tablename__ = "agent_decisions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    work_item_id: Mapped[int] = mapped_column(ForeignKey("work_items.id", ondelete="CASCADE"), index=True)
    agent_run_id: Mapped[int | None] = mapped_column(ForeignKey("agent_runs.id", ondelete="SET NULL"))
    decision_type: Mapped[DecisionType] = mapped_column(
        enum_column(DecisionType, "decision_type"), nullable=False
    )
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    rationale: Mapped[str | None] = mapped_column(Text)
    source: Mapped[DecisionSource] = mapped_column(
        enum_column(DecisionSource, "decision_source"), nullable=False
    )
    blocking: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    work_item: Mapped[WorkItem] = relationship(back_populates="decisions")


class TestRun(Base, TimestampMixin):
    __tablename__ = "test_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    work_item_id: Mapped[int] = mapped_column(ForeignKey("work_items.id", ondelete="CASCADE"), index=True)
    agent_run_id: Mapped[int | None] = mapped_column(ForeignKey("agent_runs.id", ondelete="SET NULL"))
    command: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[TestRunStatus] = mapped_column(enum_column(TestRunStatus, "test_run_status"), nullable=False)
    stdout: Mapped[str | None] = mapped_column(Text)
    stderr: Mapped[str | None] = mapped_column(Text)
    exit_code: Mapped[int | None] = mapped_column(Integer)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    work_item: Mapped[WorkItem] = relationship(back_populates="test_runs")


class FileChange(Base, TimestampMixin):
    __tablename__ = "file_changes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    work_item_id: Mapped[int] = mapped_column(ForeignKey("work_items.id", ondelete="CASCADE"), index=True)
    agent_run_id: Mapped[int | None] = mapped_column(ForeignKey("agent_runs.id", ondelete="SET NULL"))
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    change_type: Mapped[FileChangeType] = mapped_column(
        enum_column(FileChangeType, "file_change_type"), nullable=False
    )
    diff_summary: Mapped[str | None] = mapped_column(Text)

    work_item: Mapped[WorkItem] = relationship(back_populates="file_changes")
