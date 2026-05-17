from __future__ import annotations

import sys

import pytest

from app.agents.runner import RunnerError, stream_subprocess

pytestmark = pytest.mark.asyncio


async def test_no_output_watchdog_raises_before_total_timeout(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr("app.agents.runner.get_stream_writer", lambda: lambda _event: None)

    with pytest.raises(RunnerError, match="no output"):
        await stream_subprocess(
            command=[sys.executable, "-c", "import time; time.sleep(0.5)"],
            cwd=tmp_path,
            node_id="agent",
            run_id=None,
            no_output_timeout=0.05,
            total_timeout=2,
        )
