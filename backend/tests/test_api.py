from __future__ import annotations

import json
import subprocess
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from app.agent_commands import (
    _claude_build_command,
    _claude_plan_command,
    _codex_plan_review_command,
    _codex_review_command,
    _cto_command,
)
from app.agent_runners import (
    AgentRunRequest,
    CliAgentRunner,
    StreamedProcessResult,
    WorkflowError,
    _agent_no_output_timeout,
)
from app.database import SessionLocal
from app.models import (
    AgentDecision,
    AgentEvent,
    AgentRun,
    AgentRunStatus,
    AgentType,
    CommentAuthorType,
    DecisionType,
    EventSeverity,
    FindingSeverity,
    FindingStatus,
    ReviewFinding,
    TicketComment,
    WorkflowInterrupt,
    WorkflowInterruptStatus,
    WorkItem,
    WorkItemStatus,
)
from app.services import create_event, recover_interrupted_workflows
from app.workflow import (
    WorkflowPermissionRequired,
    _answered_question_keys,
    _build_claude_prompt,
    _build_codex_prompt,
    _completion_message,
    _detect_permission_blocked_output,
    _git_diff_for_review,
    _questions_for_human_input,
    execute_workflow,
    guardrails_node,
    plan_node,
    plan_review_node,
    run_claude,
    run_claude_plan,
    run_codex_plan_review,
    run_codex_review,
    run_cto_decision,
)


def run_guardrails_for_test(state: dict[str, Any]) -> dict[str, Any]:
    return cast(dict[str, Any], guardrails_node(cast(Any, state)))


def run_plan_for_test(state: dict[str, Any]) -> dict[str, Any]:
    return cast(dict[str, Any], plan_node(cast(Any, state)))


def run_plan_review_for_test(state: dict[str, Any]) -> dict[str, Any]:
    return cast(dict[str, Any], plan_review_node(cast(Any, state)))


def test_agent_phase_commands_use_requested_default_models_and_efforts(monkeypatch) -> None:
    for name in [
        "CTO_COMMAND",
        "CLAUDE_PLAN_COMMAND",
        "CODEX_PLAN_REVIEW_COMMAND",
        "CLAUDE_BUILD_COMMAND",
        "CODEX_REVIEW_COMMAND",
        "CTO_MODEL",
        "CTO_EFFORT",
        "CLAUDE_PLANNING_MODEL",
        "CLAUDE_PLANNING_EFFORT",
        "CODEX_PLANNING_MODEL",
        "CODEX_PLANNING_EFFORT",
        "CLAUDE_BUILD_MODEL",
        "CLAUDE_BUILD_EFFORT",
        "CODEX_BUILD_MODEL",
        "CODEX_BUILD_EFFORT",
        "CLAUDE_STREAM_JSON",
        "CTO_STREAM_JSON",
        "CLAUDE_PLAN_STREAM_JSON",
        "CLAUDE_BUILD_STREAM_JSON",
    ]:
        monkeypatch.delenv(name, raising=False)

    assert _cto_command("prompt")[:-1] == [
        "claude",
        "-p",
        "--model",
        "opus",
        "--effort",
        "high",
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-hook-events",
    ]
    assert _claude_plan_command("prompt")[:-1] == [
        "claude",
        "-p",
        "--model",
        "opus",
        "--effort",
        "xhigh",
        "--permission-mode",
        "plan",
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-hook-events",
    ]
    build_command = _claude_build_command("prompt", worktree_path="/tmp/worktree")
    assert build_command[:6] == [
        "claude",
        "-p",
        "--model",
        "opus",
        "--effort",
        "high",
    ]
    assert build_command[build_command.index("--agent") + 1] == "kanban-builder"
    assert "kanban-builder" in build_command[build_command.index("--agents") + 1]
    assert build_command[build_command.index("--permission-mode") + 1] == "acceptEdits"
    assert build_command[build_command.index("--add-dir") + 1] == "/tmp/worktree"
    assert build_command[build_command.index("--add-dir") + 2] == "--"
    assert build_command[build_command.index("--output-format") + 1] == "stream-json"
    assert "--verbose" in build_command
    assert "--include-hook-events" in build_command
    assert "Edit" in build_command[build_command.index("--allowedTools") + 1]
    assert build_command[-1] == "prompt"
    assert _codex_plan_review_command("prompt")[:-1] == [
        "codex",
        "exec",
        "--model",
        "gpt-5.5",
        "-c",
        'model_reasoning_effort="high"',
        "--sandbox",
        "read-only",
        "--color",
        "never",
    ]
    assert _codex_review_command("prompt")[:-1] == [
        "codex",
        "exec",
        "--model",
        "gpt-5.5",
        "-c",
        'model_reasoning_effort="high"',
        "--sandbox",
        "read-only",
        "--color",
        "never",
    ]

    monkeypatch.setenv("CLAUDE_PLANNING_EFFORT", "max")
    monkeypatch.setenv("CODEX_PLANNING_EFFORT", "max")
    assert _claude_plan_command("prompt")[:-1][5] == "xhigh"
    assert _codex_plan_review_command("prompt")[:-1][5] == 'model_reasoning_effort="high"'

    monkeypatch.setenv("CODEX_PLANNING_EFFORT", "xhigh")
    assert _codex_plan_review_command("prompt")[:-1][5] == 'model_reasoning_effort="high"'


def test_claude_stream_json_can_be_disabled_per_phase(monkeypatch) -> None:
    monkeypatch.delenv("CLAUDE_PLAN_COMMAND", raising=False)
    monkeypatch.setenv("CLAUDE_STREAM_JSON", "1")
    monkeypatch.setenv("CLAUDE_PLAN_STREAM_JSON", "0")

    command = _claude_plan_command("prompt")

    assert "--output-format" not in command
    assert command[-1] == "prompt"


def test_supervisor_routing_is_deterministic_by_default(
    client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv("AGENTIC_FAKE_AGENTS", raising=False)
    monkeypatch.delenv("SUPERVISOR_ROUTING_MODE", raising=False)

    def fail_if_cli_called(*args, **kwargs) -> StreamedProcessResult:
        raise AssertionError("Default supervisor routing should not call an LLM CLI")

    monkeypatch.setattr("app.workflow._run_agent_command", fail_if_cli_called)
    project = create_project(client)
    ticket = create_ticket(client, project["id"], title="Route without LLM")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: route safely."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")

    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = str(tmp_path)
        db.commit()

        decision = run_cto_decision(
            db,
            item,
            {
                "work_item_id": item.id,
                "step_count": 1,
                "worktree_ready": True,
                "plan": {"summary": "plan", "steps": ["Implement the fix"], "questions_for_user": []},
                "plan_review": {"verdict": "ok", "summary": "Plan is actionable"},
            },
        )

        route_run_count = db.query(AgentRun).filter(AgentRun.work_item_id == item.id).count()

    assert decision["next_action"] == "develop"
    assert route_run_count == 0


def test_streamed_process_completion_messages_hide_success_exit_code() -> None:
    assert _completion_message("claude_plan", "Plan", 0) == "Plan ready"
    assert _completion_message("codex_plan_review", "Plan Review", 0) == "Plan reviewed"
    assert _completion_message("claude_development", "Develop", 0) == "Implementation complete"
    assert _completion_message("agent_review", "Agent Review", 0) == "Review complete"
    assert _completion_message("claude_plan", "Plan", 1) == "Plan failed with exit code 1"


def test_permission_blocked_claude_output_is_detected() -> None:
    output = "Claude reports that no code changes were made because file write/edit operations were blocked."

    assert _detect_permission_blocked_output(output, "") == output


def test_successful_streamed_claude_run_ignores_stale_stdout_permission_text(
    client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    stale_stdout = "Earlier transcript: no code changes were made because file write/edit operations were blocked."

    def fake_run_agent_command(*args, **kwargs) -> StreamedProcessResult:
        return StreamedProcessResult(
            returncode=0,
            stdout=stale_stdout,
            stderr="",
            structured_output='{"summary":"Implementation complete","files":["app.py"],"checks":[]}',
        )

    monkeypatch.setattr("app.workflow._run_agent_command", fake_run_agent_command)
    project = create_project(client)
    ticket = create_ticket(client, project["id"], title="Ignore stale permission text")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: implement safely."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")

    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = str(tmp_path)
        db.commit()

        run = run_claude(
            db,
            item,
            {"summary": "plan", "steps": ["Implement the fix"], "questions_for_user": []},
            {"verdict": "ok", "summary": "Plan is actionable"},
        )

        assert run.status == AgentRunStatus.COMPLETED


def test_claude_development_emits_structured_trace_artifact(
    client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    captured_requests: list[AgentRunRequest] = []
    implementation_payload = {
        "summary": "Bulk full-remove skips failed images and keeps processing.",
        "findings_addressed": ["Bulk path now marks skip meta instead of aborting"],
        "findings_pushed_back": [
            {
                "title": "Sticky skip masks transient failures",
                "rationale": "Accepted product trade-off for bulk progress.",
            }
        ],
        "files_changed": ["app/class-media.php", "app/modules/class-full-offload.php"],
        "commands_run": ["git status"],
        "checks_run": ["php -l app/class-media.php"],
    }

    def fake_run_agent_command(*args, **kwargs) -> StreamedProcessResult:
        request = args[2]
        captured_requests.append(request)
        return StreamedProcessResult(
            returncode=0,
            stdout='{"type":"system","subtype":"hook_response","hook_event":"PostToolUse"}\n',
            stderr="",
            structured_output=json.dumps(implementation_payload),
        )

    monkeypatch.setattr("app.workflow._run_agent_command", fake_run_agent_command)
    project = create_project(client)
    ticket = create_ticket(client, project["id"], title="Readable implementation")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: implement visibly."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")

    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = str(tmp_path)
        db.commit()

        run_claude(
            db,
            item,
            {"summary": "plan", "steps": ["Implement"], "questions_for_user": []},
            {"verdict": "ok", "summary": "Plan is actionable"},
        )
        events = (
            db.query(AgentEvent)
            .filter(AgentEvent.work_item_id == item.id, AgentEvent.event_type == "graph_node_output")
            .all()
        )

    artifact_events = [
        event for event in events if (event.payload_json or {}).get("artifact_type") == "implementation"
    ]
    output_text = "".join(str((event.payload_json or {}).get("chunk", "")) for event in events)
    assert captured_requests[0].emit_output_events is False
    assert len(artifact_events) == 1
    payload = artifact_events[0].payload_json or {}
    assert payload["display"] == "artifact"
    assert payload["artifact"]["summary"] == implementation_payload["summary"]
    assert "Bulk path now marks skip meta" in payload["chunk"]
    assert "Sticky skip masks transient failures" in payload["chunk"]
    assert "hook_response" not in output_text


