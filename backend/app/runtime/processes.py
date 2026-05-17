"""Process lifecycle: track PIDs, kill subprocesses, recover from restart."""

from __future__ import annotations

import os
import signal
import time
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.enums import AgentRunStatus, EventSeverity, WorkItemStatus
from app.db.models import AgentRun, WorkflowEvent, WorkItem
from app.db.session import session_scope


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def terminate_pid(pid: int | None, *, grace_seconds: float = 0.5) -> bool:
    """SIGTERM the process group; SIGKILL after ``grace_seconds`` if needed."""
    if pid is None:
        return False

    def alive() -> bool:
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except OSError:
            return True

    def signal_group(sig: signal.Signals) -> bool:
        try:
            os.killpg(pid, sig)
            return True
        except ProcessLookupError:
            return False
        except OSError:
            try:
                os.kill(pid, sig)
                return True
            except ProcessLookupError:
                return False
            except OSError:
                return False

    if not signal_group(signal.SIGTERM):
        return False

    deadline = time.monotonic() + grace_seconds
    while alive() and time.monotonic() < deadline:
        time.sleep(0.05)
    if alive():
        signal_group(signal.SIGKILL)
    return True


async def record_run_pid(run_id: int, pid: int) -> None:
    """Persist the subprocess PID on the AgentRun row so cancel can target it."""
    async with session_scope() as session:
        run = await session.get(AgentRun, run_id)
        if run is None:
            return
        run.process_pid = pid


async def cancel_agent_run(
    session: AsyncSession, run: AgentRun, reason: str = "Cancelled by operator"
) -> AgentRun:
    """Mark a run cancelled and SIGTERM its process group if still tracked."""
    if run.status in {AgentRunStatus.COMPLETED, AgentRunStatus.FAILED, AgentRunStatus.CANCELLED}:
        return run
    run.status = AgentRunStatus.CANCELLED
    run.completed_at = _utcnow()
    if not run.error_text:
        run.error_text = reason
    pid = run.process_pid
    await session.flush()
    if pid is not None:
        terminate_pid(pid)
    return run


async def cancel_active_runs_for_work_item(
    session: AsyncSession, work_item_id: int, *, reason: str
) -> None:
    rows = (
        await session.scalars(
            select(AgentRun).where(
                AgentRun.work_item_id == work_item_id,
                AgentRun.status.in_([AgentRunStatus.QUEUED, AgentRunStatus.RUNNING]),
            )
        )
    ).all()
    for run in rows:
        await cancel_agent_run(session, run, reason)


async def recover_interrupted_workflows() -> None:
    """Cancel zombie runs and surface previously-running work items as resumable.

    Called from the FastAPI lifespan on boot. Any ``AgentRun`` row left in
    ``QUEUED``/``RUNNING`` belongs to a process that died with the previous
    server instance, so it's marked CANCELLED. The corresponding work items
    transition to BLOCKED with a ``resume available`` status hint.
    """
    async with session_scope() as session:
        active = (
            await session.scalars(
                select(AgentRun).where(
                    AgentRun.status.in_([AgentRunStatus.QUEUED, AgentRunStatus.RUNNING])
                )
            )
        ).all()
        affected: set[int] = set()
        for run in active:
            run.status = AgentRunStatus.CANCELLED
            run.completed_at = _utcnow()
            if not run.error_text:
                run.error_text = "Interrupted by server restart"
            if run.process_pid is not None:
                terminate_pid(run.process_pid)
            affected.add(run.work_item_id)

        for work_item_id in affected:
            item = await session.get(WorkItem, work_item_id)
            if item is None or item.status == WorkItemStatus.DONE:
                continue
            if item.status not in {WorkItemStatus.BLOCKED, WorkItemStatus.HUMAN_REVIEW}:
                item.status = WorkItemStatus.BLOCKED
                if item.workflow_thread_id:
                    item.current_agent_status = "Interrupted · resume available"
                else:
                    item.current_agent_status = "Interrupted · start required"
                item.latest_event_summary = (
                    "Workflow was interrupted by server restart"
                )
                # Drop a marker event so the trace shows the recovery.
                session.add(
                    WorkflowEvent(
                        work_item_id=work_item_id,
                        kind=__import__(
                            "app.db.enums", fromlist=["WorkflowEventKind"]
                        ).WorkflowEventKind.TASK,
                        severity=EventSeverity.WARNING,
                        payload={
                            "kind": "task",
                            "node_id": "recovery",
                            "label": "Recovery",
                            "status": "error",
                            "detail": "Server restarted while workflow was running",
                            "severity": "warning",
                        },
                        summary="Server restarted; workflow interrupted",
                    )
                )
