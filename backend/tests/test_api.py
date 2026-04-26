from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.agent_runners import (
    AgentRunRequest,
    CliAgentRunner,
    StreamedProcessResult,
    WorkflowError,
    _agent_no_output_timeout,
)
from app.database import SessionLocal
from app.models import (
    AgentEvent,
    AgentRun,
    AgentRunStatus,
    AgentType,
    EventSeverity,
    FindingSeverity,
    ReviewFinding,
    WorkflowInterrupt,
    WorkflowInterruptStatus,
    WorkItem,
    WorkItemStatus,
)
from app.services import recover_interrupted_workflows
from app.workflow import (
    _answered_question_keys,
    _claude_build_command,
    _claude_plan_command,
    _codex_plan_review_command,
    _codex_review_command,
    _completion_message,
    _cto_command,
    _detect_permission_blocked_output,
    _questions_for_human_input,
    guardrails_node,
    plan_review_node,
    run_claude_plan,
    run_codex_plan_review,
)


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


def test_streamed_process_completion_messages_hide_success_exit_code() -> None:
    assert _completion_message("claude_plan", "Plan", 0) == "Plan ready"
    assert _completion_message("codex_plan_review", "Plan Review", 0) == "Plan reviewed"
    assert _completion_message("claude_development", "Develop", 0) == "Implementation complete"
    assert _completion_message("agent_review", "Agent Review", 0) == "Review complete"
    assert _completion_message("claude_plan", "Plan", 1) == "Plan failed with exit code 1"


def test_permission_blocked_claude_output_is_detected() -> None:
    output = "Claude reports that no code changes were made because file write/edit operations were blocked."

    assert _detect_permission_blocked_output(output, "") == output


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

    assert 'Claude completed: {"summary":"done"}' in messages
    assert all("hook event" not in message for message in messages)
    assert all("received tool result" not in message for message in messages)
    assert all("Claude used" not in message for message in messages)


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

    routed = guardrails_node(state)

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

    routed = guardrails_node(state)

    assert routed["guarded_action"] == "plan"
    assert "revision" in routed["guardrail_reason"]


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

    routed = guardrails_node(state)

    assert routed["guarded_action"] == "develop"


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

    updated = plan_review_node(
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


def test_reset_agentic_work_clears_runs_events_and_preserves_human_context(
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
        json={"body": "Keep this note.", "author_type": "human"},
    )
    client.post(
        f"/work-items/{ticket['id']}/comments",
        json={"body": "Remove this system note.", "author_type": "system"},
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

    reset = client.post(f"/work-items/{ticket['id']}/reset-agentic-work")

    assert reset.status_code == 200, reset.text
    reset_ticket = reset.json()
    assert reset_ticket["status"] == "ready"
    assert reset_ticket["current_agent_status"] is None
    assert reset_ticket["latest_event_summary"] is None
    assert reset_ticket["branch_name"] is None
    assert reset_ticket["worktree_path"] is None
    assert reset_ticket["review_round"] == 0
    assert client.get(f"/work-items/{ticket['id']}/events").json() == []
    assert client.get(f"/work-items/{ticket['id']}/agent-runs").json() == []
    assert client.get(f"/work-items/{ticket['id']}/test-runs").status_code == 404
    assert client.get(f"/work-items/{ticket['id']}/file-changes").json() == []
    comments = client.get(f"/work-items/{ticket['id']}/comments").json()
    assert [comment["body"] for comment in comments] == ["Keep this note."]