def test_streamed_permission_request_does_not_emit_development_success(
    client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    script = """
import json
print(json.dumps({
    "type": "result",
    "result": "Claude reports that no code changes were made because file write operations were blocked.",
}))
"""

    monkeypatch.setattr(
        "app.workflow._claude_build_command",
        lambda prompt, worktree_path=None: [sys.executable, "-c", script],
    )
    monkeypatch.setattr("app.workflow._command_uses_claude_stream_json", lambda command: True)
    project = create_project(client)
    ticket = create_ticket(client, project["id"], title="Permission does not look complete")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: implement safely."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")

    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = str(tmp_path)
        db.commit()

        with pytest.raises(WorkflowPermissionRequired):
            run_claude(
                db,
                item,
                {"summary": "plan", "steps": ["Implement the fix"], "questions_for_user": []},
                {"verdict": "ok", "summary": "Plan is actionable"},
            )

        development_successes = [
            event
            for event in db.query(AgentEvent).filter(AgentEvent.work_item_id == item.id).all()
            if event.event_type == "graph_node_completed"
            and (event.payload_json or {}).get("node_id") == "claude_development"
        ]

    assert development_successes == []


def test_agent_no_output_timeout_defaults_to_five_minute_watchdog(monkeypatch) -> None:
    monkeypatch.delenv("AGENT_NO_OUTPUT_TIMEOUT_SECONDS", raising=False)
    assert _agent_no_output_timeout() == 300

    monkeypatch.setenv("AGENT_NO_OUTPUT_TIMEOUT_SECONDS", "0")
    assert _agent_no_output_timeout() is None


def test_cli_agent_runner_aborts_silent_process(client: TestClient, tmp_path: Path) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"])

    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        runner = CliAgentRunner(no_output_timeout=0.1)

        with pytest.raises(WorkflowError, match="produced no output"):
            runner.run(
                db,
                item,
                AgentRunRequest(
                    node_id="claude_development",
                    command=[sys.executable, "-c", "import time; time.sleep(2)"],
                    cwd=tmp_path,
                    agent_run_id=None,
                    timeout=10,
                ),
            )

        failed_event = (
            db.query(AgentEvent)
            .filter(
                AgentEvent.work_item_id == item.id,
                AgentEvent.event_type == "graph_node_failed",
            )
            .one()
        )
        assert "produced no output" in failed_event.message


def test_cli_agent_runner_can_disable_silence_watchdog(client: TestClient, tmp_path: Path) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"])

    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        runner = CliAgentRunner(no_output_timeout=0.1)

        result = runner.run(
            db,
            item,
            AgentRunRequest(
                node_id="codex_plan_review",
                command=[sys.executable, "-c", "import time; time.sleep(0.2); print('ok')"],
                cwd=tmp_path,
                agent_run_id=None,
                timeout=10,
                use_no_output_timeout=False,
            ),
        )

        assert result.returncode == 0
        assert result.stdout.strip() == "ok"


def test_cli_agent_runner_parses_claude_stream_output(client: TestClient, tmp_path: Path) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"])

    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        runner = CliAgentRunner(no_output_timeout=1)
        result = runner.run(
            db,
            item,
            AgentRunRequest(
                node_id="claude_development",
                node_label="Develop",
                command=[
                    sys.executable,
                    "-c",
                    "import json; print(json.dumps({'type':'result','result':'{\"summary\":\"done\"}'}))",
                ],
                cwd=tmp_path,
                agent_run_id=None,
                timeout=10,
                parse_claude_stream=True,
                redact_command_last_arg=False,
            ),
        )

        assert result.structured_output == '{"summary":"done"}'
        messages = [
            event.message
            for event in db.query(AgentEvent)
            .filter(AgentEvent.work_item_id == item.id, AgentEvent.event_type == "graph_node_output")
            .all()
        ]
        assert 'Claude completed: {"summary":"done"}' in messages


def test_cli_agent_runner_does_not_persist_low_level_claude_stream_spam(
    client: TestClient, tmp_path: Path
) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"])
    script = """
import json
events = [
    {"type": "system", "subtype": "hook_started", "hook_event": "PreToolUse"},
    {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read", "input": {"file_path": "app.py"}}]}},
    {"type": "user", "message": {"content": [{"type": "tool_result", "content": "ok"}]}},
    {"type": "system", "subtype": "hook_response", "hook_event": "PostToolUse"},
    {"type": "result", "result": "{\\\"summary\\\":\\\"done\\\"}"},
]
for event in events:
    print(json.dumps(event))
"""

    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        runner = CliAgentRunner(no_output_timeout=1)
        result = runner.run(
            db,
            item,
            AgentRunRequest(
                node_id="claude_development",
                node_label="Develop",
                command=[sys.executable, "-c", script],
                cwd=tmp_path,
                agent_run_id=None,
                timeout=10,
                parse_claude_stream=True,
                redact_command_last_arg=False,
            ),
        )

        assert result.structured_output == '{"summary":"done"}'
        messages = [
            event.message
            for event in db.query(AgentEvent)
            .filter(AgentEvent.work_item_id == item.id, AgentEvent.event_type == "graph_node_output")
            .all()
        ]
        chunks = [
            str((event.payload_json or {}).get("chunk", ""))
            for event in db.query(AgentEvent)
            .filter(AgentEvent.work_item_id == item.id, AgentEvent.event_type == "graph_node_output")
            .all()
        ]

    assert 'Claude completed: {"summary":"done"}' in messages
    assert all("hook event" not in message for message in messages)
    assert all("received tool result" not in message for message in messages)
    assert all("Claude used" not in message for message in messages)
    assert "hook_response" not in "".join(chunks)


def init_git_repo(path: Path) -> None:
    path.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=path, check=True, capture_output=True)
    (path / "README.md").write_text("hello\n")
    subprocess.run(["git", "add", "README.md"], cwd=path, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.email=test@example.com", "-c", "user.name=Test", "commit", "-m", "init"],
        cwd=path,
        check=True,
        capture_output=True,
    )


