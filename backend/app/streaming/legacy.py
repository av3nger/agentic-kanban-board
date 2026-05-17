"""Translate :class:`WorkflowStreamEvent` into the legacy ``AgentEvent`` JSON shape.

The frontend currently consumes ``event: agent_event`` with a payload matching
the legacy ``AgentEventRead`` schema (``event_type`` string + ``payload_json``
dict). The backend persists typed ``WorkflowEvent`` rows internally; this
module is the single seam where typed events are flattened to the wire.

When the frontend is migrated to the typed contract, this module can be
deleted in favour of emitting :class:`WorkflowStreamEvent` directly.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.db.enums import EventSeverity
from app.db.models import WorkflowEvent
from app.sanitization import strip_internal_reminders
from app.streaming.events import (
    ArtifactStreamEvent,
    DecisionStreamEvent,
    FindingStreamEvent,
    HumanInputStreamEvent,
    RunStatusStreamEvent,
    StateStreamEvent,
    TaskStatus,
    TaskStreamEvent,
    TerminalStreamEvent,
    WorkflowStreamEvent,
)

_TASK_STATUS_TO_EVENT_TYPE: dict[TaskStatus, str] = {
    "running": "graph_node_started",
    "completed": "graph_node_completed",
    "error": "graph_node_failed",
    "skipped": "graph_node_skipped",
    "pending": "graph_node_started",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def to_legacy_event(
    event: WorkflowStreamEvent, *, event_id: int, work_item_id: int, created_at: datetime | None = None
) -> dict[str, Any]:
    """Return a legacy-shaped ``AgentEventRead`` dict for ``event``."""
    base = {
        "id": event_id,
        "work_item_id": work_item_id,
        "agent_run_id": getattr(event, "run_id", None),
        "severity": _severity_for(event).value,
        "created_at": (created_at or _now()).isoformat(),
    }
    event_type, message, payload = _project(event)
    base["event_type"] = event_type
    base["message"] = message
    base["payload_json"] = payload
    return base


def from_workflow_event_row(row: WorkflowEvent) -> dict[str, Any]:
    """Read a persisted typed payload back into legacy shape for REST + SSE replay."""
    typed_payload = row.payload or {}
    kind = typed_payload.get("kind", "")
    event_type, message, payload = _project_dict(kind, typed_payload, row.summary or "")
    return {
        "id": row.id,
        "work_item_id": row.work_item_id,
        "agent_run_id": row.agent_run_id,
        "event_type": event_type,
        "severity": row.severity.value,
        "message": message,
        "payload_json": payload,
        "created_at": row.created_at.isoformat() if row.created_at else _now().isoformat(),
    }


def _severity_for(event: WorkflowStreamEvent) -> EventSeverity:
    if isinstance(event, TaskStreamEvent):
        return event.severity
    if isinstance(event, FindingStreamEvent):
        return EventSeverity.WARNING if event.blocking else EventSeverity.INFO
    if isinstance(event, RunStatusStreamEvent) and event.error:
        return EventSeverity.ERROR
    return EventSeverity.INFO


def _project(event: WorkflowStreamEvent) -> tuple[str, str, dict[str, Any]]:
    if isinstance(event, TaskStreamEvent):
        event_type = _TASK_STATUS_TO_EVENT_TYPE[event.status]
        message = event.detail or event.label
        payload = {
            "node_id": event.node_id,
            "node_label": event.label,
            "status": "running" if event.status in ("running", "pending") else (
                "success" if event.status == "completed" else "error" if event.status == "error" else "skipped"
            ),
        }
        if event.route_note:
            message = f"Guardrails routed to `{event.node_id}`. {event.route_note}"
        if event.elapsed_ms is not None:
            payload["elapsed_ms"] = event.elapsed_ms
        if event.exit_code is not None:
            payload["exit_code"] = event.exit_code
        return event_type, message, payload

    if isinstance(event, ArtifactStreamEvent):
        artifact_data = event.data.model_dump() if event.data is not None else {}
        chunk = event.summary_text or ""
        return (
            "graph_node_output",
            event.summary_text or f"{event.artifact_type} ready",
            {
                "node_id": event.node_id,
                "status": "output",
                "display": "artifact",
                "artifact_type": event.artifact_type,
                "artifact": artifact_data,
                "chunk": chunk,
                "streams": ["summary"],
            },
        )

    if isinstance(event, TerminalStreamEvent):
        chunk = strip_internal_reminders(event.chunk)
        return (
            "graph_node_output",
            chunk[-200:].strip() or "stream output",
            {
                "node_id": event.node_id,
                "status": "output",
                "chunk": chunk,
                "streams": [event.stream],
            },
        )

    if isinstance(event, HumanInputStreamEvent):
        if event.payload.type == "questions":
            return (
                "questions_pending",
                f"{len(event.payload.questions)} pending questions",
                {
                    "type": "questions",
                    "questions": list(event.payload.questions),
                    "interrupt_id": event.interrupt_id,
                },
            )
        return (
            "permission_required",
            event.payload.message,
            {
                "type": "permission_request",
                "message": event.payload.message,
                "worktree_path": event.payload.worktree_path,
                "interrupt_id": event.interrupt_id,
            },
        )

    if isinstance(event, DecisionStreamEvent):
        return (
            "decision_recorded",
            event.summary,
            {
                "decision_id": event.decision_id,
                "decision_type": event.decision_type.value,
                "summary": event.summary,
                "rationale": event.rationale,
                "source": event.source.value,
                "blocking": event.blocking,
            },
        )

    if isinstance(event, FindingStreamEvent):
        return (
            "review_finding_recorded",
            event.title,
            {
                "finding_id": event.finding_id,
                "title": event.title,
                "description": event.description,
                "severity": event.severity.value,
                "blocking": event.blocking,
                "status": event.status.value,
                "file_path": event.file_path,
                "line_number": event.line_number,
                "suggested_fix": event.suggested_fix,
            },
        )

    if isinstance(event, RunStatusStreamEvent):
        return (
            f"agent_run_{event.status.value}",
            f"{event.agent_type.value} run {event.status.value}",
            {
                "run_id": event.run_id,
                "agent_type": event.agent_type.value,
                "status": event.status.value,
                "error": event.error,
            },
        )

    if isinstance(event, StateStreamEvent):
        return (
            "state_update",
            event.work_item.latest_event_summary or "State updated",
            {"work_item": event.work_item.model_dump(mode="json")},
        )

    return ("graph_node_output", "event", {})


def _project_dict(
    kind: str, typed_payload: dict[str, Any], summary: str
) -> tuple[str, str, dict[str, Any]]:
    """Same as ``_project`` but operates on a dict (for replays from DB rows)."""

    if kind == "task":
        status = typed_payload.get("status", "running")
        event_type = _TASK_STATUS_TO_EVENT_TYPE.get(status, "graph_node_output")
        payload: dict[str, Any] = {
            "node_id": typed_payload.get("node_id"),
            "node_label": typed_payload.get("label"),
            "status": "running" if status in ("running", "pending") else (
                "success" if status == "completed" else "error" if status == "error" else "skipped"
            ),
        }
        message = typed_payload.get("detail") or typed_payload.get("label") or summary
        if typed_payload.get("route_note"):
            message = f"Guardrails routed to `{typed_payload.get('node_id')}`. {typed_payload['route_note']}"
        if typed_payload.get("elapsed_ms") is not None:
            payload["elapsed_ms"] = typed_payload["elapsed_ms"]
        if typed_payload.get("exit_code") is not None:
            payload["exit_code"] = typed_payload["exit_code"]
        return event_type, message, payload

    if kind == "artifact":
        artifact_type = typed_payload.get("artifact_type")
        artifact = typed_payload.get(artifact_type) if artifact_type else None
        return (
            "graph_node_output",
            typed_payload.get("summary_text") or f"{artifact_type} ready",
            {
                "node_id": typed_payload.get("node_id"),
                "status": "output",
                "display": "artifact",
                "artifact_type": artifact_type,
                "artifact": artifact or {},
                "chunk": typed_payload.get("summary_text") or "",
                "streams": ["summary"],
            },
        )

    if kind == "terminal":
        chunk = strip_internal_reminders(typed_payload.get("chunk", ""))
        return (
            "graph_node_output",
            (chunk or "")[-200:].strip() or "stream output",
            {
                "node_id": typed_payload.get("node_id"),
                "status": "output",
                "chunk": chunk,
                "streams": [typed_payload.get("stream", "stdout")],
            },
        )

    if kind == "human_input":
        inner = typed_payload.get("payload") or {}
        if inner.get("type") == "questions":
            questions = list(inner.get("questions") or [])
            return (
                "questions_pending",
                f"{len(questions)} pending questions",
                {
                    "type": "questions",
                    "questions": questions,
                    "interrupt_id": typed_payload.get("interrupt_id"),
                },
            )
        return (
            "permission_required",
            inner.get("message", "Permission required"),
            {
                "type": "permission_request",
                "message": inner.get("message"),
                "worktree_path": inner.get("worktree_path"),
                "interrupt_id": typed_payload.get("interrupt_id"),
            },
        )

    if kind == "decision":
        return (
            "decision_recorded",
            typed_payload.get("summary", ""),
            typed_payload,
        )

    if kind == "finding":
        return (
            "review_finding_recorded",
            typed_payload.get("title", ""),
            typed_payload,
        )

    if kind == "run_status":
        return (
            f"agent_run_{typed_payload.get('status', 'unknown')}",
            f"{typed_payload.get('agent_type', 'agent')} run {typed_payload.get('status', '')}",
            typed_payload,
        )

    if kind == "state":
        return ("state_update", summary or "State updated", typed_payload)

    return ("graph_node_output", summary or "event", typed_payload)
