"""Smoke + happy-path tests for the new API."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.asyncio


async def test_health(client) -> None:
    r = await client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


async def test_project_lifecycle(client) -> None:
    r = await client.post(
        "/projects",
        json={"name": "P1", "repo_path": "/tmp", "base_branch": "main"},
    )
    assert r.status_code == 201
    project = r.json()
    assert project["name"] == "P1"
    pid = project["id"]

    r = await client.get(f"/projects/{pid}")
    assert r.status_code == 200

    r = await client.patch(f"/projects/{pid}", json={"description": "updated"})
    assert r.status_code == 200
    assert r.json()["description"] == "updated"

    r = await client.get("/projects")
    assert r.status_code == 200
    assert len(r.json()) == 1


async def test_work_item_brief_approval_flow(client) -> None:
    r = await client.post(
        "/projects",
        json={"name": "P1", "repo_path": "/tmp", "base_branch": "main"},
    )
    pid = r.json()["id"]

    r = await client.post(f"/projects/{pid}/work-items", json={"title": "T1"})
    assert r.status_code == 201
    wi = r.json()["id"]
    assert r.json()["status"] == "backlog"

    # Cannot approve without a brief
    r = await client.post(f"/work-items/{wi}/approve-brief")
    assert r.status_code == 400

    r = await client.patch(f"/work-items/{wi}", json={"execution_brief": "do thing"})
    assert r.status_code == 200

    r = await client.post(f"/work-items/{wi}/approve-brief")
    assert r.status_code == 200
    assert r.json()["status"] == "ready"


async def test_cannot_move_to_done_directly(client) -> None:
    r = await client.post(
        "/projects",
        json={"name": "P1", "repo_path": "/tmp", "base_branch": "main"},
    )
    pid = r.json()["id"]
    r = await client.post(f"/projects/{pid}/work-items", json={"title": "T1"})
    wi = r.json()["id"]
    r = await client.post(f"/work-items/{wi}/move", json={"status": "done"})
    assert r.status_code == 400


async def test_comments_roundtrip(client) -> None:
    r = await client.post(
        "/projects",
        json={"name": "P1", "repo_path": "/tmp", "base_branch": "main"},
    )
    pid = r.json()["id"]
    r = await client.post(f"/projects/{pid}/work-items", json={"title": "T1"})
    wi = r.json()["id"]

    r = await client.post(
        f"/work-items/{wi}/comments", json={"body": "hello", "author_type": "human"}
    )
    assert r.status_code == 201

    r = await client.get(f"/work-items/{wi}/comments")
    assert r.status_code == 200
    assert len(r.json()) == 1
    assert r.json()[0]["body"] == "hello"


async def test_decisions_runs_files_findings_metrics_endpoints(client) -> None:
    r = await client.post(
        "/projects",
        json={"name": "P1", "repo_path": "/tmp", "base_branch": "main"},
    )
    pid = r.json()["id"]
    r = await client.post(f"/projects/{pid}/work-items", json={"title": "T1"})
    wi = r.json()["id"]

    for endpoint in (
        f"/work-items/{wi}/decisions",
        f"/work-items/{wi}/agent-runs",
        f"/work-items/{wi}/file-changes",
        f"/work-items/{wi}/review-findings",
        f"/work-items/{wi}/events",
    ):
        r = await client.get(endpoint)
        assert r.status_code == 200, endpoint
        assert r.json() == [], endpoint

    r = await client.get(f"/work-items/{wi}/workflow-metrics")
    assert r.status_code == 200
    metrics = r.json()
    assert metrics["work_item_id"] == wi
    assert metrics["agent_run_count"] == 0


async def test_reset_agentic_work_returns_to_planning_or_ready(client) -> None:
    r = await client.post(
        "/projects",
        json={"name": "P1", "repo_path": "/tmp", "base_branch": "main"},
    )
    pid = r.json()["id"]
    r = await client.post(f"/projects/{pid}/work-items", json={"title": "T1"})
    wi = r.json()["id"]
    await client.patch(f"/work-items/{wi}", json={"execution_brief": "brief"})
    await client.post(f"/work-items/{wi}/approve-brief")
    r = await client.post(f"/work-items/{wi}/reset-agentic-work")
    assert r.status_code == 200
    assert r.json()["status"] == "ready"
