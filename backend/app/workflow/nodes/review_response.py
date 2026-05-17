"""Claude responds to Codex review findings, then the cycle goes back to review.

Like ``develop_node``, this node pauses for write permission if Claude reports
a permission block — it then resumes via ``interrupt()`` once granted.
"""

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


def _format_findings(review) -> str:  # type: ignore[no-untyped-def]
    if review is None:
        return "No review feedback."
    lines: list[str] = []
    for index, finding in enumerate(review.findings, start=1):
        location = finding.file_path or ""
        if finding.file_path and finding.line_number is not None:
            location = f"{finding.file_path}:{finding.line_number}"
        suffix = f" — Suggested fix: {finding.suggested_fix}" if finding.suggested_fix else ""
        lines.append(
            f"{index}. [{finding.severity}] "
            f"{'BLOCKING' if finding.blocking else 'advisory'} "
            f"{finding.title} ({location})\n   {finding.description}{suffix}"
        )
    return "\n".join(lines) or "No review feedback."


async def review_response_node(
    state: WorkflowState,
) -> Command[Literal["collect_files", "block"]]:
    plan = state.get("plan")
    plan_review = state.get("plan_review")
    review = state.get("review")
    if plan is None or plan_review is None or review is None:
        return Command(
            goto="block", update={"block_reason": "Review-response missing context"}
        )

    async with session_scope() as session:
        item = await load_work_item(session, state["work_item_id"])
        item.review_round += 1
        prompt = render_prompt(
            "develop",
            work_item=item,
            project=item.project,
            comments_block=await comments_block(session, item.id),
            findings_block=await open_findings_block(session, item.id),
            plan=plan.model_dump(),
            plan_review=plan_review.model_dump(),
            review_feedback_block=_format_findings(review),
        )
        worktree_path = item.worktree_path

    outcome = await run_claude_implementation_phase(
        work_item_id=state["work_item_id"],
        worktree_path=worktree_path,
        prompt=prompt,
        node_id="review_response",
        label="Review Response",
        phase="review_response",
    )

    if outcome.denied:
        return Command(goto="block", update={"block_reason": "Permission denied"})
    if outcome.error is not None:
        return Command(
            goto="block", update={"block_reason": f"Review response failed: {outcome.error}"}
        )
    return Command(
        goto="collect_files",
        update={
            "implementation": outcome.implementation,
            "review_response_count": int(state.get("review_response_count", 0)) + 1,
        },
    )
