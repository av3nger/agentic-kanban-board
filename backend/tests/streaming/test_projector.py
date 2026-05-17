from app.streaming.events import TaskStreamEvent
from app.streaming.projector import project_chunk


class TestProjectChunk:
    def test_returns_none_for_non_tuple(self) -> None:
        assert project_chunk(None) is None
        assert project_chunk("nope") is None

    def test_ignores_updates_mode(self) -> None:
        chunk = ("updates", {"node": {}})
        assert project_chunk(chunk) is None

    def test_returns_none_for_unknown_envelope(self) -> None:
        chunk = ("custom", {"_kind": "other"})
        assert project_chunk(chunk) is None

    def test_round_trips_typed_event(self) -> None:
        event = TaskStreamEvent(node_id="x", label="X", status="running")
        chunk = ("custom", {"_kind": "stream_event", "event": event.model_dump()})
        result = project_chunk(chunk)
        assert isinstance(result, TaskStreamEvent)
        assert result.node_id == "x"
        assert result.status == "running"
