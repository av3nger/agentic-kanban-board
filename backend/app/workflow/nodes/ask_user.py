"""Pause the workflow on a ``QuestionsInterrupt``."""

from __future__ import annotations

import uuid
from typing import Literal

from langgraph.types import Command, interrupt

from app.db.enums import WorkItemStatus
from app.streaming.events import QuestionsInterrupt
from app.workflow.context import emit_human_input, emit_task, set_work_item_status
from app.workflow.routing import next_after_ask_user
from app.workflow.state import WorkflowState


def _collect_questions(state: WorkflowState) -> list[str]:
    questions: list[str] = []
    plan = state.get("plan")
    review = state.get("plan_review")
    if plan is not None:
        questions.extend(plan.questions_for_user)
    if review is not None:
        questions.extend(review.questions_for_user)
    seen: set[str] = set()
    deduped: list[str] = []
    for question in questions:
        key = " ".join(question.strip().split()).casefold()
        if not key or key in seen:
            continue
        seen.add(key)
        deduped.append(question)
    return deduped


async def ask_user_node(
    state: WorkflowState,
) -> Command[Literal["plan", "plan_review", "develop", "block"]]:
    questions = _collect_questions(state)
    interrupt_id = uuid.uuid4().hex

    emit_task(node_id="ask_user", label="Questions", status="running", detail=f"{len(questions)} pending")
    emit_human_input(
        interrupt_id=interrupt_id,
        payload=QuestionsInterrupt(questions=questions),
    )
    await set_work_item_status(
        state["work_item_id"],
        WorkItemStatus.BLOCKED,
        current_agent_status="Waiting for your answer",
    )

    answer = interrupt({"type": "questions", "questions": questions, "interrupt_id": interrupt_id})

    answer_text = ""
    if isinstance(answer, dict):
        answer_text = str(answer.get("answer", "")).strip()
    elif isinstance(answer, str):
        answer_text = answer.strip()

    emit_task(node_id="ask_user", label="Questions", status="completed", detail="answered")

    new_state: WorkflowState = {  # type: ignore[typeddict-item]
        "last_human_answer": answer_text,
        "questions_pending": False,
    }
    return Command(goto=next_after_ask_user({**state, **new_state}), update=new_state)
