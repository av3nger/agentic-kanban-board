from __future__ import annotations

from app.agent_runners import parse_claude_stream_event


def test_parse_claude_stream_result_event_exposes_final_text() -> None:
    event = parse_claude_stream_event(
        '{"type":"result","subtype":"success","result":"{\\"summary\\":\\"done\\"}","duration_ms":1200}'
    )

    assert event is not None
    assert event.message == "Claude completed: {\"summary\":\"done\"}"
    assert event.result_text == '{"summary":"done"}'
    assert event.payload["claude_event_type"] == "result"


def test_parse_claude_stream_assistant_tool_use_event() -> None:
    event = parse_claude_stream_event(
        '{"type":"assistant","message":{"content":[{"type":"tool_use","name":"Edit","input":{"file_path":"app.py"}}]}}'
    )

    assert event is not None
    assert event.message == "Claude used Edit"
    assert event.payload["tool_names"] == ["Edit"]


def test_parse_claude_stream_ignores_malformed_lines() -> None:
    assert parse_claude_stream_event("not json") is None
