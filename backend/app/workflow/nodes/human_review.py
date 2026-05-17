"""Terminal node: workflow ends pending human review."""

from __future__ import annotations

from langgraph.graph import END
from langgraph.types import Command

from app.db.enums import WorkItemStatus
from app.workflow.context import emit_task, set_work_item_status
from app.workflow.state import WorkflowState


async def human_review_node(state: WorkflowState) -> Command:
    await set_work_item_status(
        state["work_item_id"],
        WorkItemStatus.HUMAN_REVIEW,
        current_agent_status="Awaiting human review",
        latest_event_summary="Awaiting human review",
    )
    emit_task(
        node_id="human_review",
        label="Human Review",
        status="completed",
        detail="Awaiting human review",
    )
    return Command(goto=END)
