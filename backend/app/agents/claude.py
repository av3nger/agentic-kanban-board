"""Claude CLI agent.

Builds the ``claude -p`` command line and parses the optional stream-json
output. The agent is purely async; it never writes to the database.
"""

from __future__ import annotations

import json
import os
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.agents.runner import (
    AgentRunSummary,
    PermissionBlocked,
    RunnerError,
    stream_subprocess,
)
from app.text_utils import truncate

CLAUDE_BUILDER_AGENT_NAME = "kanban-builder"
CLAUDE_BUILDER_AGENT = {
    CLAUDE_BUILDER_AGENT_NAME: {
        "description": "Implements approved kanban tickets only inside the provided isolated git worktree.",
        "prompt": (
            "You are the implementation agent for a local project board. "
            "Edit only files inside the current isolated worktree. "
            "Do not commit, push, merge, or modify the operator's main checkout. "
            "If a required edit or command is blocked by permissions, stop immediately "
            "and report the exact tool, path, and permission needed."
        ),
    }
}
DEFAULT_BUILD_ALLOWED_TOOLS = (
    "Read,Glob,Grep,LS,Edit,MultiEdit,Write,"
    "Bash(git *),Bash(npm *),Bash(pnpm *),Bash(yarn *),Bash(composer *),Bash(php *)"
)

ClaudePhase = str  # "plan" or "build"


