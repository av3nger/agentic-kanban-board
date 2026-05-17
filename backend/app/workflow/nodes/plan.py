"""Run Claude planning."""

from __future__ import annotations

from typing import Literal

from langgraph.types import Command

from app.agents.claude import ClaudeAgent
from app.agents.runner import RunnerError
from app.artifacts.extract import parse_artifact
from app.artifacts.models import PlanArtifact
from app.db.enums import AgentType
from app.db.session import session_scope
from app.prompts import render_prompt
from app.streaming.events import ArtifactStreamEvent
from app.workflow.context import (
    comments_block,
    complete_run,
    create_run,
    emit,
    emit_task,
    fail_run,
    load_work_item,
)
from app.workflow.routing import next_after_plan
from app.workflow.state import WorkflowState


async def plan_node(
    state: WorkflowState,
) -> Command[Literal["plan_review", "ask_user", "block"]]:
    emit_task(node_id="claude_plan", label="Plan", status="running")
    async with session_scope() as session:
        item = await load_work_item(session, state["work_item_id"])
        ctx = {
            "work_item": item,
            "project": item.project,
            "comments_block": await comments_block(session, item.id),
            "findings_block": "No prior open Codex findings.",
            "prior_plan_review": (
                state.get("plan_review").model_dump() if state.get("plan_review") else {}
            ),
            "slash_command": None,
        }
    prompt = render_prompt("plan", **ctx)

    run_id = await create_run(state["work_item_id"], AgentType.CLAUDE, {"phase": "plan"})
    command, parse_stream = ClaudeAgent.plan_command(prompt)
    cwd = item.worktree_path or "."
    try:
        summary, structured = await ClaudeAgent.run(
            command=command,
            cwd=cwd,
            node_id="claude_plan",
            run_id=run_id,
            parse_stream_json=parse_stream,
        )
    except RunnerError as exc:
        await fail_run(run_id, str(exc))
        emit_task(node_id="claude_plan", label="Plan", status="error", detail=str(exc))
        return Command(goto="block", update={"block_reason": f"Claude planning failed: {exc}"})

    plan = parse_artifact(PlanArtifact, structured or summary.stdout)
    if plan is None:
        await fail_run(run_id, "Claude did not return parseable JSON")
        emit_task(node_id="claude_plan", label="Plan", status="error", detail="Unparseable plan")
        return Command(goto="block", update={"block_reason": "Claude planning produced no JSON"})

    await complete_run(run_id, {"normalized": plan.model_dump()})
    emit(
        ArtifactStreamEvent(
            node_id="claude_plan",
            artifact_type="plan",
            plan=plan,
            summary_text=plan.summary,
        )
    )
    emit_task(node_id="claude_plan", label="Plan", status="completed", detail=plan.summary)

    new_state: WorkflowState = {  # type: ignore[typeddict-item]
        "plan": plan,
        "plan_review": None,
        "plan_revision_count": int(state.get("plan_revision_count", 0)) + (1 if state.get("plan") else 0),
    }
    return Command(goto=next_after_plan({**state, **new_state}), update=new_state)
