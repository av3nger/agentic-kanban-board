"""Typed graph state for the workflow.

The state is intentionally narrow — accumulated decisions, findings, and file
changes are persisted directly to SQL, so the graph state only carries what
routing actually needs.
"""

from __future__ import annotations

from typing import Annotated, Any, NotRequired, TypedDict

from app.artifacts.models import (
    ImplementationArtifact,
    ImplementationReviewArtifact,
    PlanArtifact,
    PlanReviewArtifact,
)


def _replace(_old: Any, new: Any) -> Any:
    """Default reducer: last-write-wins, but ignore ``None`` so existing values stick."""
    return new if new is not None else _old


class WorkflowState(TypedDict, total=False):
    work_item_id: int

    # Setup
    worktree_ready: bool

    # Plan loop
    plan: NotRequired[PlanArtifact | None]
    plan_review: NotRequired[PlanReviewArtifact | None]
    plan_revision_count: int

    # Human input
    questions_pending: bool
    last_human_answer: NotRequired[str | None]
    permission_granted: bool

    # Implementation loop
    implementation: NotRequired[ImplementationArtifact | None]
    files_collected: bool
    review: NotRequired[ImplementationReviewArtifact | None]
    review_response_count: int

    # Terminal
    block_reason: NotRequired[str | None]


# Annotation alias kept here so node modules can import it.
LastWriteWins = Annotated[Any, _replace]
