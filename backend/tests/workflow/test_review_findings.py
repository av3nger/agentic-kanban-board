from __future__ import annotations

import pytest

from app.db.enums import FindingSeverity, FindingStatus
from app.db.models import ReviewFinding
from app.db.session import session_scope
from app.workflow.context import supersede_open_findings

pytestmark = pytest.mark.asyncio


async def test_supersede_open_findings_resolves_prior_open_findings(client) -> None:
    project = (await client.post("/projects", json={"name": "P"})).json()
    item = (await client.post(f"/projects/{project['id']}/work-items", json={"title": "T"})).json()

    async with session_scope() as session:
        finding = ReviewFinding(
            work_item_id=item["id"],
            title="Old blocker",
            description="Already fixed by the next pass.",
            severity=FindingSeverity.HIGH,
            blocking=True,
            status=FindingStatus.OPEN,
        )
        session.add(finding)
        await session.flush()
        finding_id = finding.id

    await supersede_open_findings(item["id"])

    async with session_scope() as session:
        finding = await session.get(ReviewFinding, finding_id)
        assert finding.status == FindingStatus.RESOLVED
