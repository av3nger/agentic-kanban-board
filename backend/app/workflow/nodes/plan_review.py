"""Codex reviews Claude's plan."""

from __future__ import annotations

from typing import Literal

from langgraph.types import Command

from app.agents.codex import CodexAgent
from app.agents.runner import RunnerError
from app.artifacts.extract import parse_artifact
from app.artifacts.models import PlanReviewArtifact
from app.db.enums import AgentType
from app.db.session import session_scope
from app.prompts import render_prompt
from app.streaming.events import ArtifactStreamEvent
from app.workflow.context import (
    complete_run,
    create_run,
    emit,
    emit_task,
    fail_run,
    load_work_item,
)
from app.workflow.routing import next_after_plan_review
from app.workflow.state import WorkflowState


async def plan_review_node(
    state: WorkflowState,
) -> Command[Literal["develop", "plan", "ask_user", "block"]]:
    emit_task(node_id="codex_plan_review", label="Plan Review", status="running")
    plan = state.get("plan")
    if plan is None:
        return Command(goto="plan")
    async with session_scope() as session:
        item = await load_work_item(session, state["work_item_id"])
        prompt = render_prompt(
            "plan_review",
            work_item=item,
            plan=plan.model_dump(),
        )

    run_id = await create_run(state["work_item_id"], AgentType.CODEX, {"phase": "plan_review"})
    command = CodexAgent.plan_review_command(prompt)
    cwd = item.worktree_path or "."
    try:
        summary = await CodexAgent.run(
            command=command, cwd=cwd, node_id="codex_plan_review", run_id=run_id
        )
    except RunnerError as exc:
        await fail_run(run_id, str(exc))
        emit_task(node_id="codex_plan_review", label="Plan Review", status="error", detail=str(exc))
        return Command(
            goto="block", update={"block_reason": f"Codex plan review failed: {exc}"}
        )

    review = parse_artifact(PlanReviewArtifact, summary.stdout)
    if review is None:
        await fail_run(run_id, "Codex did not return parseable JSON")
        emit_task(
            node_id="codex_plan_review",
            label="Plan Review",
            status="error",
            detail="Codex did not return parseable JSON",
        )
        return Command(
            goto="block",
            update={"block_reason": "Codex plan review produced no parseable JSON"},
        )

    await complete_run(run_id, {"normalized": review.model_dump()})
    emit(
        ArtifactStreamEvent(
            node_id="codex_plan_review",
            artifact_type="plan_review",
            plan_review=review,
            summary_text=review.summary,
        )
    )
    emit_task(
        node_id="codex_plan_review",
        label="Plan Review",
        status="completed",
        detail=f"Verdict: {review.verdict}",
    )

    new_state: WorkflowState = {"plan_review": review}  # type: ignore[typeddict-item]
    return Command(goto=next_after_plan_review({**state, **new_state}), update=new_state)