_PERMISSION_BLOCK_PATTERNS = (
    re.compile(r"\bpermission(?:s)?\b.*\b(?:denied|blocked|required|needed)\b", re.IGNORECASE),
    re.compile(r"\b(?:edit|write|file write|tool).*\bblocked\b", re.IGNORECASE),
    re.compile(
        r"\bno code changes were made\b.*\b(?:permission|blocked|write|edit)\b",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(r"\b(?:could not|unable to|can't)\b.*\b(?:edit|write|modify)\b", re.IGNORECASE),
)


def _env_enabled(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.lower() in {"1", "true", "yes", "on"}


def _stream_json_enabled(phase_env: str) -> bool:
    return _env_enabled(phase_env, _env_enabled("CLAUDE_STREAM_JSON", True))


def _command_override(name: str) -> list[str] | None:
    value = os.getenv(name)
    if not value or not value.strip():
        return None
    return shlex.split(value)


def _effort(env_name: str, default: str) -> str:
    raw = os.getenv(env_name, default).strip() or default
    return default if raw == "max" else raw


def _build_base(
    prompt: str,
    *,
    command_env: str,
    model_env: str,
    effort_env: str,
    default_model: str,
    default_effort: str,
    permission_mode: str | None,
    stream_env: str,
) -> tuple[list[str], bool]:
    override = _command_override(command_env)
    if override is not None:
        return [*override, prompt], False

    use_stream_json = _stream_json_enabled(stream_env)
    command = [
        "claude",
        "-p",
        "--model",
        os.getenv(model_env, default_model),
        "--effort",
        _effort(effort_env, default_effort),
    ]
    if permission_mode:
        command.extend(["--permission-mode", permission_mode])
    if use_stream_json:
        command.extend(["--output-format", "stream-json", "--verbose", "--include-hook-events"])
    command.append(prompt)
    return command, use_stream_json


@dataclass(frozen=True)
class ClaudeStreamEvent:
    message: str
    payload: dict[str, Any]
    assistant_text: str | None = None
    result_text: str | None = None


def _content_blocks(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if not isinstance(content, list):
        return []
    return [block for block in content if isinstance(block, dict)]


def parse_claude_stream_event(line: str) -> ClaudeStreamEvent | None:
    """Parse one ``stream-json`` line; return ``None`` for ignorable events."""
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
        if (session_id := event.get("session_id") or event.get("sessionId")):
            payload["session_id"] = str(session_id)
        if event.get("model"):
            payload["model"] = str(event["model"])
        return ClaudeStreamEvent(message="Claude session initialized", payload=payload)

    if event_type == "assistant":
        message_value = event.get("message")
        if not isinstance(message_value, dict):
            return None
        blocks = _content_blocks(message_value.get("content"))
        text_parts = [
            str(block.get("text") or "").strip()
            for block in blocks
            if block.get("type") == "text"
        ]
        text_parts = [text for text in text_parts if text]
        if any(block.get("type") == "tool_use" for block in blocks):
            return None
        if text_parts:
            assistant_text = "\n".join(text_parts)
            payload["text"] = truncate(assistant_text, 2000)
            return ClaudeStreamEvent(
                message=f"Claude: {truncate(assistant_text, 1000)}",
                payload=payload,
                assistant_text=assistant_text,
            )

    if event_type == "result":
        result_text = str(event.get("result") or "").strip() or None
        if event.get("duration_ms") is not None:
            payload["duration_ms"] = event.get("duration_ms")
        if result_text:
            payload["result"] = truncate(result_text, 2000)
            return ClaudeStreamEvent(
                message=f"Claude completed: {truncate(result_text, 1000)}",
                payload=payload,
                result_text=result_text,
            )
        return ClaudeStreamEvent(message="Claude completed", payload=payload)

    return None


def _detect_permission_blocked(text: str) -> str | None:
    haystack = (text or "").strip()
    if not haystack:
        return None
    for pattern in _PERMISSION_BLOCK_PATTERNS:
        if pattern.search(haystack):
            return truncate(haystack, 1600)
    return None


@dataclass(frozen=True)
class ClaudeAgent:
    """High-level Claude CLI driver."""

    @staticmethod
    def plan_command(prompt: str) -> tuple[list[str], bool]:
        return _build_base(
            prompt,
            command_env="CLAUDE_PLAN_COMMAND",
            model_env="CLAUDE_PLANNING_MODEL",
            effort_env="CLAUDE_PLANNING_EFFORT",
            default_model="opus",
            default_effort="xhigh",
            permission_mode="plan",
            stream_env="CLAUDE_PLAN_STREAM_JSON",
        )

    @staticmethod
    def build_command(prompt: str, worktree_path: str | Path | None) -> tuple[list[str], bool]:
        command, parse_stream = _build_base(
            prompt,
            command_env="CLAUDE_BUILD_COMMAND",
            model_env="CLAUDE_BUILD_MODEL",
            effort_env="CLAUDE_BUILD_EFFORT",
            default_model="opus",
            default_effort="high",
            permission_mode=None,
            stream_env="CLAUDE_BUILD_STREAM_JSON",
        )
        if _command_override("CLAUDE_BUILD_COMMAND") is not None:
            return command, parse_stream

        prompt_arg = command.pop()
        command.extend(
            [
                "--agents",
                json.dumps(CLAUDE_BUILDER_AGENT, separators=(",", ":")),
                "--agent",
                os.getenv("CLAUDE_BUILD_AGENT", CLAUDE_BUILDER_AGENT_NAME),
                "--permission-mode",
                os.getenv("CLAUDE_BUILD_PERMISSION_MODE", "acceptEdits"),
                "--allowedTools",
                os.getenv("CLAUDE_BUILD_ALLOWED_TOOLS", DEFAULT_BUILD_ALLOWED_TOOLS),
            ]
        )
        if worktree_path:
            command.extend(["--add-dir", str(worktree_path), "--"])
        command.append(prompt_arg)
        return command, parse_stream

    @staticmethod
    async def run(
        *,
        command: list[str],
        cwd: str | Path,
        node_id: str,
        run_id: int | None,
        parse_stream_json: bool,
    ) -> tuple[AgentRunSummary, str | None]:
        """Run Claude. Returns ``(summary, structured_output)``.

        ``structured_output`` is ``None`` unless stream-json parsing produced
        assistant_text/result_text segments; in that case it's their concat
        (used to extract the final JSON artifact).
        """
        assistant_text_parts: list[str] = []
        result_text_holder: dict[str, str | None] = {"value": None}

        async def line_handler(stream: str, line: str) -> bool:
            if not parse_stream_json or stream != "stdout":
                return False
            event = parse_claude_stream_event(line)
            if event is None:
                # Lines that are JSON but not informative — silence them so they
                # don't show up in the terminal pane. Non-JSON lines fall through
                # to default emission.
                try:
                    decoded = json.loads(line)
                except json.JSONDecodeError:
                    return False
                return isinstance(decoded, dict) and isinstance(decoded.get("type"), str)
            if event.assistant_text:
                assistant_text_parts.append(event.assistant_text)
            if event.result_text:
                result_text_holder["value"] = event.result_text
            return True  # suppress default terminal emission for parsed events

        summary = await stream_subprocess(
            command=command,
            cwd=cwd,
            node_id=node_id,
            run_id=run_id,
            line_handler=line_handler,
        )
        structured: str | None = None
        if assistant_text_parts or result_text_holder["value"]:
            parts = [*assistant_text_parts]
            if result_text_holder["value"]:
                parts.append(result_text_holder["value"])
            structured = "\n".join(parts).strip() or None

        # Surface a typed permission-blocked error if Claude couldn't write.
        haystack = structured or summary.stdout
        blocked = _detect_permission_blocked(haystack) or _detect_permission_blocked(summary.stderr)
        if blocked and summary.returncode == 0:
            raise PermissionBlocked("Claude needs write permission", raw_output=blocked)
        if summary.returncode != 0:
            raise RunnerError(
                (summary.stderr or structured or summary.stdout or "Claude command failed").strip()
            )

        return AgentRunSummary(
            returncode=summary.returncode,
            stdout=summary.stdout,
            stderr=summary.stderr,
            structured_output=structured,
        ), structured
