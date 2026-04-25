from __future__ import annotations

import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from app.workflow import (
    _claude_build_command,
    _claude_plan_command,
    _codex_plan_review_command,
    _codex_review_command,
    _cto_command,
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
    ]:
        monkeypatch.delenv(name, raising=False)

    assert _cto_command("prompt")[:-1] == ["claude", "-p", "--model", "opus", "--effort", "max"]
    assert _claude_plan_command("prompt")[:-1] == [
        "claude",
        "-p",
        "--model",
        "opus",
        "--effort",
        "max",
        "--permission-mode",
        "plan",
    ]
    assert _claude_build_command("prompt")[:-1] == [
        "claude",
        "-p",
        "--model",
        "opus",
        "--effort",
        "xhigh",
    ]
    assert _codex_plan_review_command("prompt")[:-1] == [
        "codex",
        "exec",
        "--model",
        "gpt-5.5",
        "-c",
        'model_reasoning_effort="max"',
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
        "project_type": "internal",
        "repo_path": "/tmp/repo",
        "base_branch": "main",
        "test_command": "pytest",
        "worktree_root": "/tmp/worktrees",
    }
    payload.update(overrides)
    response = client.post("/projects", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def create_ticket(client: TestClient, project_id: int, **overrides):
    payload = {"title": "Add comments", "description": "Persist ticket comments", "priority": "medium"}
    payload.update(overrides)
    response = client.post(f"/projects/{project_id}/work-items", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def test_project_crud_and_repo_settings(client: TestClient) -> None:
    missing_name = client.post("/projects", json={"project_type": "internal"})
    assert missing_name.status_code == 422

    project = create_project(client, repo_path=None, base_branch=None, worktree_root=None)
    assert project["repo_path"] is None

    update = client.patch(
        f"/projects/{project['id']}",
        json={"repo_path": "/code/app", "base_branch": "main", "test_command": "npm test", "worktree_root": "/tmp/wt"},
    )
    assert update.status_code == 200
    assert update.json()["repo_path"] == "/code/app"

    projects = client.get("/projects")
    assert projects.status_code == 200
    assert projects.json()[0]["repo_configured"] is True


def test_repo_configured_does_not_require_explicit_worktree_root(client: TestClient) -> None:
    create_project(client, worktree_root=None)

    projects = client.get("/projects")

    assert projects.status_code == 200
    assert projects.json()[0]["repo_configured"] is True


def test_work_item_brief_gate_and_move_rules(client: TestClient) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"])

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


def test_comments_and_events_are_persisted(client: TestClient) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"])

    comment = client.post(f"/work-items/{ticket['id']}/comments", json={"body": "Please keep this flat."})
    assert comment.status_code == 201
    assert comment.json()["author_type"] == "human"

    comments = client.get(f"/work-items/{ticket['id']}/comments")
    assert comments.status_code == 200
    assert [item["body"] for item in comments.json()] == ["Please keep this flat."]

    event = client.post(
        f"/work-items/{ticket['id']}/events",
        json={"event_type": "claude_started", "message": "Claude running", "severity": "info"},
    )
    assert event.status_code == 201

    events = client.get(f"/work-items/{ticket['id']}/events")
    assert events.status_code == 200
    assert events.json()[-1]["message"] == "Claude running"

    refreshed = client.get(f"/work-items/{ticket['id']}")
    assert refreshed.json()["latest_event_summary"] == "Claude running"
    assert refreshed.json()["comment_count"] == 1


def test_project_event_stream_replays_events_after_last_event_id(client: TestClient) -> None:
    project = create_project(client)
    ticket = create_ticket(client, project["id"])
    event = client.post(
        f"/work-items/{ticket['id']}/events",
        json={"event_type": "workflow_blocked", "message": "Board should update", "severity": "warning"},
    )
    assert event.status_code == 201

    response = client.get(
        f"/projects/{project['id']}/events/stream?once=true",
        headers={"Last-Event-ID": "0"},
    )

    assert response.status_code == 200
    payload = response.text
    assert "event: agent_event" in payload
    assert "Board should update" in payload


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
    repo_path = tmp_path / "repo"
    init_git_repo(repo_path)

    project = create_project(
        client,
        repo_path=str(repo_path),
        base_branch="main",
        test_command=None,
        worktree_root=str(tmp_path / "worktrees"),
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
    assert "run_tests" in node_ids
    assert "agent_review" in node_ids
    assert "human_review" in node_ids
    assert any(event["event_type"] == "graph_node_output" for event in graph_events)
    assert client.get(f"/work-items/{ticket['id']}").json()["status"] == "human_review"


def test_workflow_pauses_for_plan_questions(client: TestClient, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("AGENTIC_FAKE_AGENTS", "1")
    monkeypatch.setenv("AGENTIC_FAKE_PLAN_QUESTIONS", "Which billing provider should be used?")
    repo_path = tmp_path / "repo"
    init_git_repo(repo_path)

    project = create_project(
        client,
        repo_path=str(repo_path),
        base_branch="main",
        test_command=None,
        worktree_root=str(tmp_path / "worktrees"),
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


def test_reset_agentic_work_clears_runs_events_and_preserves_human_context(
    client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("AGENTIC_FAKE_AGENTS", "1")
    repo_path = tmp_path / "repo"
    init_git_repo(repo_path)

    project = create_project(
        client,
        repo_path=str(repo_path),
        base_branch="main",
        test_command=None,
        worktree_root=str(tmp_path / "worktrees"),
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
    assert client.get(f"/work-items/{ticket['id']}/test-runs").json()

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
    assert client.get(f"/work-items/{ticket['id']}/test-runs").json() == []
    assert client.get(f"/work-items/{ticket['id']}/file-changes").json() == []
    comments = client.get(f"/work-items/{ticket['id']}/comments").json()
    assert [comment["body"] for comment in comments] == ["Keep this note."]
