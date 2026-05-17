"""Pure routing predicates.

Each function takes the current :class:`WorkflowState` and returns the name of
the next node. They have no side effects and no I/O — easy to unit test.
"""

from __future__ import annotations

from typing import Literal

from app.artifacts.models import (
    ImplementationReviewArtifact,
    PlanArtifact,
    PlanReviewArtifact,
)
from app.workflow.state import WorkflowState

PLAN_REVISION_LIMIT = 1
"""Number of times the plan can be revised before the workflow blocks."""

REVIEW_RESPONSE_LIMIT = 2
"""Number of review-response passes after the initial implementation."""


PlanNext = Literal["plan_review", "ask_user", "block"]
PlanReviewNext = Literal["develop", "plan", "ask_user", "block"]
ReviewNext = Literal["human_review", "review_response", "block"]


def _has_questions(plan: PlanArtifact | None, review: PlanReviewArtifact | None) -> bool:
    questions: list[str] = []
    if plan is not None:
        questions.extend(plan.questions_for_user)
    if review is not None:
        questions.extend(review.questions_for_user)
    return any(q.strip() for q in questions)


def _plan_actionable(plan: PlanArtifact | None) -> bool:
    return plan is not None and any(step.strip() for step in plan.steps)


def next_after_plan(state: WorkflowState) -> PlanNext:
    """Route after Claude produces a plan.

    An actionable plan always goes to ``plan_review`` so Codex can review it,
    even if the plan already has clarifying questions — Codex's review may
    add more questions, surface risks, or validate the plan. Questions get
    aggregated and asked together after review.

    A non-actionable plan with questions goes straight to ``ask_user`` (no
    point reviewing an empty plan); a non-actionable plan with no questions
    is a block.
    """
    plan = state.get("plan")
    if not _plan_actionable(plan):
        if _has_questions(plan, None):
            return "ask_user"
        return "block"
    return "plan_review"


def next_after_plan_review(state: WorkflowState) -> PlanReviewNext:
    review = state.get("plan_review")
    plan = state.get("plan")
    if review is None:
        return "plan"
    if _has_questions(plan, review):
        return "ask_user"
    if review.verdict == "ok":
        return "develop"
    if review.verdict == "unsafe":
        return "block"
    if review.verdict == "needs_user":
        return "block"
    # "revise"
    if state.get("plan_revision_count", 0) >= PLAN_REVISION_LIMIT:
        # Capped: proceed if the plan is still actionable, else block.
        if _plan_actionable(plan):
            return "develop"
        return "block"
    return "plan"


def next_after_ask_user(state: WorkflowState) -> Literal["plan", "plan_review", "develop", "block"]:
    """After human answers, re-route based on what's needed next."""
    plan = state.get("plan")
    review = state.get("plan_review")
    if not _plan_actionable(plan):
        if state.get("plan_revision_count", 0) >= PLAN_REVISION_LIMIT:
            return "block"
        return "plan"
    if review is None:
        return "plan_review"
    if review.verdict == "ok":
        return "develop"
    if review.verdict == "unsafe":
        return "block"
    if review.verdict == "needs_user":
        return "block"
    if state.get("plan_revision_count", 0) >= PLAN_REVISION_LIMIT:
        return "develop"
    return "plan"


def next_after_review(
    state: WorkflowState, max_review_rounds: int
) -> ReviewNext:
    review: ImplementationReviewArtifact | None = state.get("review")
    if review is None:
        return "human_review"
    if review.verdict == "pass":
        return "human_review"
    if review.verdict == "needs_human":
        return "human_review"
    # "fail"
    has_blocking = any(f.blocking for f in review.findings)
    if not has_blocking:
        return "human_review"
    cap = max(0, min(int(max_review_rounds), REVIEW_RESPONSE_LIMIT))
    if state.get("review_response_count", 0) >= cap:
        return "block"
    return "review_response"
