"""Enumerations shared across DB models and the streaming contract.

These are the single source of truth — backend persistence, the streaming
projector, and the frontend (via generated TS types) must all use the same
strings.
"""

from __future__ import annotations

from enum import StrEnum


class WorkItemStatus(StrEnum):
    BACKLOG = "backlog"
    PLANNING = "planning"
    READY = "ready"
    IN_DEVELOPMENT = "in_development"
    AGENT_REVIEW = "agent_review"
    HUMAN_REVIEW = "human_review"
    DONE = "done"
    BLOCKED = "blocked"


class CommentAuthorType(StrEnum):
    HUMAN = "human"
    AGENT = "agent"
    SYSTEM = "system"


class AgentType(StrEnum):
    CLAUDE = "claude"
    CODEX = "codex"
    SYSTEM = "system"


class AgentRunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class EventSeverity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    SUCCESS = "success"


class FindingSeverity(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class FindingStatus(StrEnum):
    OPEN = "open"
    RESOLVED = "resolved"
    DISMISSED = "dismissed"


class DecisionType(StrEnum):
    ASSUMPTION = "assumption"
    IMPLEMENTATION_CHOICE = "implementation_choice"
    TEST_CHOICE = "test_choice"
    REVIEW_FINDING = "review_finding"
    UNRESOLVED_QUESTION = "unresolved_question"
    HUMAN_OVERRIDE = "human_override"


class DecisionSource(StrEnum):
    PLANNING = "planning"
    CLAUDE = "claude"
    CODEX = "codex"
    HUMAN = "human"
    SYSTEM = "system"


class FileChangeType(StrEnum):
    ADDED = "added"
    MODIFIED = "modified"
    DELETED = "deleted"
    RENAMED = "renamed"


class WorkflowEventKind(StrEnum):
    """Discriminator for ``workflow_events.kind``.

    Mirrors the ``kind`` field in :class:`app.streaming.events.WorkflowStreamEvent`.
    """

    TASK = "task"
    ARTIFACT = "artifact"
    TERMINAL = "terminal"
    HUMAN_INPUT = "human_input"
    STATE = "state"
    DECISION = "decision"
    FINDING = "finding"
    RUN_STATUS = "run_status"
