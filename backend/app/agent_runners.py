from __future__ import annotations

import json
import os
import selectors
import shlex
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, TextIO, cast

from sqlalchemy.orm import Session

from app.models import AgentRun, AgentRunStatus, EventSeverity, WorkItem
from app.services import create_graph_event


class WorkflowError(RuntimeError):
    pass


class WorkflowCancelled(RuntimeError):
    pass


@dataclass(frozen=True)
class StreamedProcessResult:
    returncode: int
    stdout: str
    stderr: str
    structured_output: str | None = None


@dataclass(frozen=True)
class AgentRunRequest:
    node_id: str
    command: list[str] | str
    cwd: str | Path
    agent_run_id: int | None
    timeout: int | None
    node_label: str | None = None
    shell: bool = False
    parse_claude_stream: bool = False
    redact_command_last_arg: bool = True
    use_no_output_timeout: bool = True
    emit_completion_event: bool = True
    emit_output_events: bool = True


class AgentRunner(Protocol):
    def run(self, db: Session, work_item: WorkItem, request: AgentRunRequest) -> StreamedProcessResult: ...


@dataclass(frozen=True)
class ClaudeStreamEvent:
    message: str
    payload: dict[str, Any]
    current_agent_status: str | None = None
    result_text: str | None = None
    assistant_text: str | None = None


def _truncate(value: str | None, limit: int = 100_000) -> str | None:
    if value is None or len(value) <= limit:
        return value
    return value[:limit] + "\n...[truncated]"


def _agent_no_output_timeout() -> float | None:
    timeout = float(os.getenv("AGENT_NO_OUTPUT_TIMEOUT_SECONDS", "300"))
    return timeout if timeout > 0 else None


def _format_command(command: list[str] | str, *, redact_last_arg: bool = False) -> str:
    if isinstance(command, str):
        return _truncate(command, 1000) or command
    command_parts = list(command)
    if redact_last_arg and command_parts:
        command_parts[-1] = "[prompt]"
    parts = [shlex.quote(_truncate(part, 160) or part) for part in command_parts]
    return _truncate(" ".join(parts), 1000) or " ".join(parts)


def _completion_message(node_id: str, node_label: str, returncode: int) -> str:
    if returncode != 0:
        return f"{node_label} failed with exit code {returncode}"
    success_messages = {
        "claude_plan": "Plan ready",
        "codex_plan_review": "Plan reviewed",
        "claude_development": "Implementation complete",
        "agent_review": "Review complete",
    }
    return success_messages.get(node_id, f"{node_label} complete")


def _raise_if_run_cancelled(db: Session, agent_run_id: int | None) -> None:
    if agent_run_id is None:
        return
    run = db.get(AgentRun, agent_run_id)
    if run is None:
        return
    db.refresh(run)
    if run.status == AgentRunStatus.CANCELLED:
        raise WorkflowCancelled(f"Agent run #{agent_run_id} was cancelled")


