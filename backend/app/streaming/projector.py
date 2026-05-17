"""Project LangGraph stream chunks into typed :class:`WorkflowStreamEvent`s.

Nodes emit through ``get_stream_writer`` with a ``{"_kind": "stream_event",
"event": <variant dict>}`` envelope; the projector unwraps that. ``"updates"``
chunks are ignored here — node-level emission is the canonical path.
"""

from __future__ import annotations

from typing import Any

from pydantic import TypeAdapter

from app.streaming.events import WorkflowStreamEvent

_adapter = TypeAdapter(WorkflowStreamEvent)


def project_chunk(chunk: Any) -> WorkflowStreamEvent | None:
    """Translate one ``astream`` chunk into a typed event, or return ``None``."""
    if not isinstance(chunk, tuple) or len(chunk) != 2:
        return None
    mode, payload = chunk
    if mode != "custom":
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("_kind") != "stream_event":
        return None
    event_dict = payload.get("event")
    if not isinstance(event_dict, dict):
        return None
    try:
        return _adapter.validate_python(event_dict)
    except Exception:
        return None
