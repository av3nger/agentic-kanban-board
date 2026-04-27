from __future__ import annotations

import json
import sys
from pathlib import Path

from app.agent_runners import _run_streamed_process, parse_claude_stream_event
from app.database import SessionLocal
from app.models import Project, WorkItem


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


def test_streamed_process_preserves_assistant_text_before_result_text(tmp_path: Path) -> None:
    plan_json = {"summary": "plan", "steps": ["Implement"], "questions_for_user": []}
    assistant_event = {
        "type": "assistant",
        "message": {"content": [{"type": "text", "text": f"```json\n{json.dumps(plan_json)}\n```"}]},
    }
    result_event = {"type": "result", "subtype": "success", "result": "Plan written to disk."}
    script = (
        "import json\n"
        f"print({json.dumps(json.dumps(assistant_event))}, flush=True)\n"
        f"print({json.dumps(json.dumps(result_event))}, flush=True)\n"
    )

    with SessionLocal() as db:
        project = Project(name="Project", repo_path=str(tmp_path), base_branch="main")
        db.add(project)
        db.commit()
        work_item = WorkItem(project_id=project.id, title="Plan ticket")
        db.add(work_item)
        db.commit()
        db.refresh(work_item)

        result = _run_streamed_process(
            db,
            work_item,
            node_id="claude_plan",
            node_label="Plan",
            command=[sys.executable, "-c", script],
            cwd=tmp_path,
            agent_run_id=None,
            timeout=10,
            parse_claude_stream=True,
            emit_output_events=False,
            emit_completion_event=False,
        )

    assert result.structured_output is not None
    assert result.structured_output.startswith("```json")
    assert "Plan written to disk." in result.structured_output
