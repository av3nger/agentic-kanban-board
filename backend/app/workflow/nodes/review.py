"""Codex reviews the implementation."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from langgraph.types import Command

from app.agents.codex import CodexAgent
from app.agents.runner import RunnerError
from app.artifacts.extract import parse_artifact
from app.artifacts.models import ImplementationReviewArtifact
from app.db.enums import AgentType, DecisionSource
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
    record_decision,
    record_finding,
    supersede_open_findings,
)
from app.workflow.routing import next_after_review
from app.workflow.state import WorkflowState
from app.worktree.manager import diff_against_base


async def review_node(
    state: WorkflowState,
) -> Command[Literal["human_review", "review_response", "block"]]:
    emit_task(node_id="agent_review", label="Agent Review", status="running")
    plan = state.get("plan")
    impl = state.get("implementation")
    if plan is None or impl is None:
        return Command(goto="block", update={"block_reason": "Review missing plan/implementation"})

    async with session_scope() as session:
        item = await load_work_item(session, state["work_item_id"])
        worktree = Path(item.worktree_path) if item.worktree_path else None
        diff = await diff_against_base(worktree, item.project.base_branch) if worktree else ""
        prompt = render_prompt(
            "review",
            work_item=item,
            project=item.project,
            plan=plan.model_dump(),
            implementation=impl.model_dump(),
            diff_block=diff or "(no diff captured)",
        )
        max_review_rounds = int(item.max_review_rounds)

    run_id = await create_run(state["work_item_id"], AgentType.CODEX, {"phase": "review"})
    command = CodexAgent.review_command(prompt)
    cwd = item.worktree_path or "."
    try:
        summary = await CodexAgent.run(
            command=command, cwd=cwd, node_id="agent_review", run_id=run_id
        )
    except RunnerError as exc:
        await fail_run(run_id, str(exc))
        emit_task(node_id="agent_review", label="Agent Review", status="error", detail=str(exc))
        return Command(goto="block", update={"block_reason": f"Review failed: {exc}"})

    review = (
        parse_artifact(ImplementationReviewArtifact, summary.stdout)
        or ImplementationReviewArtifact.unparseable()
    )

    await complete_run(run_id, {"normalized": review.model_dump()})
    await supersede_open_findings(state["work_item_id"])

    for finding in review.findings:
        await record_finding(
            work_item_id=state["work_item_id"],
            run_id=run_id,
            title=finding.title,
            description=finding.description,
            severity=finding.severity,
            blocking=finding.blocking,
            file_path=finding.file_path,
            line_number=finding.line_number,
            suggested_fix=finding.suggested_fix,
        )
    for decision in review.decisions:
        if not decision.summary:
            continue
        await record_decision(
            work_item_id=state["work_item_id"],
            run_id=run_id,
            summary=decision.summary,
            decision_type=decision.type,
            source=DecisionSource.CODEX,
            blocking=decision.blocking,
            rationale=decision.rationale,
        )

    emit(
        ArtifactStreamEvent(
            node_id="agent_review",
            artifact_type="implementation_review",
            implementation_review=review,
            summary_text=review.summary,
        )
    )
    emit_task(
        node_id="agent_review",
        label="Agent Review",
        status="completed",
        detail=f"Verdict: {review.verdict}",
    )

    new_state: WorkflowState = {"review": review}  # type: ignore[typeddict-item]
    return Command(
        goto=next_after_review({**state, **new_state}, max_review_rounds),
        update=new_state,
    )
