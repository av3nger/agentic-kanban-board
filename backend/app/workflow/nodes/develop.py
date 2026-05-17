"""Run Claude implementation; pause on permission denial."""

from __future__ import annotations

from typing import Literal

from langgraph.types import Command

from app.db.session import session_scope
from app.prompts import render_prompt
from app.workflow.claude_runs import run_claude_implementation_phase
from app.workflow.context import (
    comments_block,
    load_work_item,
    open_findings_block,
)
from app.workflow.state import WorkflowState


async def develop_node(
    state: WorkflowState,
) -> Command[Literal["collect_files", "block"]]:
    plan = state.get("plan")
    plan_review = state.get("plan_review")
    if plan is None or plan_review is None:
        return Command(
            goto="block", update={"block_reason": "Develop missing plan/plan_review"}
        )

    async with session_scope() as session:
        item = await load_work_item(session, state["work_item_id"])
        prompt = render_prompt(
            "develop",
            work_item=item,
            project=item.project,
            comments_block=await comments_block(session, item.id),
            findings_block=await open_findings_block(session, item.id),
            plan=plan.model_dump(),
            plan_review=plan_review.model_dump(),
            review_feedback_block=None,
        )
        worktree_path = item.worktree_path

    outcome = await run_claude_implementation_phase(
        work_item_id=state["work_item_id"],
        worktree_path=worktree_path,
        prompt=prompt,
        node_id="claude_development",
        label="Develop",
        phase="develop",
    )

    if outcome.denied:
        return Command(goto="block", update={"block_reason": "Permission denied"})
    if outcome.error is not None:
        return Command(
            goto="block", update={"block_reason": f"Implementation failed: {outcome.error}"}
        )
    return Command(goto="collect_files", update={"implementation": outcome.implementation})
