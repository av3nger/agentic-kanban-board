"""Async subprocess runner that streams output through ``get_stream_writer``.

Subprocess chunks become :class:`TerminalStreamEvent` payloads; the projector
turns them into typed terminal events on the SSE wire and into
``workflow_events`` rows. No DB writes happen in this module.
"""

from __future__ import annotations

import asyncio
import os
import shlex
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from langgraph.config import get_stream_writer

from app.runtime.processes import record_run_pid, terminate_pid
from app.streaming.events import TerminalStreamEvent


class RunnerError(RuntimeError):
    """Generic runner failure."""


class PermissionBlocked(RuntimeError):
    """Raised when an agent indicates a write/edit permission was blocked."""

    def __init__(self, message: str, raw_output: str | None = None):
        super().__init__(message)
        self.raw_output = raw_output


@dataclass(frozen=True)
class AgentRunSummary:
    returncode: int
    stdout: str
    stderr: str
    structured_output: str | None = None


def _agent_no_output_timeout() -> float | None:
    raw = os.getenv("AGENT_NO_OUTPUT_TIMEOUT_SECONDS", "300")
    try:
        timeout = float(raw)
    except ValueError:
        return 300.0
    return timeout if timeout > 0 else None


def _agent_total_timeout() -> int:
    try:
        return int(os.getenv("AGENT_TIMEOUT_SECONDS", "7200"))
    except ValueError:
        return 7200


def _format_command(command: list[str], *, redact_last: bool = True) -> str:
    parts = list(command)
    if redact_last and parts:
        parts[-1] = "[prompt]"
    return " ".join(shlex.quote(part) for part in parts)


async def _read_stream(
    stream: asyncio.StreamReader, name: str, sink: Callable[[str, str], Awaitable[None]]
) -> None:
    while True:
        line = await stream.readline()
        if not line:
            return
        await sink(name, line.decode("utf-8", errors="replace"))


async def stream_subprocess(
    *,
    command: list[str],
    cwd: str | Path,
    node_id: str,
    run_id: int | None,
    line_handler: Callable[[str, str], Awaitable[bool]] | None = None,
    no_output_timeout: float | None = None,
    total_timeout: int | None = None,
) -> AgentRunSummary:
    """Run ``command`` and stream output through ``get_stream_writer``.

    Parameters
    ----------
    line_handler:
        Optional ``async (stream_name, line) -> bool`` hook. Returning ``True``
        suppresses the default terminal-event emission for that line (so callers
        can replace it with a parsed Claude stream event). Returning ``False``
        emits a normal terminal chunk.
    no_output_timeout:
        Kill the process if no chunk arrives within this many seconds. Defaults
        to ``AGENT_NO_OUTPUT_TIMEOUT_SECONDS`` (or 300s).
    total_timeout:
        Hard ceiling on overall runtime in seconds. Defaults to
        ``AGENT_TIMEOUT_SECONDS`` (or 7200s).
    """

    writer = get_stream_writer()
    stdout_parts: list[str] = []
    stderr_parts: list[str] = []
    sequence = 0
    last_chunk_at = asyncio.get_event_loop().time()

    no_output_timeout = (
        _agent_no_output_timeout() if no_output_timeout is None else no_output_timeout
    )
    total_timeout = _agent_total_timeout() if total_timeout is None else total_timeout

    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=str(cwd),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
    except FileNotFoundError as exc:
        raise RunnerError(f"Command not found: {command[0]}") from exc

    if run_id is not None and process.pid is not None:
        await record_run_pid(run_id, process.pid)

    async def emit(stream: str, chunk: str) -> None:
        nonlocal sequence, last_chunk_at
        sequence += 1
        last_chunk_at = asyncio.get_event_loop().time()
        if line_handler is not None and await line_handler(stream, chunk):
            return
        event = TerminalStreamEvent(
            node_id=node_id,
            run_id=run_id,
            stream=stream,  # type: ignore[arg-type]
            chunk=chunk,
            sequence=sequence,
        )
        writer({"_kind": "stream_event", "event": event.model_dump()})

    async def consume(stream_name: str, line: str) -> None:
        if stream_name == "stdout":
            stdout_parts.append(line)
        else:
            stderr_parts.append(line)
        await emit(stream_name, line)

    if process.stdout is None or process.stderr is None:
        raise RunnerError("Failed to attach to subprocess streams")

    stdout_task = asyncio.create_task(_read_stream(process.stdout, "stdout", consume))
    stderr_task = asyncio.create_task(_read_stream(process.stderr, "stderr", consume))

    async def watchdog() -> None:
        loop = asyncio.get_event_loop()
        interval = min(1.0, max(0.01, (no_output_timeout or 1.0) / 2))
        while process.returncode is None:
            await asyncio.sleep(interval)
            now = loop.time()
            if no_output_timeout and now - last_chunk_at > no_output_timeout:
                raise RunnerError(
                    f"Command produced no output for {no_output_timeout:g}s: "
                    f"{_format_command(command)}"
                )

    watchdog_task = asyncio.create_task(watchdog()) if no_output_timeout else None
    wait_task = asyncio.create_task(process.wait())

    try:
        watched = {wait_task}
        if watchdog_task is not None:
            watched.add(watchdog_task)
        done, _pending = await asyncio.wait(
            watched,
            timeout=total_timeout,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if not done:
            terminate_pid(process.pid)
            await wait_task
            raise RunnerError(f"Command timed out after {total_timeout}s: {_format_command(command)}")
        if watchdog_task is not None and watchdog_task in done:
            exc = watchdog_task.exception()
            if exc is not None:
                terminate_pid(process.pid)
                await wait_task
                raise RunnerError(str(exc)) from exc
        await asyncio.gather(stdout_task, stderr_task)
    finally:
        for task in (stdout_task, stderr_task, wait_task, watchdog_task):
            if task is not None and not task.done():
                task.cancel()

    return AgentRunSummary(
        returncode=process.returncode or 0,
        stdout="".join(stdout_parts),
        stderr="".join(stderr_parts),
    )
