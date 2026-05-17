"""SQLAlchemy 2.0 ``Mapped[]`` models for the kanban backend.

Schema decisions:

- ``workflow_events`` (typed log) replaces ``agent_events``.
- ``workflow_interrupts`` is gone — pending interrupts are read from the
  LangGraph checkpoint via ``aget_state``.
- ``agent_decisions`` is kept (UI surfaces them as a queryable list) but no
  longer carries auto-migration baggage.
- No ``ALTER`` paths; the schema is created by ``Base.metadata.create_all``.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy import (
    Enum as SAEnum,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.enums import (
    AgentRunStatus,
    AgentType,
    CommentAuthorType,
    DecisionSource,
    DecisionType,
    EventSeverity,
    FileChangeType,
    FindingSeverity,
    FindingStatus,
    WorkflowEventKind,
    WorkItemStatus,
)
from app.db.session import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _enum(enum_cls: type, name: str) -> SAEnum:
    return SAEnum(enum_cls, name=name, native_enum=False, validate_strings=True)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class Project(Base, TimestampMixin):
    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(240), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    repo_path: Mapped[str | None] = mapped_column(Text)
    base_branch: Mapped[str | None] = mapped_column(String(240))
    agent_write_access_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    agent_write_access_approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    work_items: Mapped[list[WorkItem]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )


class WorkItem(Base, TimestampMixin):
    __tablename__ = "work_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=False
    )
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[WorkItemStatus] = mapped_column(
        _enum(WorkItemStatus, "work_item_status"),
        default=WorkItemStatus.BACKLOG,
        nullable=False,
        index=True,
    )
    execution_brief: Mapped[str | None] = mapped_column(Text)
    brief_approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    current_agent_status: Mapped[str | None] = mapped_column(String(240))
    latest_event_summary: Mapped[str | None] = mapped_column(Text)
    workflow_thread_id: Mapped[str | None] = mapped_column(String(120), index=True)
    review_round: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_review_rounds: Mapped[int] = mapped_column(Integer, default=2, nullable=False)
    branch_name: Mapped[str | None] = mapped_column(String(300))
    worktree_path: Mapped[str | None] = mapped_column(Text)

    project: Mapped[Project] = relationship(back_populates="work_items")
    comments: Mapped[list[TicketComment]] = relationship(
        back_populates="work_item", cascade="all, delete-orphan"
    )
    agent_runs: Mapped[list[AgentRun]] = relationship(
        back_populates="work_item", cascade="all, delete-orphan"
    )
    events: Mapped[list[WorkflowEvent]] = relationship(
        back_populates="work_item", cascade="all, delete-orphan"
    )
    review_findings: Mapped[list[ReviewFinding]] = relationship(
        back_populates="work_item", cascade="all, delete-orphan"
    )
    decisions: Mapped[list[AgentDecision]] = relationship(
        back_populates="work_item", cascade="all, delete-orphan"
    )
    file_changes: Mapped[list[FileChange]] = relationship(
        back_populates="work_item", cascade="all, delete-orphan"
    )


class TicketComment(Base, TimestampMixin):
    __tablename__ = "ticket_comments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    work_item_id: Mapped[int] = mapped_column(
        ForeignKey("work_items.id", ondelete="CASCADE"), index=True, nullable=False
    )
    author_type: Mapped[CommentAuthorType] = mapped_column(
        _enum(CommentAuthorType, "comment_author_type"), nullable=False
    )
    body: Mapped[str] = mapped_column(Text, nullable=False)

    work_item: Mapped[WorkItem] = relationship(back_populates="comments")


class AgentRun(Base, TimestampMixin):
    __tablename__ = "agent_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    work_item_id: Mapped[int] = mapped_column(
        ForeignKey("work_items.id", ondelete="CASCADE"), index=True, nullable=False
    )
    agent_type: Mapped[AgentType] = mapped_column(_enum(AgentType, "agent_type"), nullable=False)
    status: Mapped[AgentRunStatus] = mapped_column(
        _enum(AgentRunStatus, "agent_run_status"),
        default=AgentRunStatus.QUEUED,
        nullable=False,
    )
    input_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    output_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    error_text: Mapped[str | None] = mapped_column(Text)
    process_pid: Mapped[int | None] = mapped_column(Integer)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    work_item: Mapped[WorkItem] = relationship(back_populates="agent_runs")


class WorkflowEvent(Base):
    """Typed event log; payload is a serialised :class:`WorkflowStreamEvent` variant."""

    __tablename__ = "workflow_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    work_item_id: Mapped[int] = mapped_column(
        ForeignKey("work_items.id", ondelete="CASCADE"), index=True, nullable=False
    )
    agent_run_id: Mapped[int | None] = mapped_column(ForeignKey("agent_runs.id", ondelete="SET NULL"))
    kind: Mapped[WorkflowEventKind] = mapped_column(
        _enum(WorkflowEventKind, "workflow_event_kind"), nullable=False, index=True
    )
    severity: Mapped[EventSeverity] = mapped_column(
        _enum(EventSeverity, "event_severity"),
        default=EventSeverity.INFO,
        nullable=False,
    )
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    summary: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    work_item: Mapped[WorkItem] = relationship(back_populates="events")


class ReviewFinding(Base, TimestampMixin):
    __tablename__ = "review_findings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    work_item_id: Mapped[int] = mapped_column(
        ForeignKey("work_items.id", ondelete="CASCADE"), index=True, nullable=False
    )
    agent_run_id: Mapped[int | None] = mapped_column(ForeignKey("agent_runs.id", ondelete="SET NULL"))
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[FindingSeverity] = mapped_column(
        _enum(FindingSeverity, "finding_severity"),
        default=FindingSeverity.MEDIUM,
        nullable=False,
    )
    blocking: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    status: Mapped[FindingStatus] = mapped_column(
        _enum(FindingStatus, "finding_status"),
        default=FindingStatus.OPEN,
        nullable=False,
    )
    file_path: Mapped[str | None] = mapped_column(Text)
    line_number: Mapped[int | None] = mapped_column(Integer)
    suggested_fix: Mapped[str | None] = mapped_column(Text)

    work_item: Mapped[WorkItem] = relationship(back_populates="review_findings")


class AgentDecision(Base, TimestampMixin):
    __tablename__ = "agent_decisions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    work_item_id: Mapped[int] = mapped_column(
        ForeignKey("work_items.id", ondelete="CASCADE"), index=True, nullable=False
    )
    agent_run_id: Mapped[int | None] = mapped_column(ForeignKey("agent_runs.id", ondelete="SET NULL"))
    decision_type: Mapped[DecisionType] = mapped_column(
        _enum(DecisionType, "decision_type"), nullable=False
    )
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    rationale: Mapped[str | None] = mapped_column(Text)
    source: Mapped[DecisionSource] = mapped_column(
        _enum(DecisionSource, "decision_source"), nullable=False
    )
    blocking: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    work_item: Mapped[WorkItem] = relationship(back_populates="decisions")


class FileChange(Base, TimestampMixin):
    __tablename__ = "file_changes"
    __table_args__ = (
        UniqueConstraint("work_item_id", "file_path", name="uq_file_change_work_item_path"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    work_item_id: Mapped[int] = mapped_column(
        ForeignKey("work_items.id", ondelete="CASCADE"), index=True, nullable=False
    )
    agent_run_id: Mapped[int | None] = mapped_column(ForeignKey("agent_runs.id", ondelete="SET NULL"))
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    change_type: Mapped[FileChangeType] = mapped_column(
        _enum(FileChangeType, "file_change_type"), nullable=False
    )
    diff_summary: Mapped[str | None] = mapped_column(Text)

    work_item: Mapped[WorkItem] = relationship(back_populates="file_changes")