def _content_blocks(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if not isinstance(content, list):
        return []
    return [block for block in content if isinstance(block, dict)]


def _json_preview(value: Any, limit: int = 1000) -> str:
    try:
        encoded = json.dumps(value, separators=(",", ":"), ensure_ascii=False)
    except TypeError:
        encoded = str(value)
    return _truncate(encoded, limit) or ""


def parse_claude_stream_event(line: str) -> ClaudeStreamEvent | None:
    try:
        event = json.loads(line)
    except json.JSONDecodeError:
        return None
    if not isinstance(event, dict):
        return None

    event_type = str(event.get("type") or "unknown")
    subtype = event.get("subtype")
    payload: dict[str, Any] = {"claude_event_type": event_type}
    if subtype is not None:
        payload["claude_event_subtype"] = str(subtype)

    if event_type == "system" and subtype == "init":
        session_id = event.get("session_id") or event.get("sessionId")
        if session_id:
            payload["session_id"] = str(session_id)
        if event.get("model"):
            payload["model"] = str(event["model"])
        return ClaudeStreamEvent(
            message="Claude session initialized",
            payload=payload,
            current_agent_status="Claude · initialized",
        )

    if event_type == "assistant":
        message_value = event.get("message")
        if not isinstance(message_value, dict):
            return None
        message: dict[str, Any] = message_value
        blocks = _content_blocks(message.get("content"))
        texts = [str(block.get("text") or "").strip() for block in blocks if block.get("type") == "text"]
        texts = [text for text in texts if text]
        tool_blocks = [block for block in blocks if block.get("type") == "tool_use"]
        tool_names = [str(block.get("name") or "tool") for block in tool_blocks]
        if tool_names:
            return None
        if texts:
            assistant_text = "\n".join(texts)
            payload["text"] = _truncate(assistant_text, 2000)
            return ClaudeStreamEvent(
                message=f"Claude: {_truncate(assistant_text, 1000)}",
                payload=payload,
                current_agent_status="Claude · assistant output",
                assistant_text=assistant_text,
            )

    if event_type == "user":
        message_value = event.get("message")
        if not isinstance(message_value, dict):
            return None
        message: dict[str, Any] = message_value
        blocks = _content_blocks(message.get("content"))
        result_blocks = [block for block in blocks if block.get("type") == "tool_result"]
        if result_blocks:
            return None

    if event_type == "result":
        result_text = str(event.get("result") or "").strip() or None
        if event.get("duration_ms") is not None:
            payload["duration_ms"] = event.get("duration_ms")
        if result_text:
            payload["result"] = _truncate(result_text, 2000)
            return ClaudeStreamEvent(
                message=f"Claude completed: {_truncate(result_text, 1000)}",
                payload=payload,
                current_agent_status="Claude · completed",
                result_text=result_text,
            )
        return ClaudeStreamEvent(
            message="Claude completed",
            payload=payload,
            current_agent_status="Claude · completed",
        )

    if "hook" in event_type.lower() or "hook" in str(subtype or "").lower():
        return None

    return ClaudeStreamEvent(
        message=f"Claude stream event: {subtype or event_type}",
        payload=payload,
        current_agent_status="Claude · streaming",
    )


def _is_claude_stream_json_line(line: str) -> bool:
    try:
        event = json.loads(line)
    except json.JSONDecodeError:
        return False
    return isinstance(event, dict) and isinstance(event.get("type"), str)


def _terminate_started_process(process: subprocess.Popen[str], *, grace_seconds: float = 2.0) -> None:
    if process.poll() is not None:
        return

    def signal_process(sig: signal.Signals) -> None:
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            return
        except OSError:
            try:
                process.send_signal(sig)
            except ProcessLookupError:
                return

    signal_process(signal.SIGTERM)
    deadline = time.monotonic() + grace_seconds
    while process.poll() is None and time.monotonic() < deadline:
        time.sleep(0.05)
    if process.poll() is None:
        signal_process(signal.SIGKILL)
    try:
        process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        return


@dataclass(frozen=True)
class CliAgentRunner:
    no_output_timeout: float | None = None

    def run(self, db: Session, work_item: WorkItem, request: AgentRunRequest) -> StreamedProcessResult:
        no_output_timeout = None
        if request.use_no_output_timeout:
            no_output_timeout = (
                self.no_output_timeout
                if self.no_output_timeout is not None
                else _agent_no_output_timeout()
            )
        return _run_streamed_process(
            db,
            work_item,
            node_id=request.node_id,
            node_label=request.node_label or request.node_id,
            command=request.command,
            cwd=request.cwd,
            agent_run_id=request.agent_run_id,
            timeout=request.timeout,
            shell=request.shell,
            no_output_timeout=no_output_timeout,
            parse_claude_stream=request.parse_claude_stream,
            redact_command_last_arg=request.redact_command_last_arg,
            emit_completion_event=request.emit_completion_event,
            emit_output_events=request.emit_output_events,
        )


def _run_streamed_process(
    db: Session,
    work_item: WorkItem,
    *,
    node_id: str,
    node_label: str,
    command: list[str] | str,
    cwd: str | Path,
    agent_run_id: int | None,
    timeout: int | None,
    shell: bool = False,
    no_output_timeout: float | None = None,
    parse_claude_stream: bool = False,
    redact_command_last_arg: bool = True,
    emit_completion_event: bool = True,
    emit_output_events: bool = True,
) -> StreamedProcessResult:
    command_text = _format_command(command, redact_last_arg=redact_command_last_arg)
    create_graph_event(
        db,
        work_item.id,
        node_id,
        node_label,
        "running",
        f"Running `{command_text}`",
        agent_run_id=agent_run_id,
        payload_json={"command": command_text, "cwd": str(cwd)},
    )

    try:
        process = subprocess.Popen(
            command,
            cwd=str(cwd),
            shell=shell,
            text=True,
            bufsize=1,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
    except FileNotFoundError as exc:
        create_graph_event(
            db,
            work_item.id,
            node_id,
            node_label,
            "error",
            f"Command not found: {command[0] if isinstance(command, list) else command}",
            severity=EventSeverity.ERROR,
            agent_run_id=agent_run_id,
        )
        raise WorkflowError(
            f"Command not found: {command[0] if isinstance(command, list) else command}"
        ) from exc

    if agent_run_id is not None:
        run = db.get(AgentRun, agent_run_id)
        if run is not None:
            run.process_pid = process.pid
            db.commit()

    selector = selectors.DefaultSelector()
    stdout_parts: list[str] = []
    stderr_parts: list[str] = []
    pending_chunks: list[tuple[str, str]] = []
    assistant_text_parts: list[str] = []
    result_text: str | None = None
    started = time.monotonic()
    last_output = started
    last_flush = started

    if process.stdout is not None:
        selector.register(process.stdout, selectors.EVENT_READ, "stdout")
    if process.stderr is not None:
        selector.register(process.stderr, selectors.EVENT_READ, "stderr")

    def flush_output(force: bool = False) -> None:
        nonlocal last_flush
        if not pending_chunks:
            return
        combined = "".join(chunk for _, chunk in pending_chunks)
        elapsed = time.monotonic() - last_flush
        if not force and len(combined) < 4096 and elapsed < 0.75:
            return
        if not emit_output_events:
            pending_chunks.clear()
            last_flush = time.monotonic()
            return
        streams = sorted({stream for stream, _ in pending_chunks})
        create_graph_event(
            db,
            work_item.id,
            node_id,
            node_label,
            "output",
            combined[-1200:].strip() or f"{node_label} emitted output",
            agent_run_id=agent_run_id,
            payload_json={"chunk": combined, "streams": streams},
            current_agent_status=f"{node_label} · streaming output",
        )
        pending_chunks.clear()
        last_flush = time.monotonic()

    def emit_claude_event(line: str) -> bool:
        nonlocal result_text
        event = parse_claude_stream_event(line)
        if event is None:
            return False
        if event.assistant_text:
            assistant_text_parts.append(event.assistant_text)
        if event.result_text:
            result_text = event.result_text
        if not emit_output_events:
            return True
        create_graph_event(
            db,
            work_item.id,
            node_id,
            node_label,
            "output",
            event.message,
            agent_run_id=agent_run_id,
            payload_json={**event.payload, "streams": ["stdout"]},
            current_agent_status=event.current_agent_status,
        )
        return True

    try:
        while selector.get_map():
            now = time.monotonic()
            if timeout is not None and now - started > timeout:
                raise WorkflowError(f"Command timed out after {timeout} seconds: {command_text}")
            if no_output_timeout is not None and now - last_output > no_output_timeout:
                raise WorkflowError(
                    f"Command produced no output for {no_output_timeout:g} seconds: {command_text}"
                )
            for key, _ in selector.select(timeout=0.25):
                stream_name = key.data
                stream = cast(TextIO, key.fileobj)
                line = stream.readline()
                if line == "":
                    selector.unregister(key.fileobj)
                    continue
                last_output = time.monotonic()
                if stream_name == "stdout":
                    stdout_parts.append(line)
                else:
                    stderr_parts.append(line)
                if parse_claude_stream and stream_name == "stdout":
                    if emit_claude_event(line):
                        continue
                    if _is_claude_stream_json_line(line):
                        continue
                if not emit_output_events:
                    continue
                pending_chunks.append((stream_name, line))
                flush_output()
        returncode = process.wait(timeout=1)
        flush_output(force=True)
        _raise_if_run_cancelled(db, agent_run_id)
    except Exception as exc:
        flush_output(force=True)
        _terminate_started_process(process)
        create_graph_event(
            db,
            work_item.id,
            node_id,
            node_label,
            "error",
            f"{node_label} failed: {exc}",
            severity=EventSeverity.ERROR,
            agent_run_id=agent_run_id,
            payload_json={"command": command_text},
        )
        raise
    finally:
        selector.close()

    elapsed_ms = int((time.monotonic() - started) * 1000)
    status = "success" if returncode == 0 else "error"
    if returncode != 0 or emit_completion_event:
        create_graph_event(
            db,
            work_item.id,
            node_id,
            node_label,
            status,
            _completion_message(node_id, node_label, returncode),
            severity=EventSeverity.SUCCESS if returncode == 0 else EventSeverity.ERROR,
            agent_run_id=agent_run_id,
            payload_json={"exit_code": returncode, "elapsed_ms": elapsed_ms, "command": command_text},
        )
    return StreamedProcessResult(
        returncode=returncode,
        stdout="".join(stdout_parts),
        stderr="".join(stderr_parts),
        structured_output="\n".join([*assistant_text_parts, *([result_text] if result_text else [])]).strip()
        or None,
    )


def default_agent_runner() -> AgentRunner:
    backend = os.getenv("AGENT_RUNNER_BACKEND", "cli").strip().lower()
    if backend != "cli":
        raise WorkflowError(f"Unsupported agent runner backend: {backend}")
    return CliAgentRunner()


def run_agent_command(
    db: Session,
    work_item: WorkItem,
    request: AgentRunRequest,
    *,
    runner: AgentRunner | None = None,
) -> StreamedProcessResult:
    return (runner or default_agent_runner()).run(db, work_item, request)
