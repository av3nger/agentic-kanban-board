"""Run Claude for an implementation phase, pausing on permission requests.

Both ``develop_node`` and ``review_response_node`` need the same lifecycle:
emit a TaskStreamEvent, drive ``ClaudeAgent``, persist any decisions Claude
returned, and pause via ``interrupt()`` if Claude reports a permission block.
This helper keeps that contract in one place.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Literal

from langgraph.types import interrupt

from app.agents.claude import ClaudeAgent
from app.agents.runner import PermissionBlocked, RunnerError
from app.artifacts.extract import parse_artifact
from app.artifacts.models import ImplementationArtifact
from app.db.enums import AgentType, DecisionSource, WorkItemStatus
from app.db.session import session_scope
from app.streaming.events import ArtifactStreamEvent, PermissionInterrupt
from app.workflow.context import (
    complete_run,
    create_run,
    emit,
    emit_human_input,
    emit_task,
    fail_run,
    load_work_item,
    record_decision,
    set_work_item_status,
    utcnow,
)

PhaseLabel = Literal["Develop", "Review Response"]
PhaseNodeId = Literal["claude_development", "review_response"]


@dataclass(frozen=True)
class ClaudeRunOutcome:
    """One of:
    - ``implementation`` set → Claude finished; caller routes to ``collect_files``.
    - ``denied`` is True → user denied write permission; caller routes to ``block``.
    - ``error`` set → non-permission failure; caller routes to ``block``.
    """

    implementation: ImplementationArtifact | None = None
    denied: bool = False
    error: str | None = None


async def run_claude_implementation_phase(
    *,
    work_item_id: int,
    worktree_path: str | None,
    prompt: str,
    node_id: PhaseNodeId,
    label: PhaseLabel,
    phase: str,
) -> ClaudeRunOutcome:
    """Drive a Claude implementation/review-response run with permission retry."""
    emit_task(node_id=node_id, label=label, status="running")
    permission_outcome = await _ensure_project_write_permission(
        work_item_id=work_item_id,
        worktree_path=worktree_path,
        node_id=node_id,
        label=label,
    )
    if permission_outcome is not None:
        return permission_outcome

    while True:
        run_id = await create_run(work_item_id, AgentType.CLAUDE, {"phase": phase})
        command, parse_stream = ClaudeAgent.build_command(prompt, worktree_path)
        cwd = worktree_path or "."
        try:
            summary, structured = await ClaudeAgent.run(
                command=command,
                cwd=cwd,
                node_id=node_id,
                run_id=run_id,
                parse_stream_json=parse_stream,
            )
        except PermissionBlocked as exc:
            await fail_run(run_id, str(exc))
            interrupt_id = uuid.uuid4().hex
            emit_human_input(
                interrupt_id=interrupt_id,
                payload=PermissionInterrupt(
                    message=(
                        "Claude needs permission to edit this project's isolated "
                        "worktree before implementation can continue."
                    ),
                    worktree_path=worktree_path,
                ),
            )
            await set_work_item_status(
                work_item_id,
                WorkItemStatus.BLOCKED,
                current_agent_status="Waiting for write permission",
            )
            answer = interrupt(
                {"type": "permission_request", "interrupt_id": interrupt_id}
            )
            granted = bool(answer.get("granted")) if isinstance(answer, dict) else bool(answer)
            if not granted:
                emit_task(
                    node_id=node_id,
                    label=label,
                    status="error",
                    detail="Permission denied",
                )
                return ClaudeRunOutcome(denied=True)
            continue
        except RunnerError as exc:
            await fail_run(run_id, str(exc))
            emit_task(node_id=node_id, label=label, status="error", detail=str(exc))
            return ClaudeRunOutcome(error=str(exc))

        impl = (
            parse_artifact(ImplementationArtifact, structured or summary.stdout)
            or ImplementationArtifact()
        )
        await complete_run(run_id, {"normalized": impl.model_dump(mode="json")})
        emit(
            ArtifactStreamEvent(
                node_id=node_id,
                artifact_type="implementation",
                implementation=impl,
                summary_text=impl.summary,
            )
        )

        # Persist Claude-emitted decisions (typed via ImplementationArtifact.decisions).
        for decision in impl.decisions:
            if not decision.summary:
                continue
            await record_decision(
                work_item_id=work_item_id,
                run_id=run_id,
                summary=decision.summary,
                decision_type=decision.type,
                source=DecisionSource.CLAUDE,
                blocking=decision.blocking,
                rationale=decision.rationale,
            )

        emit_task(
            node_id=node_id,
            label=label,
            status="completed",
            detail=impl.summary,
        )
        return ClaudeRunOutcome(implementation=impl)


async def _ensure_project_write_permission(
    *,
    work_item_id: int,
    worktree_path: str | None,
    node_id: PhaseNodeId,
    label: PhaseLabel,
) -> ClaudeRunOutcome | None:
    async with session_scope() as session:
        item = await load_work_item(session, work_item_id)
        if item.project.agent_write_access_enabled:
            return None

    interrupt_id = uuid.uuid4().hex
    emit_human_input(
        interrupt_id=interrupt_id,
        payload=PermissionInterrupt(
            message=(
                "Claude needs permission to edit this project's isolated "
                "worktree before implementation can continue."
            ),
            worktree_path=worktree_path,
        ),
    )
    await set_work_item_status(
        work_item_id,
        WorkItemStatus.BLOCKED,
        current_agent_status="Waiting for write permission",
    )
    answer = interrupt({"type": "permission_request", "interrupt_id": interrupt_id})
    granted = bool(answer.get("granted")) if isinstance(answer, dict) else bool(answer)
    if not granted:
        emit_task(node_id=node_id, label=label, status="error", detail="Permission denied")
        return ClaudeRunOutcome(denied=True)
    async with session_scope() as session:
        item = await load_work_item(session, work_item_id)
        item.project.agent_write_access_enabled = True
        item.project.agent_write_access_approved_at = utcnow()
    return None
