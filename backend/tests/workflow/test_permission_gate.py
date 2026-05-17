from __future__ import annotations

import pytest

from app.db.session import session_scope
from tests.helpers import init_git_repo, python_json_command

pytestmark = pytest.mark.asyncio


async def test_workflow_requests_write_permission_before_claude_can_edit(
    client, app, tmp_path, monkeypatch
) -> None:
    repo = tmp_path / "repo"
    await init_git_repo(repo)
    monkeypatch.setenv(
        "CLAUDE_PLAN_COMMAND",
        python_json_command({"summary": "plan", "steps": ["edit README"], "questions_for_user": []}),
    )
    monkeypatch.setenv(
        "CODEX_PLAN_REVIEW_COMMAND",
        python_json_command({"verdict": "ok", "summary": "plan ok", "questions_for_user": []}),
    )
    monkeypatch.setenv("CLAUDE_BUILD_COMMAND", python_json_command({"summary": "should not run"}))
    monkeypatch.setenv(
        "CODEX_REVIEW_COMMAND",
        python_json_command({"verdict": "pass", "summary": "review ok", "findings": [], "decisions": []}),
    )

    project = (
        await client.post(
            "/projects",
            json={
                "name": "P",
                "repo_path": str(repo),
                "base_branch": "main",
                "agent_write_access_enabled": False,
            },
        )
    ).json()
    item = (await client.post(f"/projects/{project['id']}/work-items", json={"title": "T"})).json()
    await client.patch(f"/work-items/{item['id']}", json={"execution_brief": "Edit README."})
    await client.post(f"/work-items/{item['id']}/approve-brief")

    await app.state.runner.start(item["id"])

    refreshed = (await client.get(f"/work-items/{item['id']}")).json()
    assert refreshed["status"] == "blocked"
    assert refreshed["pending_human_input"]["type"] == "permission_request"

    async with session_scope() as session:
        from sqlalchemy import select

        from app.db.models import AgentRun

        runs = (
            await session.scalars(
                select(AgentRun).where(AgentRun.work_item_id == item["id"]).order_by(AgentRun.id)
            )
        ).all()
    assert [run.input_json.get("phase") for run in runs] == ["plan", "plan_review"]
