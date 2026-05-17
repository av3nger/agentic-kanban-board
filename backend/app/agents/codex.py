"""Codex CLI agent.

Builds ``codex exec`` command lines for plan review and post-implementation
review.
"""

from __future__ import annotations

import os
import shlex
from dataclasses import dataclass
from pathlib import Path

from app.agents.runner import AgentRunSummary, RunnerError, stream_subprocess


def _command_override(name: str) -> list[str] | None:
    value = os.getenv(name)
    if not value or not value.strip():
        return None
    return shlex.split(value)


def _effort(env_name: str, default: str) -> str:
    raw = os.getenv(env_name, default).strip() or default
    return "high" if raw in {"max", "xhigh"} else raw


def _build_command(
    prompt: str,
    *,
    command_env: str,
    model_env: str,
    effort_env: str,
    default_model: str,
    default_effort: str,
    sandbox: str,
) -> list[str]:
    override = _command_override(command_env)
    if override is not None:
        return [*override, prompt]
    return [
        "codex",
        "exec",
        "--model",
        os.getenv(model_env, default_model),
        "-c",
        f'model_reasoning_effort="{_effort(effort_env, default_effort)}"',
        "--sandbox",
        sandbox,
        "--color",
        "never",
        prompt,
    ]


@dataclass(frozen=True)
class CodexAgent:
    @staticmethod
    def plan_review_command(prompt: str) -> list[str]:
        return _build_command(
            prompt,
            command_env="CODEX_PLAN_REVIEW_COMMAND",
            model_env="CODEX_PLANNING_MODEL",
            effort_env="CODEX_PLANNING_EFFORT",
            default_model="gpt-5.5",
            default_effort="high",
            sandbox="read-only",
        )

    @staticmethod
    def review_command(prompt: str) -> list[str]:
        return _build_command(
            prompt,
            command_env="CODEX_REVIEW_COMMAND",
            model_env="CODEX_BUILD_MODEL",
            effort_env="CODEX_BUILD_EFFORT",
            default_model="gpt-5.5",
            default_effort="high",
            sandbox="read-only",
        )

    @staticmethod
    async def run(
        *,
        command: list[str],
        cwd: str | Path,
        node_id: str,
        run_id: int | None,
    ) -> AgentRunSummary:
        summary = await stream_subprocess(
            command=command,
            cwd=cwd,
            node_id=node_id,
            run_id=run_id,
            no_output_timeout=None,  # codex can be silent during reasoning
        )
        if summary.returncode != 0:
            raise RunnerError(
                (summary.stderr or summary.stdout or "Codex command failed").strip()
            )
        return summary
