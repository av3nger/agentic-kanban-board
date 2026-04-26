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


def test_parse_claude_stream_suppresses_low_level_tool_use_event() -> None:
    assert parse_claude_stream_event(
        '{"type":"assistant","message":{"content":[{"type":"tool_use","name":"Edit","input":{"file_path":"app.py"}}]}}'
    ) is None


def test_parse_claude_stream_suppresses_hook_event() -> None:
    assert parse_claude_stream_event(
        '{"type":"system","subtype":"hook_started","hook_event":"PreToolUse"}'
    ) is None


def test_parse_claude_stream_suppresses_tool_result_event() -> None:
    assert parse_claude_stream_event(
        '{"type":"user","message":{"content":[{"type":"tool_result","content":"ok"}]}}'
    ) is None


def test_parse_claude_stream_ignores_malformed_lines() -> None:
    assert parse_claude_stream_event("not json") is None
