"""Canonical workflow event contract.

Every event emitted by the workflow flows through this discriminated union.
The same Pydantic models back the SSE wire format and the persisted
``workflow_events`` row payloads, so the frontend, the database, and the
streaming projector all see one shape.

Variants
========
- ``task``        : per-node lifecycle (queued/running/completed/error/skipped)
- ``artifact``    : structured outputs (plan, plan review, implementation, review)
- ``terminal``    : raw subprocess chunks
- ``human_input`` : the workflow paused on an ``interrupt()`` call
- ``state``       : a refreshed work item snapshot (drives board cards)
- ``decision``    : an agent decision was recorded
- ``finding``     : a review finding was created or transitioned
- ``run_status``  : an ``AgentRun`` row changed lifecycle state
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.artifacts.models import (
    ImplementationArtifact,
    ImplementationReviewArtifact,
    PlanArtifact,
    PlanReviewArtifact,
)
from app.db.enums import (
    AgentRunStatus,
    AgentType,
    DecisionSource,
    DecisionType,
    EventSeverity,
    FindingSeverity,
    FindingStatus,
)


class _StreamEventBase(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# ---------------------------------------------------------------------------
# Variants
# ---------------------------------------------------------------------------


TaskStatus = Literal["pending", "running", "completed", "error", "skipped"]


class TaskStreamEvent(_StreamEventBase):
    """A workflow node started, made progress, or finished."""

    kind: Literal["task"] = "task"
    node_id: str
    label: str
    status: TaskStatus
    detail: str | None = None
    route_note: str | None = None
    severity: EventSeverity = EventSeverity.INFO
    elapsed_ms: int | None = None
    exit_code: int | None = None


ArtifactType = Literal["plan", "plan_review", "implementation", "implementation_review"]


class ArtifactStreamEvent(_StreamEventBase):
    """A typed artifact (plan, review, implementation, ...) was produced."""

    kind: Literal["artifact"] = "artifact"
    node_id: str
    artifact_type: ArtifactType
    plan: PlanArtifact | None = None
    plan_review: PlanReviewArtifact | None = None
    implementation: ImplementationArtifact | None = None
    implementation_review: ImplementationReviewArtifact | None = None
    summary_text: str | None = None

    @property
    def data(self) -> Any:
        return {
            "plan": self.plan,
            "plan_review": self.plan_review,
            "implementation": self.implementation,
            "implementation_review": self.implementation_review,
        }[self.artifact_type]


class TerminalStreamEvent(_StreamEventBase):
    """A subprocess emitted bytes on stdout or stderr."""

    kind: Literal["terminal"] = "terminal"
    node_id: str
    run_id: int | None = None
    stream: Literal["stdout", "stderr"] = "stdout"
    chunk: str
    sequence: int = 0


class QuestionsInterrupt(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    type: Literal["questions"] = "questions"
    questions: list[str] = Field(default_factory=list)
    context: str | None = None


class PermissionInterrupt(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    type: Literal["permission_request"] = "permission_request"
    message: str
    worktree_path: str | None = None


InterruptPayload = Annotated[
    QuestionsInterrupt | PermissionInterrupt,
    Field(discriminator="type"),
]


class HumanInputStreamEvent(_StreamEventBase):
    """The workflow paused waiting on a human."""

    kind: Literal["human_input"] = "human_input"
    interrupt_id: str
    payload: InterruptPayload


class WorkItemSnapshot(BaseModel):
    """Slim snapshot of a work item; matches frontend ``WorkItem`` shape."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: int
    project_id: int
    title: str
    description: str | None = None
    status: str
    execution_brief: str | None = None
    brief_approved_at: datetime | None = None
    current_agent_status: str | None = None
    latest_event_summary: str | None = None
    review_round: int = 0
    max_review_rounds: int = 2
    branch_name: str | None = None
    worktree_path: str | None = None
    workflow_thread_id: str | None = None
    updated_at: datetime
    created_at: datetime


class StateStreamEvent(_StreamEventBase):
    """A refreshed work item snapshot for board/cards reactivity."""

    kind: Literal["state"] = "state"
    work_item: WorkItemSnapshot


class DecisionStreamEvent(_StreamEventBase):
    """An agent decision was persisted."""

    kind: Literal["decision"] = "decision"
    decision_id: int | None = None
    decision_type: DecisionType
    summary: str
    rationale: str | None = None
    source: DecisionSource
    blocking: bool = False


class FindingStreamEvent(_StreamEventBase):
    """A review finding was created or transitioned."""

    kind: Literal["finding"] = "finding"
    finding_id: int
    title: str
    description: str | None = None
    severity: FindingSeverity
    blocking: bool
    status: FindingStatus
    file_path: str | None = None
    line_number: int | None = None
    suggested_fix: str | None = None


class RunStatusStreamEvent(_StreamEventBase):
    """An agent run lifecycle transition."""

    kind: Literal["run_status"] = "run_status"
    run_id: int
    agent_type: AgentType
    status: AgentRunStatus
    error: str | None = None


# ---------------------------------------------------------------------------
# Discriminated union
# ---------------------------------------------------------------------------

WorkflowStreamEvent = Annotated[
    TaskStreamEvent | ArtifactStreamEvent | TerminalStreamEvent | HumanInputStreamEvent | StateStreamEvent | DecisionStreamEvent | FindingStreamEvent | RunStatusStreamEvent,
    Field(discriminator="kind"),
]


__all__ = [
    "ArtifactStreamEvent",
    "ArtifactType",
    "DecisionStreamEvent",
    "FindingStreamEvent",
    "HumanInputStreamEvent",
    "InterruptPayload",
    "PermissionInterrupt",
    "QuestionsInterrupt",
    "RunStatusStreamEvent",
    "StateStreamEvent",
    "TaskStatus",
    "TaskStreamEvent",
    "TerminalStreamEvent",
    "WorkflowStreamEvent",
    "WorkItemSnapshot",
]
