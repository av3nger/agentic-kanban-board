"""Terminal node: workflow stopped because of a blocker."""

from __future__ import annotations

from langgraph.graph import END
from langgraph.types import Command

from app.db.enums import EventSeverity, WorkItemStatus
from app.workflow.context import emit_task, set_work_item_status
from app.workflow.state import WorkflowState


async def block_node(state: WorkflowState) -> Command:
    reason = state.get("block_reason") or "Workflow blocked"
    await set_work_item_status(
        state["work_item_id"],
        WorkItemStatus.BLOCKED,
        current_agent_status=f"Blocked · {reason}",
        latest_event_summary=reason,
    )
    emit_task(
        node_id="block",
        label="Block",
        status="error",
        detail=reason,
        severity=EventSeverity.ERROR,
    )
    return Command(goto=END)
