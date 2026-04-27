from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.models import AgentEvent, WorkItem
from app.sanitization import sanitize_visible_payload
from app.services import create_graph_event


def artifact_event_payload(
    *, artifact_type: str, artifact: dict[str, Any], text: str
) -> dict[str, Any]:
    payload = {
        "display": "artifact",
        "artifact_type": artifact_type,
        "artifact": artifact,
        "chunk": text,
        "streams": ["summary"],
    }
    return sanitize_visible_payload(payload)


def terminal_event_payload(*, chunk: str, streams: list[str]) -> dict[str, Any]:
    payload = {
        "chunk": chunk,
        "streams": sorted(set(streams)),
    }
    return sanitize_visible_payload(payload)


def emit_artifact_event(
    db: Session,
    work_item: WorkItem,
    *,
    node_id: str,
    node_label: str,
    run_id: int,
    artifact_type: str,
    artifact: dict[str, Any],
    text: str,
    message: str,
) -> AgentEvent:
    return create_graph_event(
        db,
        work_item.id,
        node_id,
        node_label,
        "output",
        message,
        agent_run_id=run_id,
        payload_json=artifact_event_payload(
            artifact_type=artifact_type,
            artifact=artifact,
            text=text,
        ),
    )
