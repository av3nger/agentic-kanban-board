"""Build the LangGraph ``StateGraph`` for the workflow.

All nodes return ``Command(goto=..., update=...)`` so there are no conditional
edges to maintain — routing decisions live with the node that produces them
(or in :mod:`app.workflow.routing` for shared predicates).
"""

from __future__ import annotations

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import START, StateGraph

from app.workflow.nodes import (
    ask_user_node,
    block_node,
    collect_files_node,
    develop_node,
    human_review_node,
    plan_node,
    plan_review_node,
    prepare_worktree_node,
    review_node,
    review_response_node,
)
from app.workflow.state import WorkflowState

NODE_LABELS: dict[str, str] = {
    "prepare_worktree": "Prepare Worktree",
    "plan": "Plan",
    "plan_review": "Plan Review",
    "ask_user": "Questions",
    "develop": "Develop",
    "collect_files": "Collect File Changes",
    "review": "Agent Review",
    "review_response": "Review Response",
    "human_review": "Human Review",
    "block": "Block",
}


def build_workflow_graph(checkpointer: BaseCheckpointSaver):
    graph = StateGraph(WorkflowState)
    graph.add_node("prepare_worktree", prepare_worktree_node)
    graph.add_node("plan", plan_node)
    graph.add_node("plan_review", plan_review_node)
    graph.add_node("ask_user", ask_user_node)
    graph.add_node("develop", develop_node)
    graph.add_node("collect_files", collect_files_node)
    graph.add_node("review", review_node)
    graph.add_node("review_response", review_response_node)
    graph.add_node("human_review", human_review_node)
    graph.add_node("block", block_node)

    graph.add_edge(START, "prepare_worktree")
    return graph.compile(checkpointer=checkpointer)
