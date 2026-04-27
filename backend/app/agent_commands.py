from __future__ import annotations

import json
import os
import shlex
from pathlib import Path

CLAUDE_BUILDER_AGENT_NAME = "kanban-builder"
CLAUDE_BUILDER_AGENT = {
    CLAUDE_BUILDER_AGENT_NAME: {
        "description": "Implements approved kanban tickets only inside the provided isolated git worktree.",
        "prompt": "You are the implementation agent for a local project board. Edit only files inside the current isolated worktree. Do not commit, push, merge, or modify the operator's main checkout. If a required edit or command is blocked by permissions, stop immediately and report the exact tool, path, and permission needed.",
    }
}
DEFAULT_CLAUDE_BUILD_ALLOWED_TOOLS = "Read,Glob,Grep,LS,Edit,MultiEdit,Write,Bash(git *),Bash(npm *),Bash(pnpm *),Bash(yarn *),Bash(composer *),Bash(php *)"


def _env_enabled(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.lower() in {"1", "true", "yes", "on"}


def _claude_stream_json_enabled(phase_env: str) -> bool:
    return _env_enabled(phase_env, _env_enabled("CLAUDE_STREAM_JSON", True))


def _command_uses_claude_stream_json(command: list[str] | str) -> bool:
    if isinstance(command, str):
        return "--output-format" in command and "stream-json" in command
    for index, part in enumerate(command[:-1]):
        if part == "--output-format" and command[index + 1] == "stream-json":
            return True
    return False


def _command_from_env(name: str) -> list[str] | None:
    value = os.getenv(name)
    if not value or not value.strip():
        return None
    return shlex.split(value)


def _claude_effort_from_env(name: str, default: str) -> str:
    effort = os.getenv(name, default).strip()
    return default if effort == "max" else effort


def _codex_effort_from_env(name: str, default: str) -> str:
    effort = os.getenv(name, default).strip()
    return "high" if effort in {"max", "xhigh"} else effort


def _claude_command(
    prompt: str,
    *,
    command_env: str,
    model_env: str,
    effort_env: str,
    default_model: str,
    default_effort: str,
    permission_mode: str | None = None,
    stream_env: str | None = None,
) -> list[str]:
    override = _command_from_env(command_env)
    if override is not None:
        return [*override, prompt]

    command = [
        "claude",
        "-p",
        "--model",
        os.getenv(model_env, default_model),
        "--effort",
        _claude_effort_from_env(effort_env, default_effort),
    ]
    if permission_mode:
        command.extend(["--permission-mode", permission_mode])
    if stream_env and _claude_stream_json_enabled(stream_env):
        command.extend(["--output-format", "stream-json", "--verbose", "--include-hook-events"])
    command.append(prompt)
    return command


def _codex_command(
    prompt: str,
    *,
    command_env: str,
    model_env: str,
    effort_env: str,
    default_model: str,
    default_effort: str,
    sandbox: str = "read-only",
) -> list[str]:
    override = _command_from_env(command_env)
    if override is not None:
        return [*override, prompt]

    return [
        "codex",
        "exec",
        "--model",
        os.getenv(model_env, default_model),
        "-c",
        f'model_reasoning_effort="{_codex_effort_from_env(effort_env, default_effort)}"',
        "--sandbox",
        sandbox,
        "--color",
        "never",
        prompt,
    ]


def _cto_command(prompt: str) -> list[str]:
    override = _command_from_env("CTO_COMMAND")
    if override is not None:
        return [*override, prompt]
    return _claude_command(
        prompt,
        command_env="CTO_COMMAND",
        model_env="CTO_MODEL",
        effort_env="CTO_EFFORT",
        default_model=os.getenv("CLAUDE_PLANNING_MODEL", "opus"),
        default_effort="high",
        stream_env="CTO_STREAM_JSON",
    )


def _claude_plan_command(prompt: str) -> list[str]:
    return _claude_command(
        prompt,
        command_env="CLAUDE_PLAN_COMMAND",
        model_env="CLAUDE_PLANNING_MODEL",
        effort_env="CLAUDE_PLANNING_EFFORT",
        default_model="opus",
        default_effort="xhigh",
        permission_mode="plan",
        stream_env="CLAUDE_PLAN_STREAM_JSON",
    )


def _claude_build_command(prompt: str, worktree_path: str | Path | None = None) -> list[str]:
    command = _claude_command(
        prompt,
        command_env="CLAUDE_BUILD_COMMAND",
        model_env="CLAUDE_BUILD_MODEL",
        effort_env="CLAUDE_BUILD_EFFORT",
        default_model="opus",
        default_effort="high",
        stream_env="CLAUDE_BUILD_STREAM_JSON",
    )
    if _command_from_env("CLAUDE_BUILD_COMMAND") is not None:
        return command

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
            os.getenv("CLAUDE_BUILD_ALLOWED_TOOLS", DEFAULT_CLAUDE_BUILD_ALLOWED_TOOLS),
        ]
    )
    if worktree_path:
        command.extend(["--add-dir", str(worktree_path), "--"])
    command.append(prompt_arg)
    return command


def _codex_plan_review_command(prompt: str) -> list[str]:
    return _codex_command(
        prompt,
        command_env="CODEX_PLAN_REVIEW_COMMAND",
        model_env="CODEX_PLANNING_MODEL",
        effort_env="CODEX_PLANNING_EFFORT",
        default_model="gpt-5.5",
        default_effort="high",
    )


def _codex_review_command(prompt: str) -> list[str]:
    return _codex_command(
        prompt,
        command_env="CODEX_REVIEW_COMMAND",
        model_env="CODEX_BUILD_MODEL",
        effort_env="CODEX_BUILD_EFFORT",
        default_model="gpt-5.5",
        default_effort="high",
    )