def create_project(client: TestClient, **overrides):
    payload = {
        "name": "Agent Board",
        "repo_path": "/tmp/repo",
        "base_branch": "main",
        "agent_write_access_enabled": True,
    }
    payload.update(overrides)
    response = client.post("/projects", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def create_ticket(client: TestClient, project_id: int, **overrides):
    payload = {"title": "Add comments", "description": "Persist ticket comments"}
    payload.update(overrides)
    response = client.post(f"/projects/{project_id}/work-items", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def test_project_crud_and_repo_settings(client: TestClient) -> None:
    missing_name = client.post("/projects", json={"repo_path": "/tmp/repo"})
    assert missing_name.status_code == 422

    project = create_project(client, repo_path=None, base_branch=None)
    assert project["repo_path"] is None
    assert project["agent_write_access_enabled"] is True
    assert "project_type" not in project
    assert "worktree_root" not in project
    assert "test_command" not in project

    update = client.patch(
        f"/projects/{project['id']}",
        json={"repo_path": "/code/app", "base_branch": "main"},
    )
    assert update.status_code == 200
    assert update.json()["repo_path"] == "/code/app"

    disabled = client.patch(
        f"/projects/{project['id']}",
        json={"agent_write_access_enabled": False},
    )
    assert disabled.status_code == 200
    assert disabled.json()["agent_write_access_enabled"] is False
    assert disabled.json()["agent_write_access_approved_at"] is None

    enabled = client.patch(
        f"/projects/{project['id']}",
        json={"agent_write_access_enabled": True},
    )
    assert enabled.status_code == 200
    assert enabled.json()["agent_write_access_enabled"] is True
    assert enabled.json()["agent_write_access_approved_at"] is not None

    projects = client.get("/projects")
    assert projects.status_code == 200
    assert projects.json()[0]["repo_configured"] is True


def test_project_branches_lists_saved_repo_branches(client: TestClient, tmp_path: Path) -> None:
    repo_path = tmp_path / "repo"
    init_git_repo(repo_path)
    subprocess.run(["git", "branch", "feature/cleanup"], cwd=repo_path, check=True, capture_output=True)
    project = create_project(client, repo_path=str(repo_path), base_branch="main")

    response = client.get(f"/projects/{project['id']}/branches")

    assert response.status_code == 200
    assert response.json()["branches"] == ["feature/cleanup", "main"]


def test_git_diff_for_review_includes_untracked_file_contents(tmp_path: Path) -> None:
    repo_path = tmp_path / "repo"
    init_git_repo(repo_path)
    (repo_path / "tests").mkdir()
    (repo_path / "tests" / "test_new_behavior.py").write_text(
        "def test_new_behavior():\n    assert True\n"
    )

    diff = _git_diff_for_review(str(repo_path))

    assert "Untracked file contents:" in diff
    assert "tests/test_new_behavior.py" in diff
    assert "def test_new_behavior" in diff


def test_project_branches_requires_configured_repo(client: TestClient) -> None:
    project = create_project(client, repo_path=None, base_branch=None)

    response = client.get(f"/projects/{project['id']}/branches")

    assert response.status_code == 400


def test_directory_listing_returns_child_directories_only(client: TestClient, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "repo-a").mkdir()
    (tmp_path / "repo-b").mkdir()
    (tmp_path / ".hidden-repo").mkdir()
    (tmp_path / "visible-link-to-hidden").symlink_to(tmp_path / ".hidden-repo", target_is_directory=True)
    (tmp_path / "notes.txt").write_text("not a directory")

    response = client.get("/filesystem/directories", params={"path": str(tmp_path)})

    assert response.status_code == 200
    payload = response.json()
    assert payload["path"] == str(tmp_path.resolve())
    assert payload["parent_path"] is None
    assert payload["directories"] == [
        {"name": "repo-a", "path": str((tmp_path / "repo-a").resolve())},
        {"name": "repo-b", "path": str((tmp_path / "repo-b").resolve())},
    ]


def test_directory_listing_rejects_paths_outside_home(
    client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    home = tmp_path / "home"
    outside = tmp_path / "outside"
    home.mkdir()
    outside.mkdir()
    monkeypatch.setenv("HOME", str(home))

    response = client.get("/filesystem/directories", params={"path": str(outside)})

    assert response.status_code == 400


def test_directory_listing_defaults_to_home(client: TestClient, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "code").mkdir()

    response = client.get("/filesystem/directories")

    assert response.status_code == 200
    assert response.json()["path"] == str(tmp_path.resolve())


def test_work_item_brief_gate_and_move_rules(client: TestClient) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"])
    assert "priority" not in ticket
    assert "sort_order" not in ticket
    assert "workflow_thread_id" not in ticket

    ready = client.post(f"/work-items/{ticket['id']}/move", json={"status": "ready"})
    assert ready.status_code == 400

    start = client.post(f"/work-items/{ticket['id']}/start-implementation")
    assert start.status_code == 400

    saved = client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: add comments"})
    assert saved.status_code == 200
    assert saved.json()["brief_approved_at"] is None

    approved = client.post(f"/work-items/{ticket['id']}/approve-brief")
    assert approved.status_code == 200
    assert approved.json()["status"] == "ready"
    assert approved.json()["brief_approved_at"] is not None

    done = client.post(f"/work-items/{ticket['id']}/move", json={"status": "done"})
    assert done.status_code == 400


def test_move_to_backlog_pauses_active_workflow_and_preserves_resume_checkpoint(
    client: TestClient,
) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"])
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: pause safely"})
    client.post(f"/work-items/{ticket['id']}/approve-brief")

    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.status = WorkItemStatus.IN_DEVELOPMENT
        item.workflow_thread_id = "work-item-test-thread"
        item.current_agent_status = "Develop · running"
        db.add(
            AgentRun(
                work_item_id=item.id,
                agent_type=AgentType.CLAUDE,
                status=AgentRunStatus.RUNNING,
            )
        )
        db.commit()

    moved = client.post(f"/work-items/{ticket['id']}/move", json={"status": "backlog"})

    assert moved.status_code == 200, moved.text
    payload = moved.json()
    assert payload["status"] == "backlog"
    assert payload["current_agent_status"] == "Paused · resume available"
    assert payload["can_resume_workflow"] is True
    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        assert item.workflow_thread_id == "work-item-test-thread"
        run = db.query(AgentRun).filter(AgentRun.work_item_id == item.id).one()
        assert run.status == AgentRunStatus.CANCELLED


def test_resume_workflow_requires_existing_checkpoint(client: TestClient) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"])
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: resume"})
    client.post(f"/work-items/{ticket['id']}/approve-brief")

    response = client.post(f"/work-items/{ticket['id']}/resume-workflow")

    assert response.status_code == 400


def test_resume_workflow_rejects_pending_human_input(client: TestClient) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"])
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: answer first"})
    client.post(f"/work-items/{ticket['id']}/approve-brief")
    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.status = WorkItemStatus.BLOCKED
        item.workflow_thread_id = "work-item-test-thread"
        db.add(
            WorkflowInterrupt(
                work_item_id=item.id,
                workflow_thread_id=item.workflow_thread_id,
                langgraph_interrupt_id="interrupt-1",
                interrupt_type="questions",
                status=WorkflowInterruptStatus.PENDING,
                payload_json={"questions": ["Which option?"]},
            )
        )
        db.commit()

    response = client.post(f"/work-items/{ticket['id']}/resume-workflow")

    assert response.status_code == 400
    assert "Answer pending questions" in response.text


def test_resume_workflow_queues_checkpoint_continuation(
    client: TestClient, monkeypatch
) -> None:
    calls: list[int] = []

    def fake_continue_workflow(work_item_id: int) -> None:
        calls.append(work_item_id)

    monkeypatch.setattr("app.main.continue_workflow", fake_continue_workflow)
    project = create_project(client)
    ticket = create_ticket(client, project["id"])
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: continue"})
    client.post(f"/work-items/{ticket['id']}/approve-brief")
    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.status = WorkItemStatus.BLOCKED
        item.workflow_thread_id = "work-item-test-thread"
        item.current_agent_status = "Interrupted · resume available"
        db.commit()

    response = client.post(f"/work-items/{ticket['id']}/resume-workflow")

    assert response.status_code == 200, response.text
    assert response.json()["work_item"]["status"] == "in_development"
    assert calls == [ticket["id"]]


def test_execute_workflow_sanitizes_planning_failure_summary(client: TestClient, monkeypatch) -> None:
    def fake_stream_workflow(work_item_id: int, workflow_input: object) -> None:
        raise WorkflowError(
            "Claude planning did not return parseable JSON\n"
            "<system-reminder>internal control-plane text</system-reminder>\n"
            "raw stdout should stay out of the ticket summary"
        )

    monkeypatch.setattr("app.workflow._stream_workflow", fake_stream_workflow)
    project = create_project(client)
    ticket = create_ticket(client, project["id"])
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: fail cleanly"})
    client.post(f"/work-items/{ticket['id']}/approve-brief")

    execute_workflow(ticket["id"])

    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        failure_event = (
            db.query(AgentEvent)
            .filter(AgentEvent.work_item_id == item.id, AgentEvent.event_type == "failed")
            .one()
        )

        assert item.status == WorkItemStatus.BLOCKED
        assert item.latest_event_summary == "Planning failed: Claude did not return a structured plan."
        assert failure_event.message == item.latest_event_summary
        visible_text = " ".join(
            [item.latest_event_summary or "", item.current_agent_status or "", failure_event.message]
        )
        assert "system-reminder" not in visible_text
        assert "internal control-plane text" not in visible_text
        assert "raw stdout" not in visible_text


def test_work_item_read_sanitizes_persisted_internal_reminders(client: TestClient) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"])
    leaked_summary = (
        "Planning failed: Claude did not return a structured plan."
        "<system-reminder>internal plan-mode text</system-reminder>"
    )

    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.status = WorkItemStatus.BLOCKED
        item.latest_event_summary = leaked_summary
        item.current_agent_status = f"Development · blocked: {leaked_summary}"
        db.commit()

    response = client.get(f"/work-items/{ticket['id']}")

    assert response.status_code == 200, response.text
    payload = response.json()
    visible_text = f"{payload['latest_event_summary']} {payload['current_agent_status']}"
    assert payload["latest_event_summary"] == "Planning failed: Claude did not return a structured plan."
    assert "system-reminder" not in visible_text
    assert "internal plan-mode text" not in visible_text


def test_event_reads_sanitize_persisted_internal_reminders(client: TestClient) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"])

    with SessionLocal() as db:
        db.add(
            AgentEvent(
                work_item_id=ticket["id"],
                event_type="graph_node_output",
                severity=EventSeverity.ERROR,
                message="Planning failed.<system-reminder>hidden event text</system-reminder>",
                payload_json={
                    "node_id": "claude_plan",
                    "status": "output",
                    "chunk": "visible chunk<system-reminder>hidden chunk text</system-reminder>",
                },
            )
        )
        db.commit()

    response = client.get(f"/work-items/{ticket['id']}/events?include_debug=true")

    assert response.status_code == 200, response.text
    assert "system-reminder" not in response.text
    assert "hidden event text" not in response.text
    assert "hidden chunk text" not in response.text
    payload = response.json()
    leaked_event = next(event for event in payload if event["event_type"] == "graph_node_output")
    assert leaked_event["message"] == "Planning failed."
    assert leaked_event["payload_json"]["chunk"] == "visible chunk"


def test_startup_recovery_marks_stale_runs_resumable(client: TestClient) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"])
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: recover"})
    client.post(f"/work-items/{ticket['id']}/approve-brief")
    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.status = WorkItemStatus.IN_DEVELOPMENT
        item.workflow_thread_id = "work-item-test-thread"
        db.add(
            AgentRun(
                work_item_id=item.id,
                agent_type=AgentType.CLAUDE,
                status=AgentRunStatus.RUNNING,
            )
        )
        db.commit()
        recover_interrupted_workflows(db)

    refreshed = client.get(f"/work-items/{ticket['id']}")

    assert refreshed.status_code == 200
    payload = refreshed.json()
    assert payload["status"] == "blocked"
    assert payload["current_agent_status"] == "Interrupted · resume available"
    assert payload["can_resume_workflow"] is True
    with SessionLocal() as db:
        run = db.query(AgentRun).filter(AgentRun.work_item_id == ticket["id"]).one()
        assert run.status == AgentRunStatus.CANCELLED


def test_cancel_agent_run_terminates_tracked_process(client: TestClient) -> None:
    process = subprocess.Popen(
        ["python", "-c", "import time; time.sleep(30)"],
        start_new_session=True,
    )
    try:
        project = create_project(client)
        ticket = create_ticket(client, project["id"])
        with SessionLocal() as db:
            db.add(
                AgentRun(
                    work_item_id=ticket["id"],
                    agent_type=AgentType.CLAUDE,
                    status=AgentRunStatus.RUNNING,
                    process_pid=process.pid,
                )
            )
            db.commit()
            run_id = db.query(AgentRun.id).filter(AgentRun.work_item_id == ticket["id"]).scalar()

        response = client.post(f"/agent-runs/{run_id}/cancel")

        assert response.status_code == 200, response.text
        assert response.json()["status"] == "cancelled"
        process.wait(timeout=5)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)


def test_cancel_agent_run_marks_checkpointed_ticket_resumable(client: TestClient) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"])
    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.status = WorkItemStatus.IN_DEVELOPMENT
        item.workflow_thread_id = "work-item-test-thread"
        db.add(
            AgentRun(
                work_item_id=ticket["id"],
                agent_type=AgentType.CLAUDE,
                status=AgentRunStatus.RUNNING,
            )
        )
        db.commit()
        run_id = db.query(AgentRun.id).filter(AgentRun.work_item_id == ticket["id"]).scalar()

    response = client.post(f"/agent-runs/{run_id}/cancel")
    refreshed = client.get(f"/work-items/{ticket['id']}")

    assert response.status_code == 200, response.text
    assert refreshed.status_code == 200
    payload = refreshed.json()
    assert payload["status"] == "blocked"
    assert payload["current_agent_status"] == "Cancelled · resume available"
    assert payload["can_resume_workflow"] is True


def test_comments_and_events_are_persisted(client: TestClient) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"])

    comment = client.post(f"/work-items/{ticket['id']}/comments", json={"body": "Please keep this flat."})
    assert comment.status_code == 201
    assert comment.json()["author_type"] == "human"

    comments = client.get(f"/work-items/{ticket['id']}/comments")
    assert comments.status_code == 200
    assert [item["body"] for item in comments.json()] == ["Please keep this flat."]

    events = client.get(f"/work-items/{ticket['id']}/events")
    assert events.status_code == 200
    assert events.json()[-1]["message"] == "Ticket created"

    refreshed = client.get(f"/work-items/{ticket['id']}")
    assert refreshed.json()["latest_event_summary"] == "Ticket created"
    assert refreshed.json()["comment_count"] == 1


def test_event_list_hides_low_level_claude_spam_by_default(client: TestClient) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"])
    with SessionLocal() as db:
        db.add_all(
            [
                AgentEvent(
                    work_item_id=ticket["id"],
                    event_type="graph_node_output",
                    severity=EventSeverity.INFO,
                    message="Claude hook event: hook_started",
                    payload_json={"node_id": "claude_development", "status": "output"},
                ),
                AgentEvent(
                    work_item_id=ticket["id"],
                    event_type="graph_node_output",
                    severity=EventSeverity.INFO,
                    message="Claude used Read",
                    payload_json={"node_id": "claude_development", "status": "output"},
                ),
                AgentEvent(
                    work_item_id=ticket["id"],
                    event_type="graph_node_output",
                    severity=EventSeverity.INFO,
                    message='Claude completed: {"summary":"done"}',
                    payload_json={"node_id": "claude_development", "status": "output"},
                ),
            ]
        )
        db.commit()

    default_events = client.get(f"/work-items/{ticket['id']}/events").json()
    debug_events = client.get(f"/work-items/{ticket['id']}/events?include_debug=true").json()

    assert "Claude hook event: hook_started" not in [event["message"] for event in default_events]
    assert "Claude used Read" not in [event["message"] for event in default_events]
    assert 'Claude completed: {"summary":"done"}' in [event["message"] for event in default_events]
    assert "Claude hook event: hook_started" in [event["message"] for event in debug_events]


def test_event_list_hides_raw_agent_output_chunks_by_default(client: TestClient) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"])
    with SessionLocal() as db:
        db.add_all(
            [
                AgentEvent(
                    work_item_id=ticket["id"],
                    event_type="graph_node_output",
                    severity=EventSeverity.INFO,
                    message='{"type":"system","subtype":"hook_response","hook_event":"PostToolUse"}',
                    payload_json={
                        "node_id": "claude_development",
                        "status": "output",
                        "chunk": '{"type":"system","subtype":"hook_response","hook_event":"PostToolUse"}\n',
                        "streams": ["stdout"],
                    },
                ),
                AgentEvent(
                    work_item_id=ticket["id"],
                    event_type="graph_node_output",
                    severity=EventSeverity.INFO,
                    message="exec /bin/zsh -lc sed -n '1,20p' app/class-media.php",
                    payload_json={
                        "node_id": "agent_review",
                        "status": "output",
                        "chunk": "exec /bin/zsh -lc sed -n '1,20p' app/class-media.php\nraw snippet",
                        "streams": ["stdout"],
                    },
                ),
                AgentEvent(
                    work_item_id=ticket["id"],
                    event_type="graph_node_output",
                    severity=EventSeverity.INFO,
                    message="Claude completed implementation summary",
                    payload_json={
                        "node_id": "claude_development",
                        "status": "output",
                        "result": '{"summary":"done"}',
                        "streams": ["stdout"],
                    },
                ),
            ]
        )
        db.commit()

    default_response = client.get(f"/work-items/{ticket['id']}/events")
    debug_response = client.get(f"/work-items/{ticket['id']}/events?include_debug=true")

    assert default_response.status_code == 200, default_response.text
    assert debug_response.status_code == 200, debug_response.text
    assert "hook_response" not in default_response.text
    assert "/bin/zsh" not in default_response.text
    assert "raw snippet" not in default_response.text
    assert "Claude completed implementation summary" in default_response.text
    assert "hook_response" in debug_response.text
    assert "/bin/zsh" in debug_response.text


def test_project_event_stream_hides_low_level_claude_spam_by_default(client: TestClient) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"])
    with SessionLocal() as db:
        db.add(
            AgentEvent(
                work_item_id=ticket["id"],
                event_type="graph_node_output",
                severity=EventSeverity.INFO,
                message="Claude hook event: hook_started",
                payload_json={"node_id": "claude_development", "status": "output"},
            )
        )
        db.add(
            AgentEvent(
                work_item_id=ticket["id"],
                event_type="graph_node_completed",
                severity=EventSeverity.SUCCESS,
                message="Implementation complete",
                payload_json={"node_id": "claude_development", "status": "success"},
            )
        )
        db.commit()

    response = client.get(
        f"/projects/{project['id']}/events/stream?once=true",
        headers={"Last-Event-ID": "0"},
    )

    assert response.status_code == 200
    assert "Claude hook event" not in response.text
    assert "Implementation complete" in response.text


def test_project_event_stream_replays_events_after_last_event_id(client: TestClient) -> None:
    project = create_project(client)
    create_ticket(client, project["id"])

    response = client.get(
        f"/projects/{project['id']}/events/stream?once=true",
        headers={"Last-Event-ID": "0"},
    )

    assert response.status_code == 200
    payload = response.text
    assert "event: agent_event" in payload
    assert "Ticket created" in payload


def test_work_item_event_stream_replays_events_after_last_event_id(client: TestClient) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"])

    with SessionLocal() as db:
        first_event_id = db.query(AgentEvent.id).filter(AgentEvent.work_item_id == ticket["id"]).scalar()
        create_event(db, ticket["id"], "manual_update", "Second event")

    response = client.get(
        f"/work-items/{ticket['id']}/events/stream?once=true",
        headers={"Last-Event-ID": str(first_event_id)},
    )

    assert response.status_code == 200
    payload = response.text
    assert "event: agent_event" in payload
    assert "Second event" in payload
    assert "Ticket created" not in payload


def test_workflow_metrics_summarize_runs_and_events(client: TestClient) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"])

    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        started_at = item.created_at
        db.add_all(
            [
                AgentRun(
                    work_item_id=item.id,
                    agent_type=AgentType.CLAUDE,
                    status=AgentRunStatus.COMPLETED,
                    started_at=started_at,
                    completed_at=started_at + timedelta(seconds=3),
                ),
                AgentRun(
                    work_item_id=item.id,
                    agent_type=AgentType.CODEX,
                    status=AgentRunStatus.COMPLETED,
                    started_at=started_at + timedelta(seconds=4),
                    completed_at=started_at + timedelta(seconds=9),
                ),
                AgentEvent(
                    work_item_id=item.id,
                    event_type="graph_node_output",
                    severity=EventSeverity.INFO,
                    message="raw output",
                    payload_json={"node_id": "agent_review", "status": "output"},
                ),
                AgentEvent(
                    work_item_id=item.id,
                    event_type="agent_review_started",
                    severity=EventSeverity.INFO,
                    message="Review started",
                ),
            ]
        )
        db.commit()

    response = client.get(f"/work-items/{ticket['id']}/workflow-metrics")

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["work_item_id"] == ticket["id"]
    assert payload["agent_run_count"] == 2
    assert payload["agent_runtime_seconds"] == 8
    assert payload["agent_runtime_seconds_by_type"] == {"claude": 3, "codex": 5, "system": 0}
    assert payload["event_count"] == 3
    assert payload["raw_output_event_count"] == 1


def test_human_approval_is_required_for_done(client: TestClient) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"])

    patch_done = client.patch(f"/work-items/{ticket['id']}", json={"status": "done"})
    assert patch_done.status_code == 400

    approve_too_early = client.post(f"/work-items/{ticket['id']}/approve-done", json={"comment": "ok"})
    assert approve_too_early.status_code == 400

    moved = client.patch(f"/work-items/{ticket['id']}", json={"status": "human_review"})
    assert moved.status_code == 200

    approved = client.post(f"/work-items/{ticket['id']}/approve-done", json={"comment": "Accepted"})
    assert approved.status_code == 200
    assert approved.json()["status"] == "done"


def test_reject_clears_workflow_thread_before_revision(
    client: TestClient, monkeypatch
) -> None:
    calls: list[int] = []

    def fake_execute_workflow(work_item_id: int) -> None:
        calls.append(work_item_id)

    monkeypatch.setattr("app.main.execute_workflow", fake_execute_workflow)
    project = create_project(client)
    ticket = create_ticket(client, project["id"])
    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.status = WorkItemStatus.HUMAN_REVIEW
        item.workflow_thread_id = "completed-thread"
        db.commit()

    response = client.post(f"/work-items/{ticket['id']}/reject", json={"comment": "Needs revision"})

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "in_development"
    assert calls == [ticket["id"]]
    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        assert item.workflow_thread_id is None
        comment = db.query(TicketComment).filter(TicketComment.work_item_id == item.id).one()
        assert comment.body == "Needs revision"
        decision = db.query(AgentDecision).filter(AgentDecision.work_item_id == item.id).one()
        assert decision.decision_type == DecisionType.HUMAN_OVERRIDE
        assert decision.blocking is True
        assert decision.rationale == "Needs revision"


def test_reject_invalid_project_id(client: TestClient) -> None:
    response = client.post("/projects/999/work-items", json={"title": "No project"})
    assert response.status_code == 404


def test_workflow_emits_graph_execution_events(client: TestClient, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("AGENTIC_FAKE_AGENTS", "1")
    monkeypatch.setenv("HOME", str(tmp_path))
    repo_path = tmp_path / "repo"
    init_git_repo(repo_path)

    project = create_project(
        client,
        repo_path=str(repo_path),
        base_branch="main",
    )
    ticket = create_ticket(client, project["id"], title="Stream graph execution")
    saved = client.patch(
        f"/work-items/{ticket['id']}",
        json={"execution_brief": "Goal: prove graph feedback events are emitted."},
    )
    assert saved.status_code == 200
    approved = client.post(f"/work-items/{ticket['id']}/approve-brief")
    assert approved.status_code == 200

    started = client.post(f"/work-items/{ticket['id']}/start-implementation")

    assert started.status_code == 200, started.text
    events = client.get(f"/work-items/{ticket['id']}/events").json()
    graph_events = [event for event in events if event["event_type"].startswith("graph_node_")]
    node_ids = {event["payload_json"]["node_id"] for event in graph_events}
    assert "cto_decision" in node_ids
    assert "guardrails" in node_ids
    assert "prepare_worktree" in node_ids
    assert "claude_plan" in node_ids
    assert "codex_plan_review" in node_ids
    assert "claude_development" in node_ids
    assert "collect_file_changes" in node_ids
    assert "run_tests" not in node_ids
    assert "agent_review" in node_ids
    assert "human_review" in node_ids
    assert any(event["event_type"] == "graph_node_output" for event in graph_events)
    assert client.get(f"/work-items/{ticket['id']}").json()["status"] == "human_review"


def test_claude_plan_without_json_fails_instead_of_empty_default(
    client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("USE_ECC_PLAN_COMMAND", "0")

    def fake_run_agent_command(*args, **kwargs) -> StreamedProcessResult:
        return StreamedProcessResult(
            returncode=0,
            stdout="Plan written to /tmp/plan.md, but no JSON was emitted.",
            stderr="",
            structured_output=None,
        )

    monkeypatch.setattr("app.workflow._run_agent_command", fake_run_agent_command)
    project = create_project(client)
    ticket = create_ticket(client, project["id"], title="Needs real plan")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: plan safely."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")

    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = str(tmp_path)
        db.commit()

        with pytest.raises(WorkflowError, match="parseable JSON"):
            run_claude_plan(db, item)

        run = db.query(AgentRun).filter(AgentRun.work_item_id == item.id).one()
        assert run.status == AgentRunStatus.FAILED


def test_claude_plan_with_no_steps_or_questions_fails(
    client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("USE_ECC_PLAN_COMMAND", "0")

    def fake_run_agent_command(*args, **kwargs) -> StreamedProcessResult:
        return StreamedProcessResult(
            returncode=0,
            stdout='{"summary":"empty","steps":[],"questions_for_user":[]}',
            stderr="",
            structured_output=None,
        )

    monkeypatch.setattr("app.workflow._run_agent_command", fake_run_agent_command)
    project = create_project(client)
    ticket = create_ticket(client, project["id"], title="Needs actionable plan")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: plan safely."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")

    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = str(tmp_path)
        db.commit()

        with pytest.raises(WorkflowError, match="actionable"):
            run_claude_plan(db, item)

        run = db.query(AgentRun).filter(AgentRun.work_item_id == item.id).one()
        assert run.status == AgentRunStatus.FAILED


def test_claude_plan_emits_structured_trace_artifact(
    client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    plan_payload = {
        "summary": "Fix bulk full-remove so one bad image does not stop the batch.",
        "steps": ["Mark failed image skipped", "Continue with the next attachment"],
        "files_likely_touched": ["app/class-media.php", "app/modules/class-full-offload.php"],
        "risks": ["Skipping transient API failures could hide recoverable errors"],
        "test_plan": ["Run PHP lint", "Manually verify bulk full-remove"],
        "questions_for_user": [],
    }

    def fake_run_agent_command(*args, **kwargs) -> StreamedProcessResult:
        request = args[2]
        assert request.emit_output_events is False
        return StreamedProcessResult(
            returncode=0,
            stdout='{"type":"system","subtype":"hook_started"}\n',
            stderr="",
            structured_output=json.dumps(plan_payload),
        )

    monkeypatch.setenv("USE_ECC_PLAN_COMMAND", "0")
    monkeypatch.setattr("app.workflow._run_agent_command", fake_run_agent_command)
    project = create_project(client)
    ticket = create_ticket(client, project["id"], title="Readable plan")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: plan visibly."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")

    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = str(tmp_path)
        db.commit()

        plan = run_claude_plan(db, item)
        events = (
            db.query(AgentEvent)
            .filter(AgentEvent.work_item_id == item.id, AgentEvent.event_type == "graph_node_output")
            .all()
        )

    artifact_events = [event for event in events if (event.payload_json or {}).get("artifact_type") == "plan"]
    assert plan["summary"] == plan_payload["summary"]
    assert len(artifact_events) == 1
    payload = artifact_events[0].payload_json or {}
    assert payload["display"] == "artifact"
    assert payload["artifact"]["summary"] == plan_payload["summary"]
    assert "Summary" in payload["chunk"]
    assert "app/class-media.php" in payload["chunk"]
    assert "hook_started" not in "".join(str((event.payload_json or {}).get("chunk", "")) for event in events)


def test_claude_plan_retry_does_not_emit_system_reminder_output(
    client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    attempts = 0
    plan_payload = {
        "summary": "Readable fallback plan.",
        "steps": ["Implement the fix"],
        "questions_for_user": [],
    }

    def fake_run_agent_command(*args, **kwargs) -> StreamedProcessResult:
        nonlocal attempts
        request = args[2]
        assert request.emit_output_events is False
        attempts += 1
        if attempts == 1:
            return StreamedProcessResult(
                returncode=0,
                stdout="No JSON emitted.<system-reminder>Plan mode active</system-reminder>",
                stderr="",
            )
        return StreamedProcessResult(returncode=0, stdout=json.dumps(plan_payload), stderr="")

    monkeypatch.setenv("USE_ECC_PLAN_COMMAND", "1")
    monkeypatch.setattr("app.workflow._run_agent_command", fake_run_agent_command)
    project = create_project(client)
    ticket = create_ticket(client, project["id"], title="Fallback without reminder")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: plan visibly."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")

    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = str(tmp_path)
        db.commit()

        run_claude_plan(db, item)
        output_events = (
            db.query(AgentEvent)
            .filter(AgentEvent.work_item_id == item.id, AgentEvent.event_type == "graph_node_output")
            .all()
        )
        started_events = (
            db.query(AgentEvent)
            .filter(AgentEvent.work_item_id == item.id, AgentEvent.event_type == "graph_node_started")
            .all()
        )

    output_text = "".join(str((event.payload_json or {}).get("chunk", "")) for event in output_events)
    assert attempts == 2
    assert "system-reminder" not in output_text
    assert "ECC slash plan did not return JSON" not in output_text
    assert any("Retrying plan" in event.message for event in started_events)


def test_codex_plan_review_emits_structured_trace_artifact(
    client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    review_payload = {
        "verdict": "revise",
        "summary": "The plan misses the bulk-loop invariant.",
        "risks": ["The same failed attachment may be selected repeatedly"],
        "recommendations": ["Persist a full-remove skip marker", "Exclude skipped items from the query"],
        "questions_for_user": [],
    }

    def fake_run_agent_command(*args, **kwargs) -> StreamedProcessResult:
        request = args[2]
        assert request.emit_output_events is False
        return StreamedProcessResult(
            returncode=0,
            stdout=f"exec raw snippet\n{json.dumps(review_payload)}\n",
            stderr="",
        )

    monkeypatch.setattr("app.workflow._run_agent_command", fake_run_agent_command)
    project = create_project(client)
    ticket = create_ticket(client, project["id"], title="Readable plan review")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: review visibly."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")

    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = str(tmp_path)
        db.commit()

        review = run_codex_plan_review(
            db,
            item,
            {"summary": "Plan", "steps": ["Implement"], "questions_for_user": []},
        )
        events = (
            db.query(AgentEvent)
            .filter(AgentEvent.work_item_id == item.id, AgentEvent.event_type == "graph_node_output")
            .all()
        )

    artifact_events = [event for event in events if (event.payload_json or {}).get("artifact_type") == "plan_review"]
    assert review["verdict"] == "revise"
    assert len(artifact_events) == 1
    payload = artifact_events[0].payload_json or {}
    assert payload["artifact"]["verdict"] == "revise"
    assert "Verdict: revise" in payload["chunk"]
    assert "Persist a full-remove skip marker" in payload["chunk"]
    assert "exec raw snippet" not in "".join(str((event.payload_json or {}).get("chunk", "")) for event in events)


def test_guardrails_route_empty_plan_back_to_planning(client: TestClient, tmp_path: Path) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"], title="Reject empty plan")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: plan safely."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")
    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = str(tmp_path)
        db.commit()

    state = {
        "work_item_id": ticket["id"],
        "step_count": 1,
        "action": "develop",
        "worktree_ready": True,
        "plan": {"summary": "empty", "steps": [], "questions_for_user": []},
        "plan_review": {"verdict": "ok", "summary": "ok"},
    }

    routed = run_guardrails_for_test(state)

    assert routed["guarded_action"] == "plan"
    assert "actionable plan" in routed["guardrail_reason"]


def test_guardrails_route_revise_plan_review_back_to_planning(
    client: TestClient, tmp_path: Path
) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"], title="Revise plan")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: plan safely."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")
    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = str(tmp_path)
        db.commit()

    state = {
        "work_item_id": ticket["id"],
        "step_count": 1,
        "action": "develop",
        "worktree_ready": True,
        "plan": {"summary": "plan", "steps": ["Implement the fix"], "questions_for_user": []},
        "plan_review": {
            "verdict": "revise",
            "summary": "Plan is too thin",
            "recommendations": ["Identify the target file first"],
        },
    }

    routed = run_guardrails_for_test(state)

    assert routed["guarded_action"] == "plan"
    assert "revision" in routed["guardrail_reason"]


def test_guardrails_advance_after_plan_revision_cap_with_actionable_revised_plan(
    client: TestClient, tmp_path: Path
) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"], title="Stop plan loop")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: plan once."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")
    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = str(tmp_path)
        db.commit()

    state = {
        "work_item_id": ticket["id"],
        "step_count": 1,
        "action": "plan",
        "worktree_ready": True,
        "plan_revision_count": 1,
        "plan": {"summary": "plan", "steps": ["Implement the fix"], "questions_for_user": []},
        "plan_review": {
            "verdict": "revise",
            "summary": "Still too broad",
            "recommendations": ["Narrow the scope"],
        },
    }

    routed = run_guardrails_for_test(state)

    assert routed["guarded_action"] == "develop"
    assert "plan revision limit" in routed["guardrail_reason"]
    assert "Codex review concerns" in routed["guardrail_reason"]


def test_plan_node_increments_plan_revision_count(client: TestClient, monkeypatch) -> None:
    def fake_run_claude_plan(*args):
        return {"summary": "revised", "steps": ["Implement the fix"], "questions_for_user": []}

    monkeypatch.setattr("app.workflow.run_claude_plan", fake_run_claude_plan)
    project = create_project(client)
    ticket = create_ticket(client, project["id"], title="Count plan revision")

    updated = run_plan_for_test(
        {
            "work_item_id": ticket["id"],
            "plan_revision_count": 0,
            "plan": {"summary": "old", "steps": ["Do too much"], "questions_for_user": []},
            "plan_review": {"verdict": "revise", "summary": "Revise scope"},
        }
    )

    assert updated["plan_revision_count"] == 1


def test_guardrails_block_nonactionable_plan_after_revision_cap(
    client: TestClient, tmp_path: Path
) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"], title="Stop bad plan")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: plan once."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")
    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = str(tmp_path)
        db.commit()

    state = {
        "work_item_id": ticket["id"],
        "step_count": 1,
        "action": "plan",
        "worktree_ready": True,
        "plan_revision_count": 1,
        "plan": {"summary": "still empty", "steps": [], "questions_for_user": []},
        "plan_review": {
            "verdict": "revise",
            "summary": "Plan is still not actionable",
        },
    }

    routed = run_guardrails_for_test(state)

    assert routed["guarded_action"] == "block"
    assert "not actionable" in routed["guardrail_reason"]


def test_guardrails_collects_files_after_capped_plan_revise_development(
    client: TestClient, tmp_path: Path
) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"], title="Collect after capped plan")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: build once."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")
    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = str(tmp_path)
        db.commit()

    state = {
        "work_item_id": ticket["id"],
        "step_count": 1,
        "action": "collect_files",
        "worktree_ready": True,
        "plan_revision_count": 1,
        "plan": {"summary": "plan", "steps": ["Implement the fix"], "questions_for_user": []},
        "plan_review": {
            "verdict": "revise",
            "summary": "Remaining concerns should be passed into development.",
        },
        "developed": True,
        "files_collected": False,
    }

    routed = run_guardrails_for_test(state)

    assert routed["guarded_action"] == "collect_files"
    assert "changed files" in routed["guardrail_reason"]


def test_guardrails_routes_repeated_develop_after_development_to_collect_files(
    client: TestClient, tmp_path: Path
) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"], title="No second develop")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: build once."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")
    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = str(tmp_path)
        db.commit()

    state = {
        "work_item_id": ticket["id"],
        "step_count": 1,
        "action": "develop",
        "worktree_ready": True,
        "plan": {"summary": "plan", "steps": ["Implement the fix"], "questions_for_user": []},
        "plan_review": {"verdict": "ok", "summary": "Plan is actionable"},
        "developed": True,
        "files_collected": False,
    }

    routed = run_guardrails_for_test(state)

    assert routed["guarded_action"] == "collect_files"
    assert "already complete" in routed["guardrail_reason"]


def test_guardrails_allow_development_after_ok_plan_review(
    client: TestClient, tmp_path: Path
) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"], title="Approved plan")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: plan safely."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")
    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = str(tmp_path)
        db.commit()

    state = {
        "work_item_id": ticket["id"],
        "step_count": 1,
        "action": "develop",
        "worktree_ready": True,
        "plan": {"summary": "plan", "steps": ["Implement the fix"], "questions_for_user": []},
        "plan_review": {"verdict": "ok", "summary": "Plan is actionable"},
    }

    routed = run_guardrails_for_test(state)

    assert routed["guarded_action"] == "develop"


def test_guardrails_route_repeated_collect_files_to_review(
    client: TestClient, tmp_path: Path
) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"], title="Stop collect loop")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: review safely."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")
    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = str(tmp_path)
        db.commit()

    state = {
        "work_item_id": ticket["id"],
        "step_count": 1,
        "action": "collect_files",
        "worktree_ready": True,
        "plan": {"summary": "plan", "steps": ["Implement the fix"], "questions_for_user": []},
        "plan_review": {"verdict": "ok", "summary": "Plan is actionable"},
        "developed": True,
        "files_collected": True,
    }

    routed = run_guardrails_for_test(state)

    assert routed["guarded_action"] == "review"
    assert "already collected" in routed["guardrail_reason"]


def test_guardrails_route_review_to_collect_files_before_review(
    client: TestClient, tmp_path: Path
) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"], title="Collect before review")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: review safely."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")
    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = str(tmp_path)
        db.commit()

    state = {
        "work_item_id": ticket["id"],
        "step_count": 1,
        "action": "review",
        "worktree_ready": True,
        "plan": {"summary": "plan", "steps": ["Implement the fix"], "questions_for_user": []},
        "plan_review": {"verdict": "ok", "summary": "Plan is actionable"},
        "developed": True,
        "files_collected": False,
    }

    routed = run_guardrails_for_test(state)

    assert routed["guarded_action"] == "collect_files"
    assert "changed files" in routed["guardrail_reason"]


def test_guardrails_route_human_review_without_agent_review_to_review(
    client: TestClient, tmp_path: Path
) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"], title="Review before human")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: review safely."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")
    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = str(tmp_path)
        db.commit()

    state = {
        "work_item_id": ticket["id"],
        "step_count": 1,
        "action": "human_review",
        "worktree_ready": True,
        "plan": {"summary": "plan", "steps": ["Implement the fix"], "questions_for_user": []},
        "plan_review": {"verdict": "ok", "summary": "Plan is actionable"},
        "developed": True,
        "files_collected": True,
    }

    routed = run_guardrails_for_test(state)

    assert routed["guarded_action"] == "review"
    assert "agent review" in routed["guardrail_reason"]


def test_guardrails_route_low_nonblocking_findings_to_human_review(
    client: TestClient, tmp_path: Path
) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"], title="Advisory review")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: review efficiently."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")
    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = str(tmp_path)
        item.review_round = 0
        db.commit()

    state = {
        "work_item_id": ticket["id"],
        "step_count": 1,
        "action": "human_review",
        "worktree_ready": True,
        "plan": {"summary": "plan", "steps": ["Implement the fix"], "questions_for_user": []},
        "plan_review": {"verdict": "ok", "summary": "Plan is actionable"},
        "developed": True,
        "files_collected": True,
        "review": {
            "verdict": "pass",
            "summary": "Review found only advisory feedback.",
            "findings": [
                {
                    "title": "No automated coverage for edge path",
                    "description": "Coverage would be useful, but this should not spend another agent pass.",
                    "severity": "low",
                    "blocking": False,
                }
            ],
        },
    }

    routed = run_guardrails_for_test(state)

    assert routed["guarded_action"] == "human_review"


def test_guardrails_route_first_review_findings_to_review_response(
    client: TestClient, tmp_path: Path
) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"], title="Respond to review")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: review safely."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")
    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = str(tmp_path)
        item.review_round = 0
        db.commit()

    state = {
        "work_item_id": ticket["id"],
        "step_count": 1,
        "action": "human_review",
        "worktree_ready": True,
        "plan": {"summary": "plan", "steps": ["Implement the fix"], "questions_for_user": []},
        "plan_review": {"verdict": "ok", "summary": "Plan is actionable"},
        "developed": True,
        "files_collected": True,
        "review": {
            "verdict": "pass",
            "summary": "Review found follow-up feedback.",
            "findings": [
                {
                    "title": "Questionable edge case",
                    "description": "Consider a safer production path.",
                    "severity": "medium",
                    "blocking": False,
                }
            ],
        },
    }

    routed = run_guardrails_for_test(state)

    assert routed["guarded_action"] == "review_response"
    assert "review feedback" in routed["guardrail_reason"]


def test_guardrails_allow_second_review_with_nonblocking_findings_to_human_review(
    client: TestClient, tmp_path: Path
) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"], title="Second review decision")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: review safely."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")
    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = str(tmp_path)
        item.review_round = 1
        db.commit()

    state = {
        "work_item_id": ticket["id"],
        "step_count": 1,
        "action": "human_review",
        "worktree_ready": True,
        "plan": {"summary": "plan", "steps": ["Implement the fix"], "questions_for_user": []},
        "plan_review": {"verdict": "ok", "summary": "Plan is actionable"},
        "developed": True,
        "files_collected": True,
        "review": {
            "verdict": "pass",
            "summary": "Reviewer accepts the response with advisory notes.",
            "findings": [
                {"title": "Document manual test", "severity": "low", "blocking": False}
            ],
        },
    }

    routed = run_guardrails_for_test(state)

    assert routed["guarded_action"] == "human_review"


def test_guardrails_allow_second_review_response_before_cap(
    client: TestClient, tmp_path: Path
) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"], title="Second response allowed")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: review safely."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")
    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = str(tmp_path)
        item.review_round = 1
        db.commit()

    state = {
        "work_item_id": ticket["id"],
        "step_count": 1,
        "action": "review_response",
        "worktree_ready": True,
        "plan": {"summary": "plan", "steps": ["Implement the fix"], "questions_for_user": []},
        "plan_review": {"verdict": "ok", "summary": "Plan is actionable"},
        "developed": True,
        "files_collected": True,
        "review": {
            "verdict": "fail",
            "summary": "Still unsafe.",
            "findings": [
                {"title": "Production bug remains", "severity": "high", "blocking": True}
            ],
        },
    }

    routed = run_guardrails_for_test(state)

    assert routed["guarded_action"] == "review_response"


def test_guardrails_block_human_review_after_two_response_rounds_if_blocking_findings_remain(
    client: TestClient, tmp_path: Path
) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"], title="Blocking second review")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: review safely."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")
    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = str(tmp_path)
        item.review_round = 2
        db.commit()

    state = {
        "work_item_id": ticket["id"],
        "step_count": 1,
        "action": "human_review",
        "worktree_ready": True,
        "plan": {"summary": "plan", "steps": ["Implement the fix"], "questions_for_user": []},
        "plan_review": {"verdict": "ok", "summary": "Plan is actionable"},
        "developed": True,
        "files_collected": True,
        "review": {
            "verdict": "fail",
            "summary": "Still unsafe.",
            "findings": [
                {"title": "Production bug remains", "severity": "high", "blocking": True}
            ],
        },
    }

    routed = run_guardrails_for_test(state)

    assert routed["guarded_action"] == "block"
    assert "blocking" in routed["guardrail_reason"]


def test_claude_review_response_prompt_can_push_back_on_review_feedback(
    client: TestClient, tmp_path: Path
) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"], title="Prompt response")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: respond well."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")

    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = str(tmp_path)
        prompt = _build_claude_prompt(
            db,
            item,
            {"summary": "plan", "steps": ["Implement the fix"], "questions_for_user": []},
            {"verdict": "ok", "summary": "Plan is actionable"},
            review_feedback={
                "findings": [
                    {
                        "title": "Avoid permanent skip on transient API failures",
                        "description": "API exceptions should stay retryable.",
                        "severity": "medium",
                        "blocking": False,
                        "suggested_fix": "Only skip deterministic safety failures.",
                    }
                ]
            },
        )

    assert "This is not a blind fix pass" in prompt
    assert "Push back" in prompt
    assert "Do not over-engineer" in prompt
    assert "existing code patterns" in prompt
    assert "Avoid permanent skip on transient API failures" in prompt


def test_codex_followup_review_prompt_includes_prior_findings_and_pushback_instruction(
    client: TestClient, tmp_path: Path
) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"], title="Review pushback")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: review well."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")

    with SessionLocal() as db:
        db.add(
            ReviewFinding(
                work_item_id=ticket["id"],
                title="Transient API failures are skipped",
                description="Permanent skip may hide outages.",
                severity=FindingSeverity.MEDIUM,
                blocking=False,
            )
        )
        db.commit()
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = str(tmp_path)
        prompt = _build_codex_prompt(db, item, "Git diff:\n...")

    assert "Prior Review Feedback To Re-check" in prompt
    assert "Transient API failures are skipped" in prompt
    assert "pushback" in prompt


def test_codex_review_supersedes_prior_open_findings(
    client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    repo_path = tmp_path / "repo"
    init_git_repo(repo_path)

    def fake_run_agent_command(*args) -> StreamedProcessResult:
        return StreamedProcessResult(
            returncode=0,
            stdout=(
                '{"verdict":"pass","summary":"Follow-up review complete",'
                '"findings":[{"title":"Manual verification remains","description":"Run staging check",'
                '"severity":"low","blocking":false}],"decisions":[]}'
            ),
            stderr="",
        )

    monkeypatch.setattr("app.workflow._run_agent_command", fake_run_agent_command)
    project = create_project(client, repo_path=str(repo_path), base_branch="main")
    ticket = create_ticket(client, project["id"], title="Supersede findings")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: review well."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")

    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = str(repo_path)
        old_finding = ReviewFinding(
            work_item_id=ticket["id"],
            title="Old medium finding",
            description="Should be superseded by the next review.",
            severity=FindingSeverity.MEDIUM,
            blocking=False,
        )
        db.add(old_finding)
        db.commit()
        old_finding_id = old_finding.id

        review = run_codex_review(db, item)

        db.refresh(old_finding)
        new_findings = (
            db.query(ReviewFinding)
            .filter(ReviewFinding.work_item_id == item.id, ReviewFinding.id != old_finding_id)
            .all()
        )

    assert review["verdict"] == "pass"
    assert old_finding.status == FindingStatus.RESOLVED
    assert [finding.title for finding in new_findings] == ["Manual verification remains"]


def test_codex_review_emits_structured_trace_artifact(
    client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    repo_path = tmp_path / "repo"
    init_git_repo(repo_path)
    review_payload = {
        "verdict": "pass",
        "summary": "Implementation satisfies the brief.",
        "findings": [
            {
                "title": "Missing focused coverage for the bulk skip path",
                "description": "Coverage would reduce regression risk.",
                "severity": "low",
                "blocking": False,
                "file_path": "tests/test-full-offload.php",
                "line_number": 48,
                "suggested_fix": "Add a focused bulk delete failure test.",
            }
        ],
        "decisions": [
            {
                "type": "assumption",
                "summary": "No blocking findings remain.",
                "rationale": None,
                "blocking": False,
            }
        ],
    }
    captured_requests: list[AgentRunRequest] = []

    def fake_run_agent_command(*args) -> StreamedProcessResult:
        request = args[2]
        captured_requests.append(request)
        return StreamedProcessResult(
            returncode=0,
            stdout=f"raw command snippet\n{json.dumps(review_payload)}\n",
            stderr="",
        )

    monkeypatch.setattr("app.workflow._run_agent_command", fake_run_agent_command)
    project = create_project(client, repo_path=str(repo_path), base_branch="main")
    ticket = create_ticket(client, project["id"], title="Readable implementation review")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: review visibly."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")

    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = str(repo_path)
        db.commit()

        review = run_codex_review(db, item)
        events = (
            db.query(AgentEvent)
            .filter(AgentEvent.work_item_id == item.id, AgentEvent.event_type == "graph_node_output")
            .all()
        )

    artifact_events = [
        event for event in events if (event.payload_json or {}).get("artifact_type") == "implementation_review"
    ]
    output_text = "".join(str((event.payload_json or {}).get("chunk", "")) for event in events)
    assert captured_requests[0].emit_output_events is False
    assert review["verdict"] == "pass"
    assert len(artifact_events) == 1
    payload = artifact_events[0].payload_json or {}
    assert payload["display"] == "artifact"
    assert payload["artifact"]["summary"] == review_payload["summary"]
    assert "Missing focused coverage" in payload["chunk"]
    assert "No blocking findings remain" in payload["chunk"]
    assert "raw command snippet" not in output_text


def test_codex_plan_review_disables_silence_watchdog(
    client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    captured_requests: list[AgentRunRequest] = []

    def fake_run_agent_command(*args) -> StreamedProcessResult:
        captured_requests.append(args[2])
        return StreamedProcessResult(
            returncode=0,
            stdout='{"verdict":"ok","summary":"ok","questions_for_user":[]}',
            stderr="",
        )

    monkeypatch.setattr("app.workflow._run_agent_command", fake_run_agent_command)
    project = create_project(client)
    ticket = create_ticket(client, project["id"], title="Codex can reason silently")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: review plan."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")

    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = str(tmp_path)
        db.commit()

        review = run_codex_plan_review(
            db,
            item,
            {"summary": "plan", "steps": ["Implement the fix"], "questions_for_user": []},
        )

    assert review["verdict"] == "ok"
    assert captured_requests[0].use_no_output_timeout is False


def test_workflow_pauses_for_plan_questions(client: TestClient, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("AGENTIC_FAKE_AGENTS", "1")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AGENTIC_FAKE_PLAN_QUESTIONS", "Which billing provider should be used?")
    repo_path = tmp_path / "repo"
    init_git_repo(repo_path)

    project = create_project(
        client,
        repo_path=str(repo_path),
        base_branch="main",
    )
    ticket = create_ticket(client, project["id"], title="Ask before building")
    client.patch(
        f"/work-items/{ticket['id']}",
        json={"execution_brief": "Goal: add billing integration."},
    )
    client.post(f"/work-items/{ticket['id']}/approve-brief")

    started = client.post(f"/work-items/{ticket['id']}/start-implementation")

    assert started.status_code == 200, started.text
    refreshed = client.get(f"/work-items/{ticket['id']}").json()
    assert refreshed["status"] == "blocked"
    assert refreshed["current_agent_status"] == "Development · waiting for your answer"
    comments = client.get(f"/work-items/{ticket['id']}/comments").json()
    assert "Which billing provider" in comments[-1]["body"]
    events = client.get(f"/work-items/{ticket['id']}/events").json()
    question_events = [
        event for event in events if event["payload_json"] and event["payload_json"].get("node_id") == "questions"
    ]
    assert question_events[-1]["event_type"] == "graph_node_started"


def test_questions_for_human_input_filters_previously_answered_questions(
    client: TestClient,
) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"], title="Ask only new questions")
    with SessionLocal() as db:
        db.add(
            WorkflowInterrupt(
                work_item_id=ticket["id"],
                workflow_thread_id="thread-1",
                langgraph_interrupt_id="interrupt-1",
                interrupt_type="questions",
                status=WorkflowInterruptStatus.ANSWERED,
                payload_json={"questions": ["  Which   billing provider should be used? "]},
                response_json={"answer": "Use Stripe."},
            )
        )
        db.commit()

        questions = _questions_for_human_input(
            {
                "questions_for_user": [
                    "Which billing provider should be used?",
                    "Which launch region should be first?",
                ]
            },
            {"questions_for_user": ["Which launch region should be first?"]},
            _answered_question_keys(db, ticket["id"]),
        )

    assert questions == ["Which launch region should be first?"]


def test_answered_fallback_review_question_is_not_reasked(client: TestClient) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"], title="Do not repeat review summary")
    with SessionLocal() as db:
        db.add(
            WorkflowInterrupt(
                work_item_id=ticket["id"],
                workflow_thread_id="thread-1",
                langgraph_interrupt_id="interrupt-1",
                interrupt_type="questions",
                status=WorkflowInterruptStatus.ANSWERED,
                payload_json={"questions": ["Codex needs clarification before implementation."]},
                response_json={"answer": "Proceed with option A."},
            )
        )
        db.commit()

        questions = _questions_for_human_input(
            {"questions_for_user": []},
            {
                "verdict": "needs_user",
                "summary": "Codex needs clarification before implementation.",
                "questions_for_user": [],
            },
            _answered_question_keys(db, ticket["id"]),
        )

    assert questions == []


def test_questions_for_human_input_strips_internal_system_reminders() -> None:
    questions = _questions_for_human_input(
        {"questions_for_user": []},
        {
            "verdict": "needs_user",
            "summary": "Codex reviewed the plan. <system-reminder>Do not show this.</system-reminder>",
            "questions_for_user": [
                "Should we proceed? <system-reminder>internal prompt text</system-reminder>",
            ],
        },
    )

    assert questions == ["Should we proceed?"]


def test_codex_plan_review_without_parseable_json_fails_instead_of_asking_user(
    client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    def fake_run_agent_command(*args) -> StreamedProcessResult:
        return StreamedProcessResult(
            returncode=0,
            stdout='{"verdict":"revise","summary":"Malformed", "questions_for_user": []',
            stderr="",
        )

    monkeypatch.setattr("app.workflow._run_agent_command", fake_run_agent_command)
    project = create_project(client)
    ticket = create_ticket(client, project["id"], title="Malformed review")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: review plan."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")

    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = str(tmp_path)
        db.commit()

        with pytest.raises(WorkflowError, match="parseable JSON"):
            run_codex_plan_review(
                db,
                item,
                {"summary": "plan", "steps": ["Implement the fix"], "questions_for_user": []},
            )

        run = db.query(AgentRun).filter(AgentRun.work_item_id == item.id).one()
        assert run.status == AgentRunStatus.FAILED


def test_plan_review_node_does_not_keep_answered_questions_pending(
    client: TestClient, monkeypatch
) -> None:
    def fake_run_codex_plan_review(*args):
        return {
            "verdict": "ok",
            "summary": "Plan is fine after the answer.",
            "questions_for_user": ["Which billing provider should be used?"],
        }

    monkeypatch.setattr("app.workflow.run_codex_plan_review", fake_run_codex_plan_review)
    project = create_project(client)
    ticket = create_ticket(client, project["id"], title="Answered review question")
    with SessionLocal() as db:
        db.add(
            WorkflowInterrupt(
                work_item_id=ticket["id"],
                workflow_thread_id="thread-1",
                langgraph_interrupt_id="interrupt-1",
                interrupt_type="questions",
                status=WorkflowInterruptStatus.ANSWERED,
                payload_json={"questions": ["Which billing provider should be used?"]},
                response_json={"answer": "Use Stripe."},
            )
        )
        db.commit()

    updated = run_plan_review_for_test(
        {
            "work_item_id": ticket["id"],
            "plan": {
                "summary": "Plan",
                "steps": ["Implement the selected billing provider"],
                "questions_for_user": ["Which billing provider should be used?"],
            },
            "questions_pending": False,
        }
    )

    assert updated["questions_pending"] is False


def test_workflow_exposes_pending_human_input_on_board_cards(
    client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("AGENTIC_FAKE_AGENTS", "1")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AGENTIC_FAKE_PLAN_QUESTIONS", "Which billing provider should be used?")
    repo_path = tmp_path / "repo"
    init_git_repo(repo_path)
    project = create_project(
        client,
        repo_path=str(repo_path),
        base_branch="main",
    )
    ticket = create_ticket(client, project["id"], title="Ask inline on board")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: ask first."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")

    started = client.post(f"/work-items/{ticket['id']}/start-implementation")

    assert started.status_code == 200, started.text
    board_ticket = client.get(f"/projects/{project['id']}/work-items").json()[0]
    assert board_ticket["status"] == "blocked"
    assert board_ticket["pending_human_input"]["type"] == "questions"
    assert board_ticket["pending_human_input"]["questions"] == [
        "Which billing provider should be used?"
    ]


def test_workflow_pauses_for_missing_project_write_permission(
    client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("AGENTIC_FAKE_AGENTS", "1")
    monkeypatch.setenv("HOME", str(tmp_path))
    repo_path = tmp_path / "repo"
    init_git_repo(repo_path)
    project = create_project(
        client,
        repo_path=str(repo_path),
        base_branch="main",
        agent_write_access_enabled=False,
    )
    ticket = create_ticket(client, project["id"], title="Needs write permission")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: edit files."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")

    started = client.post(f"/work-items/{ticket['id']}/start-implementation")

    assert started.status_code == 200, started.text
    refreshed = client.get(f"/work-items/{ticket['id']}").json()
    assert refreshed["status"] == "blocked"
    assert refreshed["current_agent_status"] == "Development · Claude needs write permission"
    assert refreshed["pending_human_input"]["type"] == "permission_request"
    assert "isolated worktree" in refreshed["pending_human_input"]["payload_json"]["message"]


def test_grant_permissions_resumes_permission_interrupt(
    client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("AGENTIC_FAKE_AGENTS", "1")
    monkeypatch.setenv("HOME", str(tmp_path))
    repo_path = tmp_path / "repo"
    init_git_repo(repo_path)
    project = create_project(
        client,
        repo_path=str(repo_path),
        base_branch="main",
        agent_write_access_enabled=False,
    )
    ticket = create_ticket(client, project["id"], title="Grant and continue")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: continue after grant."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")
    client.post(f"/work-items/{ticket['id']}/start-implementation")

    granted = client.post(f"/work-items/{ticket['id']}/grant-permissions")

    assert granted.status_code == 200, granted.text
    refreshed = client.get(f"/work-items/{ticket['id']}").json()
    assert refreshed["pending_human_input"] is None
    assert refreshed["status"] == "human_review"
    project_refreshed = client.get(f"/projects/{project['id']}").json()
    assert project_refreshed["agent_write_access_enabled"] is True
    assert project_refreshed["agent_write_access_approved_at"] is not None


def test_work_item_read_includes_blocking_finding_preview(client: TestClient) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"])
    with SessionLocal() as db:
        db.add(
            ReviewFinding(
                work_item_id=ticket["id"],
                title="Ticket was not implemented",
                description="No files changed.",
                severity=FindingSeverity.HIGH,
                blocking=True,
                suggested_fix="Grant write access and rerun Claude.",
            )
        )
        db.commit()

    refreshed = client.get(f"/work-items/{ticket['id']}")

    assert refreshed.status_code == 200
    assert refreshed.json()["open_blocking_finding_preview"] == [
        {
            "id": 1,
            "title": "Ticket was not implemented",
            "severity": "high",
            "file_path": None,
            "suggested_fix": "Grant write access and rerun Claude.",
        }
    ]


def test_answer_questions_stores_comment_and_resumes_workflow(
    client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("AGENTIC_FAKE_AGENTS", "1")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AGENTIC_FAKE_PLAN_QUESTIONS", "Which billing provider should be used?")
    repo_path = tmp_path / "repo"
    init_git_repo(repo_path)
    project = create_project(
        client,
        repo_path=str(repo_path),
        base_branch="main",
    )
    ticket = create_ticket(client, project["id"], title="Answer inline")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: answer question."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")
    client.post(f"/work-items/{ticket['id']}/start-implementation")

    answered = client.post(
        f"/work-items/{ticket['id']}/answer-questions",
        json={"answer": "Use Stripe for the first implementation."},
    )

    assert answered.status_code == 200, answered.text
    refreshed = client.get(f"/work-items/{ticket['id']}").json()
    assert refreshed["pending_human_input"] is None
    assert refreshed["status"] == "human_review"
    comments = client.get(f"/work-items/{ticket['id']}/comments").json()
    assert comments[-1]["author_type"] == "human"
    assert comments[-1]["body"] == "Use Stripe for the first implementation."


def test_answer_questions_requires_pending_interrupt(client: TestClient) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"])

    answered = client.post(
        f"/work-items/{ticket['id']}/answer-questions",
        json={"answer": "Nothing pending."},
    )

    assert answered.status_code == 400


def test_reset_agentic_work_removes_worktree_branch_and_comments(
    client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("AGENTIC_FAKE_AGENTS", "1")
    monkeypatch.setenv("HOME", str(tmp_path))
    repo_path = tmp_path / "repo"
    init_git_repo(repo_path)

    project = create_project(
        client,
        repo_path=str(repo_path),
        base_branch="main",
    )
    ticket = create_ticket(client, project["id"], title="Reset me")
    client.post(
        f"/work-items/{ticket['id']}/comments",
        json={"body": "Remove this human note."},
    )
    client.patch(
        f"/work-items/{ticket['id']}",
        json={"execution_brief": "Goal: verify reset."},
    )
    client.post(f"/work-items/{ticket['id']}/approve-brief")
    started = client.post(f"/work-items/{ticket['id']}/start-implementation")
    assert started.status_code == 200, started.text
    assert client.get(f"/work-items/{ticket['id']}/events").json()
    assert client.get(f"/work-items/{ticket['id']}/agent-runs").json()
    assert client.get(f"/work-items/{ticket['id']}/test-runs").status_code == 404
    created_ticket = client.get(f"/work-items/{ticket['id']}").json()
    worktree_path = Path(created_ticket["worktree_path"])
    branch_name = created_ticket["branch_name"]
    assert worktree_path.exists()
    (worktree_path / "scratch.txt").write_text("discard me\n")

    with SessionLocal() as db:
        db.add_all(
            [
                TicketComment(
                    work_item_id=ticket["id"],
                    author_type=CommentAuthorType.AGENT,
                    body="Remove this agent note.",
                ),
                TicketComment(
                    work_item_id=ticket["id"],
                    author_type=CommentAuthorType.SYSTEM,
                    body="Remove this system note.",
                ),
            ]
        )
        db.commit()

    reset = client.post(f"/work-items/{ticket['id']}/reset-agentic-work")

    assert reset.status_code == 200, reset.text
    reset_ticket = reset.json()
    assert reset_ticket["status"] == "ready"
    assert reset_ticket["execution_brief"] == "Goal: verify reset."
    assert reset_ticket["brief_approved_at"] is not None
    assert reset_ticket["current_agent_status"] is None
    assert reset_ticket["latest_event_summary"] is None
    assert reset_ticket["branch_name"] is None
    assert reset_ticket["worktree_path"] is None
    assert reset_ticket["review_round"] == 0
    assert not worktree_path.exists()
    assert branch_name is not None
    branch_check = subprocess.run(
        ["git", "show-ref", "--verify", "--quiet", f"refs/heads/{branch_name}"],
        cwd=repo_path,
        check=False,
    )
    assert branch_check.returncode != 0
    assert client.get(f"/work-items/{ticket['id']}/events").json() == []
    assert client.get(f"/work-items/{ticket['id']}/agent-runs").json() == []
    assert client.get(f"/work-items/{ticket['id']}/test-runs").status_code == 404
    assert client.get(f"/work-items/{ticket['id']}/file-changes").json() == []
    assert client.get(f"/work-items/{ticket['id']}/comments").json() == []

    restarted = client.post(f"/work-items/{ticket['id']}/start-implementation")
    assert restarted.status_code == 200, restarted.text
    restarted_ticket = client.get(f"/work-items/{ticket['id']}").json()
    restarted_worktree = Path(restarted_ticket["worktree_path"])
    assert restarted_worktree.exists()
    assert not (restarted_worktree / "scratch.txt").exists()


def test_reset_agentic_work_refuses_non_worktree_directory(
    client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    repo_path = tmp_path / "repo"
    init_git_repo(repo_path)
    project = create_project(client, repo_path=str(repo_path), base_branch="main")
    ticket = create_ticket(client, project["id"], title="Unsafe reset")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: fail safely."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")
    unsafe_path = tmp_path / ".agentic-project-board" / "worktrees" / f"project-{project['id']}" / "plain-dir"
    unsafe_path.mkdir(parents=True)
    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = str(unsafe_path)
        item.branch_name = f"agent/{ticket['id']}-unsafe-reset"
        db.commit()

    reset = client.post(f"/work-items/{ticket['id']}/reset-agentic-work")

    assert reset.status_code == 400
    assert "not a git worktree" in reset.text
    assert unsafe_path.exists()


def test_reset_agentic_work_removes_orphaned_default_worktree_after_old_reset(
    client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("AGENTIC_FAKE_AGENTS", "1")
    monkeypatch.setenv("HOME", str(tmp_path))
    repo_path = tmp_path / "repo"
    init_git_repo(repo_path)
    project = create_project(client, repo_path=str(repo_path), base_branch="main")
    ticket = create_ticket(client, project["id"], title="Reset me")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: verify reset."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")
    started = client.post(f"/work-items/{ticket['id']}/start-implementation")
    assert started.status_code == 200, started.text
    created_ticket = client.get(f"/work-items/{ticket['id']}").json()
    worktree_path = Path(created_ticket["worktree_path"])
    branch_name = created_ticket["branch_name"]
    assert worktree_path.exists()

    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = None
        item.branch_name = None
        item.status = WorkItemStatus.READY
        db.commit()

    reset = client.post(f"/work-items/{ticket['id']}/reset-agentic-work")

    assert reset.status_code == 200, reset.text
    assert not worktree_path.exists()
    assert branch_name is not None
    branch_check = subprocess.run(
        ["git", "show-ref", "--verify", "--quiet", f"refs/heads/{branch_name}"],
        cwd=repo_path,
        check=False,
    )
    assert branch_check.returncode != 0


def test_reset_agentic_work_refuses_worktree_path_outside_agent_root(
    client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    repo_path = tmp_path / "repo"
    init_git_repo(repo_path)
    project = create_project(client, repo_path=str(repo_path), base_branch="main")
    ticket = create_ticket(client, project["id"], title="Outside reset")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: fail safely."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")
    outside_path = tmp_path / "outside-worktree"
    outside_path.mkdir()
    (outside_path / ".git").write_text("gitdir: somewhere\n")
    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = str(outside_path)
        item.branch_name = f"agent/{ticket['id']}-outside-reset"
        db.commit()

    reset = client.post(f"/work-items/{ticket['id']}/reset-agentic-work")

    assert reset.status_code == 400
    assert "outside isolated worktree root" in reset.text
    assert outside_path.exists()


def test_reset_agentic_work_refuses_unsafe_branch_before_removing_worktree(
    client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    repo_path = tmp_path / "repo"
    init_git_repo(repo_path)
    project = create_project(client, repo_path=str(repo_path), base_branch="main")
    ticket = create_ticket(client, project["id"], title="Unsafe branch")
    client.patch(f"/work-items/{ticket['id']}", json={"execution_brief": "Goal: fail safely."})
    client.post(f"/work-items/{ticket['id']}/approve-brief")
    worktree_path = tmp_path / ".agentic-project-board" / "worktrees" / f"project-{project['id']}" / "unsafe-branch"
    worktree_path.parent.mkdir(parents=True)
    subprocess.run(["git", "branch", "feature/keep", "main"], cwd=repo_path, check=True)
    subprocess.run(["git", "worktree", "add", str(worktree_path), "feature/keep"], cwd=repo_path, check=True)
    with SessionLocal() as db:
        item = db.get(WorkItem, ticket["id"])
        assert item is not None
        item.worktree_path = str(worktree_path)
        item.branch_name = "feature/keep"
        db.commit()

    reset = client.post(f"/work-items/{ticket['id']}/reset-agentic-work")

    assert reset.status_code == 400
    assert "unsafe branch" in reset.text
    assert worktree_path.exists()
