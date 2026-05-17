import json

from app.agents.claude import parse_claude_stream_event


class TestParseClaudeStreamEvent:
    def test_returns_none_for_invalid_json(self) -> None:
        assert parse_claude_stream_event("not json") is None

    def test_system_init(self) -> None:
        line = json.dumps({"type": "system", "subtype": "init", "session_id": "abc", "model": "opus"})
        event = parse_claude_stream_event(line)
        assert event is not None
        assert "session_id" in event.payload

    def test_assistant_text(self) -> None:
        line = json.dumps(
            {
                "type": "assistant",
                "message": {"content": [{"type": "text", "text": "hi there"}]},
            }
        )
        event = parse_claude_stream_event(line)
        assert event is not None
        assert event.assistant_text == "hi there"

    def test_assistant_with_tool_use_is_ignored(self) -> None:
        line = json.dumps(
            {
                "type": "assistant",
                "message": {"content": [{"type": "tool_use", "name": "Bash"}]},
            }
        )
        assert parse_claude_stream_event(line) is None

    def test_result(self) -> None:
        line = json.dumps({"type": "result", "result": "all done", "duration_ms": 1200})
        event = parse_claude_stream_event(line)
        assert event is not None
        assert event.result_text == "all done"
