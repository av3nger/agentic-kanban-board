from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, NotRequired, TypedDict, cast

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from sqlalchemy import delete, desc, select, update
from sqlalchemy.orm import Session

from app.agent_runners import (
    AgentRunRequest,
    StreamedProcessResult,
    WorkflowCancelled,
    WorkflowError,
    _agent_no_output_timeout,
    _completion_message,
)
from app.agent_runners import (
    run_agent_command as _run_agent_command,
)
from app.database import DATABASE_URL, SessionLocal, get_psycopg_database_url
from app.models import (
    AgentRun,
    AgentRunStatus,
    AgentType,
    CommentAuthorType,
    DecisionSource,
    DecisionType,
    EventSeverity,
    FileChange,
    FileChangeType,
    FindingSeverity,
    FindingStatus,
    ReviewFinding,
    TicketComment,
    WorkflowInterrupt,
    WorkflowInterruptStatus,
    WorkItem,
    WorkItemStatus,
    utcnow,
)
from app.services import (
    create_comment,
    create_decision,
    create_event,
    create_graph_event,
    get_effective_worktree_root,
    validate_ready_for_implementation,
)

__all__ = [
    "AgentRunRequest",
    "WorkflowCancelled",
    "WorkflowError",
    "_agent_no_output_timeout",
    "_completion_message",
]


class WorkflowPermissionRequired(RuntimeError):
    def __init__(self, payload: dict[str, Any]):
        super().__init__(str(payload.get("message") or "Claude needs write permission"))
        self.payload = payload


GRAPH_NODES = {
    "cto_decision": "Route Decision",
    "guardrails": "Guardrails",
    "prepare_worktree": "Prepare Worktree",
    "claude_plan": "Plan",
    "codex_plan_review": "Plan Review",
    "questions": "Questions",
    "claude_development": "Develop",
    "review_response": "Review Response",
    "collect_file_changes": "Collect File Changes",
    "agent_review": "Agent Review",
    "route_review": "Route Review",
    "adjust": "Adjust",
    "human_review": "Human Review",
}

CLAUDE_BUILDER_AGENT_NAME = "kanban-builder"
CLAUDE_BUILDER_AGENT = {
    CLAUDE_BUILDER_AGENT_NAME: {
        "description": "Implements approved kanban tickets only inside the provided isolated git worktree.",
        "prompt": "You are the implementation agent for a local project board. Edit only files inside the current isolated worktree. Do not commit, push, merge, or modify the operator's main checkout. If a required edit or command is blocked by permissions, stop immediately and report the exact tool, path, and permission needed.",
    }
}
DEFAULT_CLAUDE_BUILD_ALLOWED_TOOLS = "Read,Glob,Grep,LS,Edit,MultiEdit,Write,Bash(git *),Bash(npm *),Bash(pnpm *),Bash(yarn *),Bash(composer *),Bash(php *)"
UNTRACKED_REVIEW_FILE_LIMIT = 20
UNTRACKED_REVIEW_FILE_BYTES = 20_000
UNTRACKED_REVIEW_TOTAL_BYTES = 80_000

CTO_ACTIONS = {
    "prepare_worktree",
    "plan",
    "plan_review",
    "ask_user",
    "develop",
    "review_response",
    "collect_files",
    "review",
    "adjust",
    "human_review",
    "block",
}
DEVELOPMENT_GATED_ACTIONS = {"develop", "review_response", "collect_files", "review", "adjust", "human_review"}
PLAN_REVISION_LIMIT = 1
POST_DEVELOPMENT_REVISION_LIMIT = 2
REVIEW_RESPONSE_SEVERITIES = {"medium", "high", "critical"}


class WorkflowState(TypedDict):
    work_item_id: int
    step_count: NotRequired[int]
    action: NotRequired[str]
    guarded_action: NotRequired[str]
    cto_decision: NotRequired[dict[str, Any]]
    guardrail_reason: NotRequired[str]
    worktree_ready: NotRequired[bool]
    plan: NotRequired[dict[str, Any]]
    plan_revision_count: NotRequired[int]
    plan_review: NotRequired[dict[str, Any]]
    questions_pending: NotRequired[bool]
    human_answer: NotRequired[str]
    developed: NotRequired[bool]
    claude_run_id: NotRequired[int]
    files_collected: NotRequired[bool]
    review: NotRequired[dict[str, Any]]
    review_response_done: NotRequired[bool]
    blocked: NotRequired[bool]
    block_reason: NotRequired[str]


_TEST_CHECKPOINTER = InMemorySaver()


@contextmanager
def _workflow_checkpointer():
    if DATABASE_URL.startswith("sqlite"):
        yield _TEST_CHECKPOINTER
        return
    with PostgresSaver.from_conn_string(get_psycopg_database_url()) as saver:
        saver.setup()
        yield saver


def _workflow_config(thread_id: str) -> dict[str, Any]:
    return {"configurable": {"thread_id": thread_id}, "recursion_limit": 80}


def _ensure_workflow_thread_id(db: Session, work_item: WorkItem) -> str:
    if not work_item.workflow_thread_id:
        work_item.workflow_thread_id = f"work-item-{work_item.id}-{uuid.uuid4()}"
        db.commit()
        db.refresh(work_item)
    return work_item.workflow_thread_id


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", value.strip().lower()).strip("-")
    return slug[:48] or "ticket"


def _truncate(value: str | None, limit: int = 100_000) -> str | None:
    if value is None or len(value) <= limit:
        return value
    return value[:limit] + "\n...[truncated]"


def _agent_timeout() -> int:
    return int(os.getenv("AGENT_TIMEOUT_SECONDS", "7200"))


def _fake_agents_enabled() -> bool:
    return os.getenv("AGENTIC_FAKE_AGENTS", "").lower() in {"1", "true", "yes", "on"}


def _supervisor_routing_mode() -> str:
    value = os.getenv("SUPERVISOR_ROUTING_MODE", "deterministic").strip().lower()
    return "llm" if value in {"llm", "claude", "agent"} else "deterministic"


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


PERMISSION_BLOCK_PATTERNS = (
    re.compile(r"\bpermission(?:s)?\b.*\b(?:denied|blocked|required|needed)\b", re.IGNORECASE),
    re.compile(r"\b(?:edit|write|file write|tool).*\bblocked\b", re.IGNORECASE),
    re.compile(r"\bno code changes were made\b.*\b(?:permission|blocked|write|edit)\b", re.IGNORECASE | re.DOTALL),
    re.compile(r"\b(?:could not|unable to|can't)\b.*\b(?:edit|write|modify)\b", re.IGNORECASE),
)
INTERNAL_REMINDER_PATTERN = re.compile(
    r"<system-reminder\b[^>]*>.*?</system-reminder>",
    re.IGNORECASE | re.DOTALL,
)


def _detect_permission_blocked_output(stdout: str, stderr: str) -> str | None:
    text = "\n".join(part for part in [stdout, stderr] if part).strip()
    if not text:
        return None
    for pattern in PERMISSION_BLOCK_PATTERNS:
        if pattern.search(text):
            return _truncate(text, 1600)
    return None


def _detect_claude_permission_blocked_output(
    result: StreamedProcessResult, *, parse_claude_stream: bool
) -> str | None:
    if parse_claude_stream:
        return _detect_permission_blocked_output(result.structured_output or "", result.stderr or "")
    return _detect_permission_blocked_output(result.stdout or "", result.stderr or "")


def _permission_request_payload(work_item: WorkItem, raw_message: str | None = None) -> dict[str, Any]:
    return {
        "type": "permission_request",
        "title": "Claude needs write permission",
        "message": "Claude needs permission to edit this project's isolated worktree before implementation can continue.",
        "worktree_path": work_item.worktree_path,
        "repo_path": work_item.project.repo_path,
        "permission_mode": os.getenv("CLAUDE_BUILD_PERMISSION_MODE", "acceptEdits"),
        "agent": os.getenv("CLAUDE_BUILD_AGENT", CLAUDE_BUILDER_AGENT_NAME),
        "raw_message": raw_message,
    }


def _run_subprocess(command: list[str], cwd: str | Path, *, timeout: int | None = None) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            command,
            cwd=str(cwd),
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise WorkflowError(f"Command not found: {command[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise WorkflowError(f"Command timed out after {timeout} seconds: {' '.join(command)}") from exc


def _run_shell(command: str, cwd: str | Path, *, timeout: int | None = None) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            command,
            cwd=str(cwd),
            shell=True,
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise WorkflowError(f"Command timed out after {timeout} seconds: {command}") from exc


def _run_git(repo_path: str | Path, *args: str) -> subprocess.CompletedProcess[str]:
    result = _run_subprocess(["git", *args], repo_path, timeout=120)
    if result.returncode != 0:
        raise WorkflowError((result.stderr or result.stdout or "git command failed").strip())
    return result


def _branch_exists(repo_path: str | Path, branch: str) -> bool:
    result = _run_subprocess(
        ["git", "show-ref", "--verify", "--quiet", f"refs/heads/{branch}"], repo_path, timeout=120
    )
    return result.returncode == 0


def _worktree_exists(path: Path) -> bool:
    return path.exists() and (path / ".git").exists()


def ensure_worktree(db: Session, work_item: WorkItem) -> None:
    project = work_item.project
    validate_ready_for_implementation(work_item)

    repo_path = Path(project.repo_path or "").expanduser().resolve()
    if not repo_path.exists():
        raise WorkflowError(f"Repo path does not exist: {repo_path}")
    _run_git(repo_path, "rev-parse", "--is-inside-work-tree")
    _run_git(repo_path, "rev-parse", "--verify", f"{project.base_branch}^{{commit}}")

    slug = _slugify(work_item.title)
    branch_name = work_item.branch_name or f"agent/{work_item.id}-{slug}"
    worktree_root = get_effective_worktree_root(project)
    worktree_path = Path(work_item.worktree_path or worktree_root / f"{work_item.id}-{slug}")

    worktree_root.mkdir(parents=True, exist_ok=True)
    if not _branch_exists(repo_path, branch_name):
        _run_git(repo_path, "branch", branch_name, project.base_branch or "HEAD")

    if worktree_path.exists() and not _worktree_exists(worktree_path):
        raise WorkflowError(f"Worktree path already exists but is not a git worktree: {worktree_path}")
    if not worktree_path.exists():
        _run_git(repo_path, "worktree", "add", str(worktree_path), branch_name)

    work_item.branch_name = branch_name
    work_item.worktree_path = str(worktree_path)
    db.commit()
    create_event(
        db,
        work_item.id,
        "worktree_created",
        f"Worktree ready at {worktree_path}",
        severity=EventSeverity.SUCCESS,
        payload_json={"branch_name": branch_name, "worktree_path": str(worktree_path)},
    )


def _comments_for_prompt(db: Session, work_item_id: int) -> str:
    comments = db.scalars(
        select(TicketComment)
        .where(TicketComment.work_item_id == work_item_id)
        .order_by(TicketComment.created_at)
    ).all()
    if not comments:
        return "No ticket comments."
    return "\n".join(f"- {comment.author_type.value}: {comment.body}" for comment in comments)


def _open_findings_for_prompt(db: Session, work_item_id: int) -> str:
    findings = db.scalars(
        select(ReviewFinding)
        .where(ReviewFinding.work_item_id == work_item_id, ReviewFinding.status == FindingStatus.OPEN)
        .order_by(ReviewFinding.created_at)
    ).all()
    if not findings:
        return "No prior open Codex findings."
    return "\n".join(
        f"- [{finding.severity.value}] {'BLOCKING' if finding.blocking else 'advisory'} "
        f"{finding.title}: {finding.description}"
        for finding in findings
    )


def _review_feedback_for_prompt(review: dict[str, Any] | None) -> str:
    if not isinstance(review, dict) or not review.get("findings"):
        return "No review feedback."
    lines: list[str] = []
    for index, finding in enumerate(review.get("findings", []), start=1):
        if not isinstance(finding, dict):
            continue
        location = ""
        if finding.get("file_path"):
            location = str(finding["file_path"])
            if finding.get("line_number"):
                location = f"{location}:{finding['line_number']}"
        lines.append(
            "\n".join(
                part
                for part in [
                    f"{index}. [{finding.get('severity', 'medium')}] "
                    f"{'BLOCKING' if finding.get('blocking') else 'advisory'} "
                    f"{finding.get('title') or 'Review finding'}",
                    f"   Location: {location}" if location else "",
                    f"   Description: {finding.get('description') or 'No description provided.'}",
                    f"   Suggested fix: {finding.get('suggested_fix')}" if finding.get("suggested_fix") else "",
                ]
                if part
            )
        )
    return "\n".join(lines) if lines else "No review feedback."


def _load_ecc_plan_command_text() -> str | None:
    explicit_path = os.getenv("CLAUDE_PLAN_COMMAND_FILE")
    candidate_paths = [
        Path(explicit_path).expanduser() if explicit_path else None,
        Path.home() / ".claude" / "commands" / "plan.md",
        Path.home()
        / ".claude"
        / "plugins"
        / "marketplaces"
        / "everything-claude-code"
        / "commands"
        / "plan.md",
    ]
    for path in candidate_paths:
        if path and path.exists():
            return path.read_text(encoding="utf-8")
    return None


def _wrap_ecc_plan_prompt(base_prompt: str, *, fallback: bool = False) -> str:
    override = """
Board integration override:
- Do not wait for human confirmation inside Claude.
- Do not write code.
- Return final output as JSON matching the schema in the ticket prompt.
- If user input is required, put questions in `questions_for_user`.
""".strip()
    if not _env_enabled("USE_ECC_PLAN_COMMAND", True):
        return f"{base_prompt}\n\n{override}"
    if fallback:
        command_text = _load_ecc_plan_command_text()
        if command_text:
            return f"""
Use the following Everything Claude Code plan command instructions as planning guidance.

--- ECC plan command ---
{command_text}
--- End ECC plan command ---

{base_prompt}

{override}
""".strip()
    slash_command = os.getenv("CLAUDE_PLAN_SLASH_COMMAND", "/everything-claude-code:plan")
    return f"{slash_command}\n\n{base_prompt}\n\n{override}"


def _build_claude_plan_prompt(
    db: Session,
    work_item: WorkItem,
    *,
    fallback: bool = False,
    prior_plan_review: dict[str, Any] | None = None,
) -> str:
    project = work_item.project
    base_prompt = f"""
You are Claude Code planning a ticket from a local agentic project board.

Hard rules:
- Plan only. Do not edit files, run destructive commands, commit, push, or merge.
- Inspect the repository only if needed to produce a useful implementation plan.
- Ask concise user questions if required information is missing before safe implementation.

Project: {project.name}
Repository worktree: {work_item.worktree_path}
Base branch: {project.base_branch}

Ticket #{work_item.id}: {work_item.title}
Description:
{work_item.description or "No description provided."}

Approved Execution Brief:
{work_item.execution_brief}

Ticket Comments:
{_comments_for_prompt(db, work_item.id)}

Prior Codex Findings:
{_open_findings_for_prompt(db, work_item.id)}

Prior Codex Plan Review:
{json.dumps(prior_plan_review or {}, indent=2)}

Return ONLY JSON if possible:
{{
  "summary": "short plan summary",
  "steps": ["implementation step"],
  "files_likely_touched": ["path or area"],
  "questions_for_user": ["question"],
  "assumptions": ["assumption"],
  "risks": ["risk"],
  "test_plan": ["test or command"]
}}
""".strip()
    return _wrap_ecc_plan_prompt(base_prompt, fallback=fallback)


def _build_codex_plan_review_prompt(work_item: WorkItem, plan: dict[str, Any]) -> str:
    return f"""
You are Codex CLI reviewing Claude's implementation plan before code is written.

Return ONLY JSON with this shape:
{{
  "verdict": "ok | needs_user | revise | unsafe",
  "summary": "short plan review summary",
  "questions_for_user": ["question"],
  "risks": ["risk"],
  "recommendations": ["recommendation"]
}}

Ticket #{work_item.id}: {work_item.title}
Description:
{work_item.description or "No description provided."}

Approved Execution Brief:
{work_item.execution_brief}

Claude Plan:
{json.dumps(plan, indent=2)}
""".strip()


def _clean_agent_text(value: Any) -> str:
    text = INTERNAL_REMINDER_PATTERN.sub("", str(value))
    return " ".join(text.strip().split())


def _clean_error_text(value: Any) -> str:
    cleaned = _clean_agent_text(value)
    return _truncate(cleaned, 1600) or "Workflow failed"


def _workflow_failure_message(prefix: str, exc: Exception) -> str:
    error = _clean_error_text(exc)
    friendly_messages = (
        (
            "Claude planning did not return parseable JSON",
            "Planning failed: Claude did not return a structured plan.",
        ),
        (
            "Codex plan review did not return parseable JSON",
            "Plan review failed: Codex did not return a structured review.",
        ),
    )
    for marker, message in friendly_messages:
        if marker in error:
            return message
    return f"{prefix}: {error}"


def _as_string_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [cleaned for item in value if (cleaned := _clean_agent_text(item))]
    if isinstance(value, str) and value.strip():
        cleaned = _clean_agent_text(value)
        return [cleaned] if cleaned else []
    return []


def _normal_plan(raw: dict[str, Any] | None) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    return {
        "summary": _clean_agent_text(raw.get("summary") or "Claude produced an implementation plan."),
        "steps": _as_string_list(raw.get("steps")),
        "files_likely_touched": _as_string_list(raw.get("files_likely_touched")),
        "questions_for_user": _as_string_list(raw.get("questions_for_user")),
        "assumptions": _as_string_list(raw.get("assumptions")),
        "risks": _as_string_list(raw.get("risks")),
        "test_plan": _as_string_list(raw.get("test_plan")),
    }


def _normal_plan_review(raw: dict[str, Any] | None) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    verdict = raw.get("verdict") if raw.get("verdict") in {"ok", "needs_user", "revise", "unsafe"} else "needs_user"
    return {
        "verdict": verdict,
        "summary": _clean_agent_text(raw.get("summary") or "Codex reviewed the plan."),
        "questions_for_user": _as_string_list(raw.get("questions_for_user")),
        "risks": _as_string_list(raw.get("risks")),
        "recommendations": _as_string_list(raw.get("recommendations")),
    }


def _numbered_section(title: str, items: list[str]) -> list[str]:
    if not items:
        return []
    lines = [title]
    lines.extend(f"{index}. {item}" for index, item in enumerate(items, start=1))
    return lines


def _bulleted_section(title: str, items: list[str]) -> list[str]:
    if not items:
        return []
    return [title, *(f"- {item}" for item in items)]


def _format_plan_for_trace(plan: dict[str, Any]) -> str:
    sections: list[str] = ["Summary", str(plan.get("summary") or "Plan ready.")]
    for section in [
        _numbered_section("Steps", _as_string_list(plan.get("steps"))),
        _bulleted_section("Likely Files", _as_string_list(plan.get("files_likely_touched"))),
        _bulleted_section("Assumptions", _as_string_list(plan.get("assumptions"))),
        _bulleted_section("Risks", _as_string_list(plan.get("risks"))),
        _numbered_section("Test Plan", _as_string_list(plan.get("test_plan"))),
        _bulleted_section("Questions", _as_string_list(plan.get("questions_for_user"))),
    ]:
        if section:
            sections.extend(["", *section])
    return "\n".join(sections)


def _format_plan_review_for_trace(review: dict[str, Any]) -> str:
    sections: list[str] = [
        f"Verdict: {review.get('verdict') or 'needs_user'}",
        "",
        "Summary",
        str(review.get("summary") or "Plan reviewed."),
    ]
    for section in [
        _bulleted_section("Risks", _as_string_list(review.get("risks"))),
        _numbered_section("Recommendations", _as_string_list(review.get("recommendations"))),
        _bulleted_section("Questions", _as_string_list(review.get("questions_for_user"))),
    ]:
        if section:
            sections.extend(["", *section])
    return "\n".join(sections)


def _as_artifact_dict_list(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _artifact_item_text(item: Any) -> str:
    if isinstance(item, dict):
        title = _clean_agent_text(item.get("title") or item.get("summary") or item.get("type") or "Item")
        detail = _clean_agent_text(
            item.get("description") or item.get("rationale") or item.get("suggested_fix") or ""
        )
        return f"{title}: {detail}" if detail else title
    return _clean_agent_text(item)


def _artifact_item_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [text for item in value if (text := _artifact_item_text(item))]


def _normal_implementation_artifact(raw: dict[str, Any] | None) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    return {
        "summary": _clean_agent_text(raw.get("summary") or "Implementation completed."),
        "findings_addressed": _as_string_list(raw.get("findings_addressed")),
        "findings_pushed_back": _as_artifact_dict_list(raw.get("findings_pushed_back")),
        "files_changed": _as_string_list(raw.get("files_changed") or raw.get("files")),
        "commands_run": _as_string_list(raw.get("commands_run")),
        "checks_run": _as_string_list(raw.get("checks_run") or raw.get("checks")),
    }


def _format_implementation_for_trace(artifact: dict[str, Any]) -> str:
    sections: list[str] = ["Summary", str(artifact.get("summary") or "Implementation completed.")]
    for section in [
        _bulleted_section("Findings Addressed", _as_string_list(artifact.get("findings_addressed"))),
        _bulleted_section("Findings Pushed Back", _artifact_item_list(artifact.get("findings_pushed_back"))),
        _bulleted_section("Files Changed", _as_string_list(artifact.get("files_changed"))),
        _bulleted_section("Commands Run", _as_string_list(artifact.get("commands_run"))),
        _bulleted_section("Checks Run", _as_string_list(artifact.get("checks_run"))),
    ]:
        if section:
            sections.extend(["", *section])
    return "\n".join(sections)


def _format_implementation_review_for_trace(review: dict[str, Any]) -> str:
    sections: list[str] = [
        f"Verdict: {review.get('verdict') or 'needs_human'}",
        "",
        "Summary",
        str(review.get("summary") or "Review complete."),
    ]
    for section in [
        _bulleted_section("Findings", _artifact_item_list(review.get("findings"))),
        _bulleted_section("Decisions", _artifact_item_list(review.get("decisions"))),
    ]:
        if section:
            sections.extend(["", *section])
    return "\n".join(sections)


def _emit_trace_artifact(
    db: Session,
    work_item: WorkItem,
    *,
    node_id: str,
    run_id: int,
    artifact_type: str,
    artifact: dict[str, Any],
    chunk: str,
    message: str,
) -> None:
    create_graph_event(
        db,
        work_item.id,
        node_id,
        GRAPH_NODES[node_id],
        "output",
        message,
        agent_run_id=run_id,
        payload_json={
            "display": "artifact",
            "artifact_type": artifact_type,
            "artifact": artifact,
            "chunk": chunk,
            "streams": ["summary"],
        },
    )


def _normalized_question_key(question: Any) -> str:
    return " ".join(str(question).strip().split()).casefold()


def _answered_question_keys(db: Session, work_item_id: int) -> set[str]:
    interrupts = db.scalars(
        select(WorkflowInterrupt).where(
            WorkflowInterrupt.work_item_id == work_item_id,
            WorkflowInterrupt.interrupt_type == "questions",
            WorkflowInterrupt.status == WorkflowInterruptStatus.ANSWERED,
        )
    ).all()
    answered: set[str] = set()
    for workflow_interrupt in interrupts:
        payload = workflow_interrupt.payload_json if isinstance(workflow_interrupt.payload_json, dict) else {}
        for question in _as_string_list(payload.get("questions")):
            key = _normalized_question_key(question)
            if key:
                answered.add(key)
    return answered


def _dedupe_unanswered_questions(
    questions: list[str], answered_question_keys: set[str] | None = None
) -> list[str]:
    answered_question_keys = answered_question_keys or set()
    seen: set[str] = set()
    unanswered: list[str] = []
    for question in questions:
        key = _normalized_question_key(question)
        if not key or key in answered_question_keys or key in seen:
            continue
        seen.add(key)
        unanswered.append(question)
    return unanswered


def _questions_for_human_input(
    plan: dict[str, Any],
    review: dict[str, Any],
    answered_question_keys: set[str] | None = None,
) -> list[str]:
    questions = [*plan.get("questions_for_user", []), *review.get("questions_for_user", [])]
    questions = [cleaned for question in questions if (cleaned := _clean_agent_text(question))]
    if not questions and review.get("verdict") in {"needs_user", "unsafe"}:
        summary = _clean_agent_text(
            review.get("summary") or "Codex marked the plan as unsafe or needing user input."
        )
        questions = [summary] if summary else []
    return _dedupe_unanswered_questions(questions, answered_question_keys)


def _plan_has_questions(
    plan: dict[str, Any] | None, answered_question_keys: set[str] | None = None
) -> bool:
    return bool(_questions_for_human_input(plan or {}, {}, answered_question_keys))


def _plan_is_actionable(plan: dict[str, Any] | None) -> bool:
    return bool(_as_string_list((plan or {}).get("steps")))


def _plan_review_allows_development(review: dict[str, Any] | None) -> bool:
    return bool(review) and review.get("verdict") == "ok"


def _plan_review_needs_user(
    review: dict[str, Any] | None, answered_question_keys: set[str] | None = None
) -> bool:
    return bool(_questions_for_human_input({}, review or {}, answered_question_keys))


def _plan_revision_count(state: WorkflowState) -> int:
    try:
        return max(0, int(state.get("plan_revision_count", 0)))
    except (TypeError, ValueError):
        return 0


def _plan_revision_limit_reason() -> str:
    return f"Guardrail stopped planning because the plan revision limit of {PLAN_REVISION_LIMIT} was reached."


def _plan_action_override(
    state: WorkflowState, answered_question_keys: set[str] | None = None
) -> tuple[str, str] | None:
    if not state.get("plan") or _plan_revision_count(state) < PLAN_REVISION_LIMIT:
        return None
    if not _plan_is_actionable(state.get("plan")):
        if _plan_has_questions(state.get("plan"), answered_question_keys):
            return "ask_user", "Guardrail requires answers before the capped plan can become actionable."
        return "block", "Guardrail stopped planning because the plan revision limit was reached and the latest plan is not actionable."
    if _plan_has_questions(state.get("plan"), answered_question_keys):
        return "ask_user", "Guardrail requires answers before the plan can be revised."
    review = state.get("plan_review") or {}
    if not review:
        return "plan_review", "Guardrail stopped additional planning because the plan revision limit was reached; reviewing the latest actionable plan."
    if _plan_review_allows_development(review):
        return "develop", "Guardrail stopped additional planning because the plan revision limit was reached; development can proceed with the approved plan."
    if review.get("verdict") == "unsafe":
        return "block", "Guardrail blocked work because Codex marked the capped plan unsafe."
    if _plan_review_needs_user(review, answered_question_keys):
        return "ask_user", "Guardrail requires user input before the plan can be revised."
    if review.get("verdict") == "revise":
        return "develop", "Guardrail stopped additional planning because the plan revision limit was reached; proceeding with the latest actionable plan and Codex review concerns."
    return "plan_review", "Guardrail stopped additional planning because the plan revision limit was reached; a review decision is still required."


def _route_to_plan_or_block(
    state: WorkflowState,
    reason: str,
    answered_question_keys: set[str] | None = None,
) -> tuple[str, str]:
    return _plan_action_override(state, answered_question_keys) or ("plan", reason)


def _post_development_revision_limit(work_item: WorkItem) -> int:
    try:
        configured_limit = int(work_item.max_review_rounds)
    except (TypeError, ValueError):
        configured_limit = POST_DEVELOPMENT_REVISION_LIMIT
    return max(0, min(configured_limit, POST_DEVELOPMENT_REVISION_LIMIT))


def _development_gate_override(
    state: WorkflowState, answered_question_keys: set[str] | None = None
) -> tuple[str, str] | None:
    if state.get("developed"):
        return None
    plan = state.get("plan") or {}
    review = state.get("plan_review") or {}
    if not plan:
        return "plan", "Guardrail requires a plan before downstream work."
    if not _plan_is_actionable(plan):
        if _plan_has_questions(plan, answered_question_keys):
            return "ask_user", "Guardrail requires answers before the plan can become actionable."
        return _route_to_plan_or_block(
            state,
            "Guardrail requires an actionable plan before downstream work.",
            answered_question_keys,
        )
    if not review:
        return "plan_review", "Guardrail requires plan review before implementation."
    if not _plan_review_allows_development(review):
        if _plan_review_needs_user(review, answered_question_keys):
            return "ask_user", "Guardrail requires user input before implementation."
        if review.get("verdict") in {"needs_user", "unsafe"}:
            return _route_to_plan_or_block(
                state,
                "Guardrail requires replanning after human input before implementation.",
                answered_question_keys,
            )
        if review.get("verdict") == "revise":
            return _route_to_plan_or_block(
                state,
                "Guardrail requires plan revision before implementation.",
                answered_question_keys,
            )
        return "plan_review", "Guardrail requires an approved plan review before implementation."
    if state.get("questions_pending"):
        return "ask_user", "Guardrail requires pending questions to be answered before implementation."
    return None


def _build_claude_prompt(
    db: Session,
    work_item: WorkItem,
    plan: dict[str, Any] | None = None,
    plan_review: dict[str, Any] | None = None,
    review_feedback: dict[str, Any] | None = None,
) -> str:
    project = work_item.project
    review_response_section = ""
    if review_feedback:
        review_response_section = f"""

Review Feedback To Evaluate:
{_review_feedback_for_prompt(review_feedback)}

Review response instructions:
- This is not a blind fix pass. Treat Codex feedback as input to evaluate.
- Address feedback that identifies a real production issue.
- Push back when feedback is incorrect, over-scoped, inconsistent with existing code patterns, or would over-engineer this ticket.
- Do not over-engineer. Prefer the smallest production-quality change that follows current project patterns and APIs.
- If you push back on a finding, explain the production rationale in `findings_pushed_back` or `unresolved_issues`.
- Make one focused pass, then stop for another Codex review.
"""
    return f"""
You are Claude Code implementing a ticket from a local agentic project board.

Hard rules:
- Work only inside the current git worktree.
- Do not commit, push, merge, or modify the operator's main checkout.
- Keep the change minimal and aligned to the approved execution brief.
- At the end, print a concise implementation summary. JSON is preferred if practical.

Project: {project.name}
Repository worktree: {work_item.worktree_path}
Base branch: {project.base_branch}

Ticket #{work_item.id}: {work_item.title}
Description:
{work_item.description or "No description provided."}

Approved Execution Brief:
{work_item.execution_brief}

Ticket Comments:
{_comments_for_prompt(db, work_item.id)}

Prior Codex Findings:
{_open_findings_for_prompt(db, work_item.id)}

Reviewed Implementation Plan:
{json.dumps(plan or {}, indent=2)}

Codex Plan Review:
{json.dumps(plan_review or {}, indent=2)}
{review_response_section}

Return shape if possible:
{{
  "summary": "what changed",
  "findings_addressed": ["review finding addressed"],
  "findings_pushed_back": [{{"title": "finding", "rationale": "why not changed", "production_reasoning": "why this is safer"}}],
  "files_changed": ["path"],
  "commands_run": ["command"],
  "checks_run": ["command or none"],
  "unresolved_issues": ["issue"],
  "decisions": [
    {{"type": "implementation_choice", "summary": "choice", "rationale": "why", "blocking": false}}
  ]
}}
""".strip()


def _create_run(
    db: Session,
    work_item_id: int,
    agent_type: AgentType,
    input_json: dict[str, Any] | None = None,
) -> AgentRun:
    run = AgentRun(
        work_item_id=work_item_id,
        agent_type=agent_type,
        status=AgentRunStatus.RUNNING,
        input_json=input_json,
        started_at=utcnow(),
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    return run


def _complete_run(db: Session, run: AgentRun, output_json: dict[str, Any] | None = None) -> None:
    run.status = AgentRunStatus.COMPLETED
    run.output_json = output_json
    run.completed_at = utcnow()
    db.commit()


def _fail_run(db: Session, run: AgentRun, error_text: str, output_json: dict[str, Any] | None = None) -> None:
    run.status = AgentRunStatus.FAILED
    run.error_text = _clean_error_text(error_text)
    run.output_json = output_json
    run.completed_at = utcnow()
    db.commit()


def _extract_json_object(text: str) -> dict[str, Any] | None:
    cleaned = text.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, flags=re.DOTALL | re.IGNORECASE)
    if fenced:
        cleaned = fenced.group(1)
    decoder = json.JSONDecoder()
    for index, char in enumerate(cleaned):
        if char != "{":
            continue
        try:
            parsed, _ = decoder.raw_decode(cleaned[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def _normal_decision_type(value: str | None) -> DecisionType:
    try:
        return DecisionType(value or DecisionType.ASSUMPTION.value)
    except ValueError:
        return DecisionType.ASSUMPTION


def run_claude_plan(
    db: Session,
    work_item: WorkItem,
    prior_plan_review: dict[str, Any] | None = None,
) -> dict[str, Any]:
    prompt = _build_claude_plan_prompt(db, work_item, prior_plan_review=prior_plan_review)
    run = _create_run(db, work_item.id, AgentType.CLAUDE, {"prompt": prompt, "phase": "plan"})
    create_graph_event(
        db,
        work_item.id,
        "claude_plan",
        GRAPH_NODES["claude_plan"],
        "running",
        "Claude is planning the implementation",
        agent_run_id=run.id,
        current_agent_status="Development · planning",
    )

    if _fake_agents_enabled():
        questions = _as_string_list(os.getenv("AGENTIC_FAKE_PLAN_QUESTIONS"))
        plan = _normal_plan(
            {
                "summary": "Fake Claude plan prepared.",
                "steps": ["Implement the approved brief", "Run configured checks"],
                "files_likely_touched": [],
                "questions_for_user": questions,
                "assumptions": [],
                "risks": [],
                "test_plan": ["Run relevant repository checks if safe and available."],
            }
        )
        create_graph_event(
            db,
            work_item.id,
            "claude_plan",
            GRAPH_NODES["claude_plan"],
            "output",
            plan["summary"],
            agent_run_id=run.id,
            payload_json={
                "display": "artifact",
                "artifact_type": "plan",
                "artifact": plan,
                "chunk": _format_plan_for_trace(plan),
                "streams": ["summary"],
            },
        )
        _complete_run(db, run, {"parsed": plan, "normalized": plan})
        create_graph_event(
            db,
            work_item.id,
            "claude_plan",
            GRAPH_NODES["claude_plan"],
            "success",
            "Plan ready",
            severity=EventSeverity.SUCCESS,
            agent_run_id=run.id,
        )
        return plan

    attempts: list[dict[str, Any]] = []
    output_json: dict[str, Any] | None = None
    final_result: StreamedProcessResult | None = None
    for attempt_name, attempt_prompt in [
        ("slash", prompt),
        (
            "fallback",
            _build_claude_plan_prompt(
                db,
                work_item,
                fallback=True,
                prior_plan_review=prior_plan_review,
            ),
        ),
    ]:
        if attempt_name == "fallback" and (
            not _env_enabled("USE_ECC_PLAN_COMMAND", True)
            or attempts[-1].get("parsed")
            or attempts[-1].get("returncode") != 0
        ):
            break
        if attempt_name == "fallback":
            create_graph_event(
                db,
                work_item.id,
                "claude_plan",
                GRAPH_NODES["claude_plan"],
                "running",
                "Retrying plan with embedded command instructions",
                agent_run_id=run.id,
                payload_json={
                    "retry_reason": "ECC slash plan did not return parseable JSON",
                    "attempt": attempt_name,
                },
            )
        command = _claude_plan_command(attempt_prompt)
        try:
            result = _run_agent_command(
                db,
                work_item,
                AgentRunRequest(
                    node_id="claude_plan",
                    node_label=GRAPH_NODES["claude_plan"],
                    command=command,
                    cwd=work_item.worktree_path or ".",
                    agent_run_id=run.id,
                    timeout=_agent_timeout(),
                    parse_claude_stream=_command_uses_claude_stream_json(command),
                    emit_completion_event=False,
                    emit_output_events=False,
                ),
            )
        except WorkflowError as exc:
            _fail_run(db, run, str(exc), {"attempts": attempts})
            raise
        parse_text = result.structured_output or result.stdout or ""
        parsed = _extract_json_object(parse_text)
        attempt = {
            "attempt": attempt_name,
            "command": command[:-1],
            "stdout": _truncate(result.stdout),
            "stderr": _truncate(result.stderr),
            "structured_output": _truncate(result.structured_output),
            "returncode": result.returncode,
            "parsed": parsed,
        }
        attempts.append(attempt)
        output_json = {**attempt, "attempts": attempts}
        final_result = result
        if result.returncode != 0 or parsed:
            break
    if output_json is None or final_result is None:
        raise WorkflowError("Claude planning did not run")
    if final_result.returncode != 0:
        _fail_run(db, run, "Claude planning failed", output_json)
        raise WorkflowError(
            (
                final_result.stderr
                or final_result.structured_output
                or final_result.stdout
                or "Claude planning failed"
            ).strip()
        )
    if output_json.get("parsed") is None:
        _fail_run(db, run, "Claude planning did not return parseable JSON", output_json)
        raise WorkflowError("Claude planning did not return parseable JSON")
    plan = _normal_plan(output_json.get("parsed"))
    output_json["normalized"] = plan
    if not _plan_is_actionable(plan) and not _plan_has_questions(plan):
        _fail_run(db, run, "Claude planning returned a non-actionable plan", output_json)
        raise WorkflowError("Claude planning returned a non-actionable plan")
    _complete_run(db, run, output_json)
    _emit_trace_artifact(
        db,
        work_item,
        node_id="claude_plan",
        run_id=run.id,
        artifact_type="plan",
        artifact=plan,
        chunk=_format_plan_for_trace(plan),
        message=plan["summary"],
    )
    create_graph_event(
        db,
        work_item.id,
        "claude_plan",
        GRAPH_NODES["claude_plan"],
        "success",
        "Plan ready",
        severity=EventSeverity.SUCCESS,
        agent_run_id=run.id,
    )
    return plan


def run_codex_plan_review(db: Session, work_item: WorkItem, plan: dict[str, Any]) -> dict[str, Any]:
    prompt = _build_codex_plan_review_prompt(work_item, plan)
    run = _create_run(db, work_item.id, AgentType.CODEX, {"prompt": prompt, "phase": "plan_review"})
    create_graph_event(
        db,
        work_item.id,
        "codex_plan_review",
        GRAPH_NODES["codex_plan_review"],
        "running",
        "Codex is reviewing Claude's plan",
        agent_run_id=run.id,
        current_agent_status="Development · reviewing plan",
    )

    if _fake_agents_enabled():
        review = _normal_plan_review(
            {
                "verdict": os.getenv("AGENTIC_FAKE_PLAN_VERDICT", "ok"),
                "summary": "Fake Codex plan review completed.",
                "questions_for_user": _as_string_list(os.getenv("AGENTIC_FAKE_PLAN_REVIEW_QUESTIONS")),
                "risks": [],
                "recommendations": [],
            }
        )
        create_graph_event(
            db,
            work_item.id,
            "codex_plan_review",
            GRAPH_NODES["codex_plan_review"],
            "output",
            f"Plan review: {review['verdict']}",
            agent_run_id=run.id,
            payload_json={
                "display": "artifact",
                "artifact_type": "plan_review",
                "artifact": review,
                "chunk": _format_plan_review_for_trace(review),
                "streams": ["summary"],
            },
        )
        _complete_run(db, run, {"parsed": review, "normalized": review})
        create_graph_event(
            db,
            work_item.id,
            "codex_plan_review",
            GRAPH_NODES["codex_plan_review"],
            "success",
            "Plan reviewed",
            severity=EventSeverity.SUCCESS,
            agent_run_id=run.id,
        )
        return review

    command = _codex_plan_review_command(prompt)
    try:
        result = _run_agent_command(
            db,
            work_item,
            AgentRunRequest(
                node_id="codex_plan_review",
                node_label=GRAPH_NODES["codex_plan_review"],
                command=command,
                cwd=work_item.worktree_path or ".",
                agent_run_id=run.id,
                timeout=_agent_timeout(),
                use_no_output_timeout=False,
                emit_completion_event=False,
                emit_output_events=False,
            ),
        )
    except WorkflowError as exc:
        _fail_run(db, run, str(exc))
        raise
    output_json = {
        "command": command[:-1],
        "stdout": _truncate(result.stdout),
        "stderr": _truncate(result.stderr),
        "parsed": _extract_json_object(result.stdout or ""),
    }
    if result.returncode != 0:
        _fail_run(db, run, "Codex plan review failed", output_json)
        raise WorkflowError((result.stderr or result.stdout or "Codex plan review failed").strip())
    if output_json.get("parsed") is None:
        _fail_run(db, run, "Codex plan review did not return parseable JSON", output_json)
        raise WorkflowError("Codex plan review did not return parseable JSON")
    review = _normal_plan_review(output_json.get("parsed"))
    output_json["normalized"] = review
    _complete_run(db, run, output_json)
    _emit_trace_artifact(
        db,
        work_item,
        node_id="codex_plan_review",
        run_id=run.id,
        artifact_type="plan_review",
        artifact=review,
        chunk=_format_plan_review_for_trace(review),
        message=f"Plan review: {review['verdict']}",
    )
    create_graph_event(
        db,
        work_item.id,
        "codex_plan_review",
        GRAPH_NODES["codex_plan_review"],
        "success",
        "Plan reviewed",
        severity=EventSeverity.SUCCESS,
        agent_run_id=run.id,
    )
    return review


def route_after_plan_review(db: Session, work_item: WorkItem, plan: dict[str, Any], review: dict[str, Any]) -> bool:
    questions = _questions_for_human_input(plan, review, _answered_question_keys(db, work_item.id))
    if not questions:
        create_graph_event(
            db,
            work_item.id,
            "questions",
            GRAPH_NODES["questions"],
            "skipped",
            "No unanswered user questions; continuing to development",
            severity=EventSeverity.SUCCESS,
        )
        return True
    body = "Agents need your input before development continues:\n\n" + "\n".join(
        f"- {question}" for question in questions
    )
    create_comment(db, work_item.id, body, author_type=CommentAuthorType.SYSTEM)
    for question in questions:
        create_decision(
            db,
            work_item.id,
            question,
            decision_type=DecisionType.UNRESOLVED_QUESTION,
            source=DecisionSource.SYSTEM,
            blocking=True,
            rationale="Raised during plan review before code changes.",
        )
    work_item.status = WorkItemStatus.BLOCKED
    work_item.current_agent_status = "Development · waiting for your answer"
    db.commit()
    create_graph_event(
        db,
        work_item.id,
        "questions",
        GRAPH_NODES["questions"],
        "running",
        "Agents are waiting for your answer in Discussion",
        severity=EventSeverity.WARNING,
        payload_json={"questions": questions},
        current_agent_status="Development · waiting for your answer",
    )
    create_event(
        db,
        work_item.id,
        "failed",
        "Workflow paused for user questions",
        severity=EventSeverity.WARNING,
        current_agent_status="Development · waiting for your answer",
    )
    return False


def run_claude(
    db: Session,
    work_item: WorkItem,
    plan: dict[str, Any] | None = None,
    plan_review: dict[str, Any] | None = None,
    *,
    review_feedback: dict[str, Any] | None = None,
    node_id: str = "claude_development",
) -> AgentRun:
    prompt = _build_claude_prompt(db, work_item, plan, plan_review, review_feedback=review_feedback)
    node_label = GRAPH_NODES[node_id]
    run = _create_run(db, work_item.id, AgentType.CLAUDE, {"prompt": prompt})
    phase_label = "review response" if node_id == "review_response" else "implementation"
    create_event(
        db,
        work_item.id,
        "claude_started",
        f"Claude started {phase_label}",
        agent_run_id=run.id,
        current_agent_status="Claude running",
    )

    if _fake_agents_enabled():
        output = {"summary": "Fake Claude mode completed without modifying files.", "decisions": []}
        create_graph_event(
            db,
            work_item.id,
            node_id,
            node_label,
            "running",
            f"Claude fake {phase_label} started",
            agent_run_id=run.id,
        )
        create_graph_event(
            db,
            work_item.id,
            node_id,
            node_label,
            "output",
            output["summary"],
            agent_run_id=run.id,
            payload_json={"chunk": output["summary"], "streams": ["stdout"]},
        )
        _complete_run(db, run, output)
        create_graph_event(
            db,
            work_item.id,
            node_id,
            node_label,
            "success",
            f"Claude fake {phase_label} completed",
            severity=EventSeverity.SUCCESS,
            agent_run_id=run.id,
        )
        create_event(
            db,
            work_item.id,
            "claude_completed",
            f"Claude completed {phase_label} (fake mode)",
            severity=EventSeverity.SUCCESS,
            agent_run_id=run.id,
            current_agent_status="Claude completed",
        )
        return run

    command = _claude_build_command(prompt, worktree_path=work_item.worktree_path)
    parse_claude_stream = _command_uses_claude_stream_json(command)
    try:
        result = _run_agent_command(
            db,
            work_item,
            AgentRunRequest(
                node_id=node_id,
                node_label=node_label,
                command=command,
                cwd=work_item.worktree_path or ".",
                    agent_run_id=run.id,
                    timeout=_agent_timeout(),
                    parse_claude_stream=parse_claude_stream,
                    emit_completion_event=False,
                    emit_output_events=False,
                ),
            )
    except WorkflowError as exc:
        _fail_run(db, run, str(exc))
        create_event(
            db,
            work_item.id,
            "failed",
            "Claude implementation failed",
            severity=EventSeverity.ERROR,
            agent_run_id=run.id,
            current_agent_status="Claude failed",
        )
        raise
    output_json = {
        "command": command[:-1],
        "stdout": _truncate(result.stdout),
        "stderr": _truncate(result.stderr),
        "structured_output": _truncate(result.structured_output),
        "parsed": _extract_json_object(result.structured_output or result.stdout or ""),
    }
    permission_blocked = _detect_claude_permission_blocked_output(
        result,
        parse_claude_stream=parse_claude_stream,
    )
    if permission_blocked:
        _fail_run(db, run, "Claude needs write permission", output_json)
        create_graph_event(
            db,
            work_item.id,
            node_id,
            node_label,
            "error",
            f"Claude needs write permission before {phase_label} can continue",
            severity=EventSeverity.WARNING,
            agent_run_id=run.id,
            current_agent_status="Development · Claude needs write permission",
            payload_json={"raw_message": permission_blocked},
        )
        create_event(
            db,
            work_item.id,
            "permission_required",
            f"Claude needs write permission before {phase_label} can continue",
            severity=EventSeverity.WARNING,
            agent_run_id=run.id,
            current_agent_status="Development · Claude needs write permission",
            payload_json={"raw_message": permission_blocked},
        )
        raise WorkflowPermissionRequired(_permission_request_payload(work_item, permission_blocked))
    if result.returncode != 0:
        _fail_run(db, run, "Claude command failed", output_json)
        create_event(
            db,
            work_item.id,
            "failed",
            "Claude implementation failed",
            severity=EventSeverity.ERROR,
            agent_run_id=run.id,
            current_agent_status="Claude failed",
        )
        raise WorkflowError((result.stderr or result.structured_output or result.stdout or "Claude command failed").strip())

    _complete_run(db, run, output_json)
    parsed = output_json.get("parsed") or {}
    implementation_artifact = _normal_implementation_artifact(parsed if isinstance(parsed, dict) else None)
    _emit_trace_artifact(
        db,
        work_item,
        node_id=node_id,
        run_id=run.id,
        artifact_type="implementation",
        artifact=implementation_artifact,
        chunk=_format_implementation_for_trace(implementation_artifact),
        message=implementation_artifact["summary"],
    )
    for decision in parsed.get("decisions", []) if isinstance(parsed, dict) else []:
        if not isinstance(decision, dict) or not decision.get("summary"):
            continue
        create_decision(
            db,
            work_item.id,
            str(decision["summary"]),
            decision_type=_normal_decision_type(decision.get("type")),
            source=DecisionSource.CLAUDE,
            blocking=bool(decision.get("blocking", False)),
            rationale=decision.get("rationale"),
            agent_run_id=run.id,
        )
    create_graph_event(
        db,
        work_item.id,
        node_id,
        node_label,
        "success",
        "Review response complete" if node_id == "review_response" else "Implementation complete",
        severity=EventSeverity.SUCCESS,
        agent_run_id=run.id,
        current_agent_status="Claude completed",
    )
    create_event(
        db,
        work_item.id,
        "claude_completed",
        f"Claude completed {phase_label}",
        severity=EventSeverity.SUCCESS,
        agent_run_id=run.id,
        current_agent_status="Claude completed",
    )
    return run


def _parse_git_status_line(line: str) -> tuple[FileChangeType, str] | None:
    if len(line) < 4:
        return None
    status = line[:2]
    path = line[3:].strip()
    if " -> " in path:
        path = path.split(" -> ", 1)[1]
    if status == "??" or "A" in status:
        return FileChangeType.ADDED, path
    if "R" in status:
        return FileChangeType.RENAMED, path
    if "D" in status:
        return FileChangeType.DELETED, path
    return FileChangeType.MODIFIED, path


def collect_file_changes(db: Session, work_item: WorkItem, agent_run_id: int | None) -> None:
    if not work_item.worktree_path:
        return
    create_graph_event(
        db,
        work_item.id,
        "collect_file_changes",
        GRAPH_NODES["collect_file_changes"],
        "running",
        "Collecting changed files from git status",
        agent_run_id=agent_run_id,
    )
    result = _run_subprocess(["git", "status", "--porcelain=v1"], work_item.worktree_path, timeout=120)
    if result.returncode != 0:
        create_graph_event(
            db,
            work_item.id,
            "collect_file_changes",
            GRAPH_NODES["collect_file_changes"],
            "error",
            "Failed to collect git status",
            severity=EventSeverity.ERROR,
            agent_run_id=agent_run_id,
        )
        raise WorkflowError((result.stderr or result.stdout or "Failed to collect git status").strip())

    db.execute(delete(FileChange).where(FileChange.work_item_id == work_item.id))
    count = 0
    for line in result.stdout.splitlines():
        parsed = _parse_git_status_line(line)
        if parsed is None:
            continue
        change_type, path = parsed
        db.add(
            FileChange(
                work_item_id=work_item.id,
                agent_run_id=agent_run_id,
                file_path=path,
                change_type=change_type,
                diff_summary=line,
            )
        )
        count += 1
    db.commit()
    create_graph_event(
        db,
        work_item.id,
        "collect_file_changes",
        GRAPH_NODES["collect_file_changes"],
        "success",
        f"Collected {count} changed file{'s' if count != 1 else ''}",
        severity=EventSeverity.SUCCESS,
        agent_run_id=agent_run_id,
        payload_json={"count": count},
    )
    create_event(
        db,
        work_item.id,
        "file_changes_collected",
        f"Collected {count} changed file{'s' if count != 1 else ''}",
        severity=EventSeverity.SUCCESS if count else EventSeverity.INFO,
        agent_run_id=agent_run_id,
        payload_json={"count": count},
    )


def _untracked_paths_from_porcelain(status_output: str) -> list[str]:
    paths: list[str] = []
    for entry in status_output.split("\0"):
        if len(entry) < 4 or entry[:2] != "??":
            continue
        path = entry[3:].strip()
        if path:
            paths.append(path)
    return paths


def _untracked_file_context(worktree_path: str) -> str:
    status = _run_subprocess(
        ["git", "status", "--porcelain=v1", "--untracked-files=all", "-z"],
        worktree_path,
        timeout=120,
    )
    if status.returncode != 0:
        return ""

    root = Path(worktree_path).resolve()
    sections: list[str] = []
    total_bytes = 0
    paths = _untracked_paths_from_porcelain(status.stdout)
    for relative_path in paths[:UNTRACKED_REVIEW_FILE_LIMIT]:
        remaining_bytes = UNTRACKED_REVIEW_TOTAL_BYTES - total_bytes
        if remaining_bytes <= 0:
            break
        file_path = (root / relative_path).resolve()
        try:
            file_path.relative_to(root)
        except ValueError:
            continue
        if not file_path.is_file():
            continue

        read_limit = min(UNTRACKED_REVIEW_FILE_BYTES, remaining_bytes)
        try:
            with file_path.open("rb") as handle:
                data = handle.read(read_limit + 1)
        except OSError as exc:
            sections.append(f"### {relative_path}\n[Could not read file: {exc}]")
            continue

        truncated = len(data) > read_limit
        data = data[:read_limit]
        total_bytes += len(data)
        if b"\0" in data:
            sections.append(f"### {relative_path}\n[Binary file omitted]")
            continue

        text = data.decode("utf-8", errors="replace").rstrip("\n")
        suffix = "\n...[truncated]" if truncated else ""
        sections.append(f"### {relative_path}\n{text}{suffix}")

    if len(paths) > UNTRACKED_REVIEW_FILE_LIMIT:
        omitted_count = len(paths) - UNTRACKED_REVIEW_FILE_LIMIT
        sections.append(f"...[{omitted_count} untracked file(s) omitted]")
    if not sections:
        return ""
    return "Untracked file contents:\n" + "\n\n".join(sections)


def _git_diff_for_review(worktree_path: str) -> str:
    status = _run_subprocess(
        ["git", "status", "--short", "--untracked-files=all"],
        worktree_path,
        timeout=120,
    )
    diff = _run_subprocess(["git", "diff", "--no-ext-diff", "HEAD"], worktree_path, timeout=120)
    untracked = _untracked_file_context(worktree_path)
    untracked_section = f"\n\n{untracked}" if untracked else ""
    return f"Git status:\n{status.stdout}\n\nGit diff:\n{diff.stdout}{untracked_section}"


def _implementation_summary(db: Session, work_item_id: int) -> str:
    claude_run = db.scalar(
        select(AgentRun)
        .where(AgentRun.work_item_id == work_item_id, AgentRun.agent_type == AgentType.CLAUDE)
        .order_by(desc(AgentRun.id))
        .limit(1)
    )
    if claude_run is None or not claude_run.output_json:
        return "No Claude output summary recorded."
    parsed = claude_run.output_json.get("parsed") if isinstance(claude_run.output_json, dict) else None
    if isinstance(parsed, dict) and parsed.get("summary"):
        return str(parsed["summary"])
    stdout = claude_run.output_json.get("stdout") if isinstance(claude_run.output_json, dict) else None
    return _truncate(stdout or "No Claude output summary recorded.", 4000) or "No Claude output summary recorded."


def _build_codex_prompt(db: Session, work_item: WorkItem, diff: str) -> str:
    return f"""
You are Codex CLI reviewing a Claude implementation for a local agentic project board.

Return ONLY valid JSON with this shape:
{{
  "verdict": "pass | fail | needs_human",
  "summary": "short review summary",
  "findings": [
    {{
      "title": "string",
      "description": "string",
      "severity": "low | medium | high | critical",
      "blocking": true,
      "file_path": null,
      "line_number": null,
      "suggested_fix": null
    }}
  ],
  "decisions": [
    {{
      "type": "review_finding | assumption | unresolved_question",
      "summary": "string",
      "rationale": null,
      "blocking": false
    }}
  ]
}}

Review for correctness against the approved brief, likely bugs, missed acceptance criteria,
and obvious verification gaps. Mark a finding blocking only when it should prevent human review.
If this is a follow-up review after Claude responded to prior findings, explicitly evaluate
whether each prior finding was fixed, reasonably pushed back on, or still open. Treat Claude's
pushback as something to verify, not automatically accept or reject.

Ticket #{work_item.id}: {work_item.title}
Description:
{work_item.description or "No description provided."}

Approved Execution Brief:
{work_item.execution_brief}

Claude Implementation Summary:
{_implementation_summary(db, work_item.id)}

Prior Review Feedback To Re-check:
{_open_findings_for_prompt(db, work_item.id)}

Diff:
{diff}
""".strip()


def _normal_review(raw: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {
            "verdict": "needs_human",
            "summary": "Codex did not return parseable JSON.",
            "findings": [],
            "decisions": [
                {
                    "type": DecisionType.UNRESOLVED_QUESTION.value,
                    "summary": "Codex review output could not be parsed as structured JSON.",
                    "rationale": None,
                    "blocking": True,
                }
            ],
        }
    verdict = raw.get("verdict") if raw.get("verdict") in {"pass", "fail", "needs_human"} else "needs_human"
    raw_findings = raw.get("findings")
    raw_decisions = raw.get("decisions")
    findings: list[Any] = raw_findings if isinstance(raw_findings, list) else []
    decisions: list[Any] = raw_decisions if isinstance(raw_decisions, list) else []
    return {
        "verdict": verdict,
        "summary": str(raw.get("summary") or "Codex review completed."),
        "findings": [finding for finding in findings if isinstance(finding, dict)],
        "decisions": [decision for decision in decisions if isinstance(decision, dict)],
    }


def _normal_finding_severity(value: str | None) -> FindingSeverity:
    try:
        return FindingSeverity(value or FindingSeverity.MEDIUM.value)
    except ValueError:
        return FindingSeverity.MEDIUM


def run_codex_review(db: Session, work_item: WorkItem) -> dict[str, Any]:
    diff = _git_diff_for_review(work_item.worktree_path or ".")
    prompt = _build_codex_prompt(db, work_item, diff)
    run = _create_run(db, work_item.id, AgentType.CODEX, {"prompt": prompt})
    create_event(
        db,
        work_item.id,
        "codex_started",
        "Codex started review",
        agent_run_id=run.id,
        current_agent_status="Codex reviewing",
    )

    if _fake_agents_enabled():
        raw_review = {"verdict": "pass", "summary": "Fake Codex mode passed the ticket.", "findings": [], "decisions": []}
        create_graph_event(
            db,
            work_item.id,
            "agent_review",
            GRAPH_NODES["agent_review"],
            "running",
            "Codex fake review started",
            agent_run_id=run.id,
        )
        create_graph_event(
            db,
            work_item.id,
            "agent_review",
            GRAPH_NODES["agent_review"],
            "output",
            raw_review["summary"],
            agent_run_id=run.id,
            payload_json={"chunk": json.dumps(raw_review), "streams": ["stdout"]},
        )
        output_json = {"parsed": raw_review, "stdout": json.dumps(raw_review)}
    else:
        command = _codex_review_command(prompt)
        try:
            result = _run_agent_command(
                db,
                work_item,
                AgentRunRequest(
                    node_id="agent_review",
                    node_label=GRAPH_NODES["agent_review"],
                    command=command,
                    cwd=work_item.worktree_path or ".",
                    agent_run_id=run.id,
                    timeout=_agent_timeout(),
                    use_no_output_timeout=False,
                    emit_completion_event=False,
                    emit_output_events=False,
                ),
            )
        except WorkflowError as exc:
            _fail_run(db, run, str(exc))
            create_event(
                db,
                work_item.id,
                "failed",
                "Codex review failed",
                severity=EventSeverity.ERROR,
                agent_run_id=run.id,
                current_agent_status="Codex failed",
            )
            raise
        output_json = {
            "command": command[:-1],
            "stdout": _truncate(result.stdout),
            "stderr": _truncate(result.stderr),
            "parsed": _extract_json_object(result.stdout or ""),
        }
        if result.returncode != 0:
            _fail_run(db, run, "Codex command failed", output_json)
            create_event(
                db,
                work_item.id,
                "failed",
                "Codex review failed",
                severity=EventSeverity.ERROR,
                agent_run_id=run.id,
                current_agent_status="Codex failed",
            )
            raise WorkflowError((result.stderr or result.stdout or "Codex command failed").strip())
        raw_review = output_json.get("parsed")

    review = _normal_review(raw_review)
    output_json["normalized"] = review
    _complete_run(db, run, output_json)
    _emit_trace_artifact(
        db,
        work_item,
        node_id="agent_review",
        run_id=run.id,
        artifact_type="implementation_review",
        artifact=review,
        chunk=_format_implementation_review_for_trace(review),
        message=f"Review: {review['verdict']}",
    )
    db.execute(
        update(ReviewFinding)
        .where(ReviewFinding.work_item_id == work_item.id, ReviewFinding.status == FindingStatus.OPEN)
        .values(status=FindingStatus.RESOLVED)
    )
    if _fake_agents_enabled():
        create_graph_event(
            db,
            work_item.id,
            "agent_review",
            GRAPH_NODES["agent_review"],
            "success",
            "Codex fake review completed",
            severity=EventSeverity.SUCCESS,
            agent_run_id=run.id,
        )
    else:
        create_graph_event(
            db,
            work_item.id,
            "agent_review",
            GRAPH_NODES["agent_review"],
            "success",
            "Review complete",
            severity=EventSeverity.SUCCESS,
            agent_run_id=run.id,
        )

    for finding in review["findings"]:
        db.add(
            ReviewFinding(
                work_item_id=work_item.id,
                agent_run_id=run.id,
                title=str(finding.get("title") or "Review finding"),
                description=str(finding.get("description") or "No description provided."),
                severity=_normal_finding_severity(finding.get("severity")),
                blocking=bool(finding.get("blocking", False)),
                file_path=finding.get("file_path"),
                line_number=finding.get("line_number"),
                suggested_fix=finding.get("suggested_fix"),
            )
        )
    db.commit()

    for decision in review["decisions"]:
        if not decision.get("summary"):
            continue
        create_decision(
            db,
            work_item.id,
            str(decision["summary"]),
            decision_type=_normal_decision_type(decision.get("type")),
            source=DecisionSource.CODEX,
            blocking=bool(decision.get("blocking", False)),
            rationale=decision.get("rationale"),
            agent_run_id=run.id,
        )

    create_event(
        db,
        work_item.id,
        "codex_completed",
        review["summary"],
        severity=EventSeverity.SUCCESS if review["verdict"] == "pass" else EventSeverity.WARNING,
        agent_run_id=run.id,
        current_agent_status="Codex completed",
        payload_json={"verdict": review["verdict"], "finding_count": len(review["findings"])},
    )
    return review


def route_after_review(db: Session, work_item: WorkItem, review: dict[str, Any]) -> bool:
    create_graph_event(
        db,
        work_item.id,
        "route_review",
        GRAPH_NODES["route_review"],
        "running",
        "Routing ticket after Codex review",
        payload_json={"verdict": review.get("verdict")},
    )
    blocking_findings = [finding for finding in review["findings"] if bool(finding.get("blocking", False))]
    db.refresh(work_item)

    if review["verdict"] == "pass" and not blocking_findings:
        db.execute(
            update(ReviewFinding)
            .where(
                ReviewFinding.work_item_id == work_item.id,
                ReviewFinding.status == FindingStatus.OPEN,
                ReviewFinding.blocking.is_(True),
            )
            .values(status=FindingStatus.RESOLVED)
        )
        work_item.status = WorkItemStatus.HUMAN_REVIEW
        work_item.current_agent_status = "Human review · Codex passed"
        db.commit()
        create_graph_event(
            db,
            work_item.id,
            "route_review",
            GRAPH_NODES["route_review"],
            "success",
            "Review passed; ticket moved to Human Review",
            severity=EventSeverity.SUCCESS,
            payload_json={"next_status": WorkItemStatus.HUMAN_REVIEW.value},
        )
        create_graph_event(
            db,
            work_item.id,
            "human_review",
            GRAPH_NODES["human_review"],
            "running",
            "Waiting for human approval",
            payload_json={"next_action": "approve_or_reject"},
            current_agent_status="Human review · waiting for approval",
        )
        create_event(
            db,
            work_item.id,
            "moved_to_human_review",
            "Moved to Human Review; Codex found no blocking issues",
            severity=EventSeverity.SUCCESS,
            current_agent_status="Human review · Codex passed",
        )
        return False

    if review["verdict"] == "needs_human":
        create_decision(
            db,
            work_item.id,
            review["summary"],
            decision_type=DecisionType.UNRESOLVED_QUESTION,
            source=DecisionSource.CODEX,
            blocking=True,
        )
        work_item.status = WorkItemStatus.BLOCKED
        work_item.current_agent_status = "Blocked · needs human input"
        db.commit()
        create_graph_event(
            db,
            work_item.id,
            "route_review",
            GRAPH_NODES["route_review"],
            "error",
            "Codex requested human input; ticket blocked",
            severity=EventSeverity.ERROR,
            payload_json={"next_status": WorkItemStatus.BLOCKED.value},
        )
        create_event(
            db,
            work_item.id,
            "failed",
            "Blocked; Codex requested human input",
            severity=EventSeverity.ERROR,
            current_agent_status="Blocked · needs human input",
        )
        return False

    if blocking_findings and work_item.review_round < _post_development_revision_limit(work_item):
        work_item.review_round += 1
        work_item.status = WorkItemStatus.IN_DEVELOPMENT
        work_item.current_agent_status = f"Revision round {work_item.review_round} starting"
        db.commit()
        create_graph_event(
            db,
            work_item.id,
            "route_review",
            GRAPH_NODES["route_review"],
            "success",
            f"Routing to revision round {work_item.review_round}",
            severity=EventSeverity.WARNING,
            payload_json={"next_status": WorkItemStatus.IN_DEVELOPMENT.value},
        )
        create_graph_event(
            db,
            work_item.id,
            "adjust",
            GRAPH_NODES["adjust"],
            "running",
            f"Revision round {work_item.review_round} started",
            severity=EventSeverity.WARNING,
            payload_json={"review_round": work_item.review_round},
        )
        create_event(
            db,
            work_item.id,
            "revision_started",
            f"Blocking findings found; starting revision round {work_item.review_round}",
            severity=EventSeverity.WARNING,
            current_agent_status=f"Revision round {work_item.review_round} starting",
        )
        return True

    if blocking_findings:
        message = "Blocked; post-development revision cap reached with blocking findings"
    else:
        message = "Moved to Human Review with non-blocking review warnings"
    work_item.status = WorkItemStatus.BLOCKED if blocking_findings else WorkItemStatus.HUMAN_REVIEW
    work_item.current_agent_status = message
    db.commit()
    create_graph_event(
        db,
        work_item.id,
        "route_review",
        GRAPH_NODES["route_review"],
        "error" if blocking_findings else "success",
        message,
        severity=EventSeverity.ERROR if blocking_findings else EventSeverity.WARNING,
        payload_json={"next_status": work_item.status.value},
    )
    if not blocking_findings:
        create_graph_event(
            db,
            work_item.id,
            "human_review",
            GRAPH_NODES["human_review"],
            "running",
            "Waiting for human approval with review warnings",
            severity=EventSeverity.WARNING,
            current_agent_status="Human review · warnings",
        )
    create_event(
        db,
        work_item.id,
        "failed" if blocking_findings else "moved_to_human_review",
        message,
        severity=EventSeverity.ERROR if blocking_findings else EventSeverity.WARNING,
        current_agent_status=message,
    )
    return False


def _latest_review_has_blocking_findings(review: dict[str, Any] | None) -> bool:
    if not isinstance(review, dict):
        return False
    return any(bool(finding.get("blocking", False)) for finding in review.get("findings", []))


def _latest_review_has_findings(review: dict[str, Any] | None) -> bool:
    return isinstance(review, dict) and any(isinstance(finding, dict) for finding in review.get("findings", []))


def _finding_severity_value(finding: dict[str, Any]) -> str:
    severity = finding.get("severity")
    if severity is None:
        return ""
    if isinstance(severity, FindingSeverity):
        severity = severity.value
    return str(severity).lower()


def _finding_needs_review_response(finding: dict[str, Any]) -> bool:
    if bool(finding.get("blocking", False)):
        return True
    severity = _finding_severity_value(finding)
    return not severity or severity in REVIEW_RESPONSE_SEVERITIES


def _latest_review_has_response_worthy_findings(review: dict[str, Any] | None) -> bool:
    if not isinstance(review, dict):
        return False
    return any(
        _finding_needs_review_response(finding)
        for finding in review.get("findings", [])
        if isinstance(finding, dict)
    )


def _review_response_required(work_item: WorkItem, review: dict[str, Any] | None) -> bool:
    if not _latest_review_has_response_worthy_findings(review) or work_item.review_round >= _post_development_revision_limit(work_item):
        return False
    return work_item.review_round <= 0 or _latest_review_has_blocking_findings(review)


def _blocking_finding_titles(review: dict[str, Any] | None) -> list[str]:
    if not isinstance(review, dict):
        return []
    titles: list[str] = []
    for finding in review.get("findings", []):
        if isinstance(finding, dict) and bool(finding.get("blocking", False)):
            titles.append(str(finding.get("title") or "Blocking finding"))
    return titles


def _human_review_blocked_reason(review: dict[str, Any] | None) -> str:
    titles = _blocking_finding_titles(review)
    if not titles:
        return "Human Review blocked by open blocking findings."
    first_title = titles[0]
    extra = len(titles) - 1
    suffix = f" and {extra} more" if extra > 0 else ""
    finding_label = "finding" if len(titles) == 1 else "findings"
    return f"Human Review blocked by {len(titles)} blocking {finding_label}: {first_title}{suffix}."


def _state_summary(state: WorkflowState) -> dict[str, Any]:
    return {
        "worktree_ready": bool(state.get("worktree_ready")),
        "has_plan": bool(state.get("plan")),
        "plan_is_actionable": _plan_is_actionable(state.get("plan")),
        "plan_revision_count": _plan_revision_count(state),
        "plan_revision_limit": PLAN_REVISION_LIMIT,
        "has_plan_review": bool(state.get("plan_review")),
        "plan_review_verdict": (state.get("plan_review") or {}).get("verdict"),
        "plan_review_allows_development": _plan_review_allows_development(state.get("plan_review")),
        "questions_pending": bool(state.get("questions_pending")),
        "developed": bool(state.get("developed")),
        "files_collected": bool(state.get("files_collected")),
        "has_review": bool(state.get("review")),
        "review_has_findings": _latest_review_has_findings(state.get("review")),
        "review_has_blocking_findings": _latest_review_has_blocking_findings(state.get("review")),
        "review_response_done": bool(state.get("review_response_done")),
    }


def _normal_cto_action(value: str | None) -> str:
    aliases = {
        "implement": "develop",
        "implementation": "develop",
        "test": "review",
        "tests": "review",
        "review_implementation": "review",
        "agent_review": "review",
        "adjust": "review_response",
        "fix_review": "review_response",
        "respond_to_review": "review_response",
        "move_to_human_review": "human_review",
        "needs_user": "ask_user",
        "ask_questions": "ask_user",
        "stop": "block",
    }
    normalized = aliases.get((value or "").strip(), (value or "").strip())
    return normalized if normalized in CTO_ACTIONS else "block"


def _normal_cto_decision(raw: dict[str, Any] | None, fallback_action: str) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    action = _normal_cto_action(str(raw.get("next_action") or raw.get("action") or fallback_action))
    return {
        "next_action": action,
        "rationale": str(raw.get("rationale") or raw.get("summary") or f"Next action: {action}"),
        "instructions_for_worker": str(raw.get("instructions_for_worker") or raw.get("instructions") or ""),
        "questions_for_user": _as_string_list(raw.get("questions_for_user")),
        "risk_level": str(raw.get("risk_level") or "low"),
        "requires_human_input": bool(raw.get("requires_human_input", action == "ask_user")),
    }


def _deterministic_route_decision(work_item: WorkItem, state: WorkflowState) -> dict[str, Any]:
    action = "block"
    rationale = "Deterministic router selected the next workflow action."
    if not state.get("worktree_ready") and not work_item.worktree_path:
        action = "prepare_worktree"
        rationale = "Prepare an isolated worktree before any agent work."
    elif not state.get("plan"):
        action = "plan"
        rationale = "Ask Claude to plan before changing files."
    elif not _plan_is_actionable(state.get("plan")):
        if _plan_has_questions(state.get("plan")):
            action = "ask_user"
            rationale = "Require answers before the plan can become actionable."
        else:
            action, rationale = _route_to_plan_or_block(
                state,
                "Require an actionable plan before downstream work.",
                set(),
            )
    elif not state.get("plan_review"):
        action = "plan_review"
        rationale = "Have Codex review the plan before implementation."
    elif not _plan_review_allows_development(state.get("plan_review")):
        if _plan_review_needs_user(state.get("plan_review")):
            action = "ask_user"
            rationale = "Require user input before implementation."
        else:
            action, rationale = _route_to_plan_or_block(
                state,
                "Require Codex plan review approval before implementation.",
                set(),
            )
    elif state.get("questions_pending"):
        action = "ask_user"
        rationale = "The plan or plan review contains user questions."
    elif not state.get("developed"):
        action = "develop"
        rationale = "Plan is reviewed and no user questions are pending."
    elif not state.get("files_collected"):
        action = "collect_files"
        rationale = "Collect changed files after development."
    elif not state.get("review"):
        action = "review"
        rationale = "Have Codex review the implementation."
    elif _review_response_required(work_item, state.get("review")):
        action = "review_response"
        rationale = "Respond once to Codex review feedback before final review routing."
    elif _latest_review_has_blocking_findings(state.get("review")):
        action = "block"
        rationale = "Blocking findings remain after the review response pass."
    else:
        action = "human_review"
        rationale = "Agent review is ready for human decision after review response policy."
    return _normal_cto_decision({"next_action": action, "rationale": rationale}, action)


def _build_cto_prompt(db: Session, work_item: WorkItem, state: WorkflowState) -> str:
    return f"""
You are the CTO/supervisor agent for a local agentic project board.

Your job is to decide the next workflow action. You do not edit files directly.
Return ONLY JSON with this shape:
{{
  "next_action": "prepare_worktree | plan | plan_review | ask_user | develop | review_response | collect_files | review | human_review | block",
  "rationale": "why this is the correct next step",
  "instructions_for_worker": "specific instructions for the next worker, if any",
  "questions_for_user": ["question"],
  "risk_level": "low | medium | high",
  "requires_human_input": false
}}

Non-negotiable guardrails that the backend also enforces:
- Never mark a ticket Done. Only the human can approve Done.
- Never develop without an approved execution brief and isolated worktree.
- Never develop without an actionable plan and Codex plan review. The only exception to `ok` is a capped `revise` verdict after the single allowed plan revision has already been used.
- Treat Codex plan review verdict `revise` as a required replan while the planning revision budget remains.
- Only one planning revision is allowed after the initial plan. After that cap, choose `develop` for an actionable revised plan with remaining Codex `revise` concerns, `ask_user` if user input is required, or `block` if the plan is non-actionable or unsafe.
- Ask the user questions before implementation if required information is missing.
- After development, collect changed files exactly once before agent review.
- If `files_collected` is true and no implementation review exists, choose `review`, not `collect_files`.
- If an implementation review has blocking or medium/high/critical findings and the post-development revision cap is not reached, choose `review_response`, not `human_review`.
- Low non-blocking findings are human-review advisories; do not spend another agent pass on them by default.
- `review_response` is a focused Claude pass to evaluate feedback, follow existing code patterns, avoid over-engineering, and push back when reviewer feedback is not production-correct.
- After each `review_response`, collect files and run another implementation review before deciding the next action.
- Never run more than {POST_DEVELOPMENT_REVISION_LIMIT} post-development review response or adjustment rounds.
- Human review requires a completed implementation review with no blocking findings.
- Prefer the smallest safe next action.

Ticket #{work_item.id}: {work_item.title}
Status: {work_item.status.value}
Plan revisions used: {_plan_revision_count(state)}/{PLAN_REVISION_LIMIT}
Post-development revisions used: {work_item.review_round}/{_post_development_revision_limit(work_item)}
Brief approved: {bool(work_item.brief_approved_at)}

Execution brief:
{work_item.execution_brief or "No execution brief"}

Comments:
{_comments_for_prompt(db, work_item.id)}

Current graph state:
{json.dumps(_state_summary(state), indent=2)}

Plan:
{json.dumps(state.get("plan") or {}, indent=2)}

Plan Review:
{json.dumps(state.get("plan_review") or {}, indent=2)}

Implementation Review:
{json.dumps(state.get("review") or {}, indent=2)}
""".strip()


def run_cto_decision(db: Session, work_item: WorkItem, state: WorkflowState) -> dict[str, Any]:
    if _fake_agents_enabled() or _supervisor_routing_mode() != "llm":
        decision = _deterministic_route_decision(work_item, state)
        create_graph_event(
            db,
            work_item.id,
            "cto_decision",
            GRAPH_NODES["cto_decision"],
            "running",
            "Deterministic router is selecting the next action",
            current_agent_status="Development · routing",
        )
        create_graph_event(
            db,
            work_item.id,
            "cto_decision",
            GRAPH_NODES["cto_decision"],
            "output",
            f"Router selected `{decision['next_action']}`: {decision['rationale']}",
            payload_json={"chunk": json.dumps(decision, indent=2), "streams": ["stdout"]},
        )
        create_graph_event(
            db,
            work_item.id,
            "cto_decision",
            GRAPH_NODES["cto_decision"],
            "success",
            f"Router selected `{decision['next_action']}`",
            severity=EventSeverity.SUCCESS,
        )
        return decision

    prompt = _build_cto_prompt(db, work_item, state)
    run = _create_run(db, work_item.id, AgentType.SYSTEM, {"prompt": prompt, "phase": "cto_decision"})
    command = _cto_command(prompt)
    try:
        result = _run_agent_command(
            db,
            work_item,
            AgentRunRequest(
                node_id="cto_decision",
                node_label=GRAPH_NODES["cto_decision"],
                command=command,
                cwd=work_item.worktree_path or work_item.project.repo_path or ".",
                agent_run_id=run.id,
                timeout=_agent_timeout(),
                parse_claude_stream=_command_uses_claude_stream_json(command),
            ),
        )
    except WorkflowError as exc:
        _fail_run(db, run, str(exc))
        raise
    output_json = {
        "command": command[:-1],
        "stdout": _truncate(result.stdout),
        "stderr": _truncate(result.stderr),
        "structured_output": _truncate(result.structured_output),
        "parsed": _extract_json_object(result.structured_output or result.stdout or ""),
    }
    decision = _normal_cto_decision(output_json.get("parsed"), "block")
    output_json["normalized"] = decision
    if result.returncode != 0:
        _fail_run(db, run, "CTO decision command failed", output_json)
        raise WorkflowError((result.stderr or result.structured_output or result.stdout or "CTO decision command failed").strip())
    _complete_run(db, run, output_json)
    create_decision(
        db,
        work_item.id,
        f"CTO selected `{decision['next_action']}`: {decision['rationale']}",
        decision_type=DecisionType.IMPLEMENTATION_CHOICE,
        source=DecisionSource.SYSTEM,
        blocking=decision["next_action"] in {"ask_user", "block"},
        rationale=decision.get("instructions_for_worker"),
        agent_run_id=run.id,
    )
    return decision


def cto_decide_node(state: WorkflowState) -> WorkflowState:
    with SessionLocal() as db:
        work_item = db.get(WorkItem, state["work_item_id"])
        if work_item is None:
            return {**state, "guarded_action": "end", "blocked": True}
        step_count = int(state.get("step_count", 0)) + 1
        decision = run_cto_decision(db, work_item, {**state, "step_count": step_count})
        return {
            **state,
            "step_count": step_count,
            "cto_decision": decision,
            "action": decision["next_action"],
            "questions_pending": bool(decision.get("questions_for_user")) or bool(state.get("questions_pending")),
        }


def guardrails_node(state: WorkflowState) -> WorkflowState:
    with SessionLocal() as db:
        work_item = db.get(WorkItem, state["work_item_id"])
        if work_item is None:
            return {**state, "guarded_action": "end", "blocked": True}

        action = _normal_cto_action(state.get("action"))
        answered_question_keys = _answered_question_keys(db, work_item.id)
        reason = "Route action allowed."
        if int(state.get("step_count", 0)) > 40:
            action = "block"
            reason = "Guardrail stopped the workflow after too many supervisor steps."
        elif work_item.brief_approved_at is None:
            action = "block"
            reason = "Guardrail blocked work because the execution brief is not approved."
        elif action != "prepare_worktree" and not state.get("worktree_ready") and not work_item.worktree_path:
            action = "prepare_worktree"
            reason = "Guardrail requires an isolated worktree before agent work."
        elif action == "plan":
            override = _plan_action_override(state, answered_question_keys)
            if override is not None:
                action, reason = override
        elif action == "plan_review":
            if not state.get("plan"):
                action = "plan"
                reason = "Guardrail requires a plan before plan review."
            elif not _plan_is_actionable(state.get("plan")):
                if _plan_has_questions(state.get("plan"), answered_question_keys):
                    action = "ask_user"
                    reason = "Guardrail requires answers before the plan can be reviewed."
                else:
                    action, reason = _route_to_plan_or_block(
                        state,
                        "Guardrail requires an actionable plan before plan review.",
                        answered_question_keys,
                    )
            elif state.get("plan_review") and not _plan_review_allows_development(state.get("plan_review")):
                if _plan_review_needs_user(state.get("plan_review"), answered_question_keys):
                    action = "ask_user"
                    reason = "Guardrail requires user input before another plan review."
                else:
                    action, reason = _route_to_plan_or_block(
                        state,
                        "Guardrail requires plan revision before another plan review.",
                        answered_question_keys,
                    )
        elif action in DEVELOPMENT_GATED_ACTIONS:
            override = _development_gate_override(state, answered_question_keys)
            if override is not None:
                action, reason = override
            elif action == "develop" and state.get("developed"):
                if not state.get("files_collected"):
                    action = "collect_files"
                    reason = "Guardrail found development already complete, so changed files should be collected."
                elif not state.get("review"):
                    action = "review"
                    reason = "Guardrail found development already complete and files collected, so agent review should run."
                elif _review_response_required(work_item, state.get("review")):
                    action = "review_response"
                    reason = "Guardrail found review feedback requiring one response pass."
                elif _latest_review_has_blocking_findings(state.get("review")):
                    action = "block"
                    reason = _human_review_blocked_reason(state.get("review"))
                else:
                    action = "human_review"
                    reason = "Guardrail found development already complete and no blocking findings remain."
            elif action in {"review_response", "collect_files", "review", "adjust", "human_review"} and not state.get(
                "developed"
            ):
                action = "develop"
                reason = "Guardrail requires implementation before files, review response, review, or human review."
            elif action in {"review_response", "review", "adjust", "human_review"} and not state.get("files_collected"):
                action = "collect_files"
                reason = "Guardrail requires changed files to be collected before review."
            elif action == "collect_files":
                if not state.get("files_collected"):
                    reason = "Guardrail confirmed development is complete, so changed files should be collected."
                elif not state.get("review"):
                    action = "review"
                    reason = "Guardrail found changed files already collected, so agent review should run next."
                elif _review_response_required(work_item, state.get("review")):
                    action = "review_response"
                    reason = "Guardrail requires one focused review feedback response before final review routing."
                elif _latest_review_has_blocking_findings(state.get("review")):
                    action = "block"
                    reason = _human_review_blocked_reason(state.get("review"))
                else:
                    action = "human_review"
                    reason = "Guardrail found files and review already complete, so human review should run next."
            elif action == "review_response":
                if not state.get("review"):
                    action = "review"
                    reason = "Guardrail requires an implementation review before review response."
                elif not _latest_review_has_findings(state.get("review")):
                    action = "human_review"
                    reason = "Guardrail found no review findings requiring a review response."
                elif work_item.review_round >= _post_development_revision_limit(work_item):
                    action = "block" if _latest_review_has_blocking_findings(state.get("review")) else "human_review"
                    reason = "Guardrail allows no more than two review response passes before CTO final routing."
            elif action == "adjust":
                if not state.get("review"):
                    action = "review"
                    reason = "Guardrail requires a review before adjustment."
                elif _review_response_required(work_item, state.get("review")):
                    action = "review_response"
                    reason = "Guardrail converts adjustment to a review feedback response pass."
                elif _latest_review_has_blocking_findings(state.get("review")):
                    action = "block"
                    reason = "Guardrail blocked work because blocking findings remain after review response."
                else:
                    action = "human_review"
                    reason = "Guardrail found no findings requiring another response pass."
            elif action == "human_review":
                if not state.get("review"):
                    action = "review"
                    reason = "Guardrail requires agent review before human review."
                elif _review_response_required(work_item, state.get("review")):
                    action = "review_response"
                    reason = "Guardrail requires one focused review feedback response before human review."
                elif _latest_review_has_blocking_findings(state.get("review")):
                    action = "block"
                    reason = _human_review_blocked_reason(state.get("review"))
        elif action == "ask_user" and not _questions_for_human_input(
            state.get("plan") or {}, state.get("plan_review") or {}, answered_question_keys
        ):
            override = _development_gate_override(state, answered_question_keys)
            if override is not None:
                action, reason = override
            elif not state.get("developed"):
                action = "develop"
                reason = "Guardrail found no pending questions, so development can continue."
            elif not state.get("files_collected"):
                action = "collect_files"
                reason = "Guardrail found no pending questions, so changed files should be collected."
            elif not state.get("review"):
                action = "review"
                reason = "Guardrail found no pending questions, so agent review should run."
            elif _review_response_required(work_item, state.get("review")):
                action = "review_response"
                reason = "Guardrail found review feedback requiring one response pass."
            elif _latest_review_has_blocking_findings(state.get("review")):
                action = "block"
                reason = _human_review_blocked_reason(state.get("review"))
            else:
                action = "human_review"
                reason = "Guardrail found no pending questions and no blocking findings."

        create_graph_event(
            db,
            work_item.id,
            "guardrails",
            GRAPH_NODES["guardrails"],
            "running",
            "Validating CTO decision against workflow guardrails",
            current_agent_status="Development · guardrails",
        )
        create_graph_event(
            db,
            work_item.id,
            "guardrails",
            GRAPH_NODES["guardrails"],
            "success",
            f"Guardrails routed to `{action}`. {reason}",
            severity=EventSeverity.SUCCESS if action != "block" else EventSeverity.WARNING,
            payload_json={
                "action": action,
                "reason": reason,
                "blocking_finding_titles": _blocking_finding_titles(state.get("review")),
            },
        )
        return {**state, "guarded_action": action, "guardrail_reason": reason}


def route_guarded_action(state: WorkflowState) -> str:
    action = state.get("guarded_action", "block")
    return action if action in CTO_ACTIONS else "block"


def prepare_worktree_node(state: WorkflowState) -> WorkflowState:
    with SessionLocal() as db:
        work_item = db.get(WorkItem, state["work_item_id"])
        if work_item is None:
            return {**state, "blocked": True, "block_reason": "Work item not found"}
        create_graph_event(
            db,
            work_item.id,
            "prepare_worktree",
            GRAPH_NODES["prepare_worktree"],
            "running",
            "Preparing isolated git worktree",
            current_agent_status="Prepare Worktree · running",
        )
        try:
            ensure_worktree(db, work_item)
        except Exception as exc:
            create_graph_event(
                db,
                work_item.id,
                "prepare_worktree",
                GRAPH_NODES["prepare_worktree"],
                "error",
                f"Worktree preparation failed: {exc}",
                severity=EventSeverity.ERROR,
                current_agent_status="Prepare Worktree · failed",
            )
            raise
        create_graph_event(
            db,
            work_item.id,
            "prepare_worktree",
            GRAPH_NODES["prepare_worktree"],
            "success",
            "Isolated git worktree is ready",
            severity=EventSeverity.SUCCESS,
            payload_json={"worktree_path": work_item.worktree_path, "branch_name": work_item.branch_name},
        )
        return {**state, "worktree_ready": True}


def plan_node(state: WorkflowState) -> WorkflowState:
    with SessionLocal() as db:
        work_item = db.get(WorkItem, state["work_item_id"])
        if work_item is None:
            return {**state, "blocked": True, "block_reason": "Work item not found"}
        plan = run_claude_plan(db, work_item, state.get("plan_review"))
        questions_pending = bool(plan.get("questions_for_user"))
        plan_revision_count = _plan_revision_count(state) + (1 if state.get("plan") else 0)
        return {
            **state,
            "plan": plan,
            "plan_revision_count": plan_revision_count,
            "plan_review": {},
            "questions_pending": questions_pending,
        }


def plan_review_node(state: WorkflowState) -> WorkflowState:
    with SessionLocal() as db:
        work_item = db.get(WorkItem, state["work_item_id"])
        if work_item is None:
            return {**state, "blocked": True, "block_reason": "Work item not found"}
        review = run_codex_plan_review(db, work_item, state.get("plan") or {})
        questions_pending = bool(
            _questions_for_human_input(
                state.get("plan") or {},
                review,
                _answered_question_keys(db, work_item.id),
            )
        )
        return {**state, "plan_review": review, "questions_pending": questions_pending}


def questions_node(state: WorkflowState) -> WorkflowState:
    plan = state.get("plan") or {}
    review = state.get("plan_review") or {}
    with SessionLocal() as db:
        work_item = db.get(WorkItem, state["work_item_id"])
        if work_item is None:
            return {**state, "blocked": True, "block_reason": "Work item not found"}
        questions = _questions_for_human_input(plan, review, _answered_question_keys(db, work_item.id))
        if not questions:
            create_graph_event(
                db,
                work_item.id,
                "questions",
                GRAPH_NODES["questions"],
                "skipped",
                "No user questions; continuing to development",
                severity=EventSeverity.SUCCESS,
            )
            return {**state, "questions_pending": False}

    answer = interrupt(
        {
            "type": "questions",
            "title": "Agents need your input before development continues",
            "questions": questions,
        }
    )
    answer_text = str(answer.get("answer") if isinstance(answer, dict) else answer).strip()
    with SessionLocal() as db:
        work_item = db.get(WorkItem, state["work_item_id"])
        if work_item is None:
            return {**state, "blocked": True, "block_reason": "Work item not found"}
        work_item.status = WorkItemStatus.IN_DEVELOPMENT
        work_item.current_agent_status = "Development · answer received"
        db.commit()
        create_graph_event(
            db,
            work_item.id,
            "questions",
            GRAPH_NODES["questions"],
            "success",
            "Human answered pending questions; continuing workflow",
            severity=EventSeverity.SUCCESS,
            payload_json={"answered": True},
            current_agent_status="Development · answer received",
        )
    return {**state, "questions_pending": False, "human_answer": answer_text}


def develop_node(state: WorkflowState) -> WorkflowState:
    while True:
        with SessionLocal() as db:
            work_item = db.get(WorkItem, state["work_item_id"])
            if work_item is None:
                return {**state, "blocked": True, "block_reason": "Work item not found"}
            if not work_item.project.agent_write_access_enabled:
                payload = _permission_request_payload(work_item)
            else:
                payload = None

        if payload is not None:
            grant = interrupt(payload)
            granted = bool(grant.get("granted") if isinstance(grant, dict) else grant)
            if not granted:
                return {**state, "blocked": True, "block_reason": "Claude write permission was not granted"}
            continue

        with SessionLocal() as db:
            work_item = db.get(WorkItem, state["work_item_id"])
            if work_item is None:
                return {**state, "blocked": True, "block_reason": "Work item not found"}
            try:
                run = run_claude(db, work_item, state.get("plan"), state.get("plan_review"))
            except WorkflowPermissionRequired as exc:
                grant = interrupt(exc.payload)
                granted = bool(grant.get("granted") if isinstance(grant, dict) else grant)
                if not granted:
                    return {**state, "blocked": True, "block_reason": "Claude write permission was not granted"}
                continue
            return {**state, "developed": True, "claude_run_id": run.id}


def collect_files_node(state: WorkflowState) -> WorkflowState:
    with SessionLocal() as db:
        work_item = db.get(WorkItem, state["work_item_id"])
        if work_item is None:
            return {**state, "blocked": True, "block_reason": "Work item not found"}
        collect_file_changes(db, work_item, state.get("claude_run_id"))
        return {**state, "files_collected": True}


def review_node(state: WorkflowState) -> WorkflowState:
    with SessionLocal() as db:
        work_item = db.get(WorkItem, state["work_item_id"])
        if work_item is None:
            return {**state, "blocked": True, "block_reason": "Work item not found"}
        work_item.status = WorkItemStatus.AGENT_REVIEW
        work_item.current_agent_status = "Development · agent review"
        db.commit()
        create_event(
            db,
            work_item.id,
            "agent_review_started",
            "Moved to Agent Review",
            current_agent_status="Development · agent review",
        )
        review = run_codex_review(db, work_item)
        return {**state, "review": review}


def review_response_node(state: WorkflowState) -> WorkflowState:
    with SessionLocal() as db:
        work_item = db.get(WorkItem, state["work_item_id"])
        if work_item is None:
            return {**state, "blocked": True, "block_reason": "Work item not found"}
        if work_item.review_round >= _post_development_revision_limit(work_item):
            return {
                **state,
                "blocked": True,
                "block_reason": "Review response revision limit reached",
            }
        work_item.review_round += 1
        work_item.status = WorkItemStatus.IN_DEVELOPMENT
        work_item.current_agent_status = f"Development · review response round {work_item.review_round}"
        db.commit()
        create_graph_event(
            db,
            work_item.id,
            "review_response",
            GRAPH_NODES["review_response"],
            "running",
            f"Review response round {work_item.review_round} started",
            severity=EventSeverity.WARNING,
            payload_json={"review_round": work_item.review_round},
            current_agent_status=f"Development · review response round {work_item.review_round}",
        )
        create_event(
            db,
            work_item.id,
            "review_response_started",
            "Codex review feedback sent to Claude for a focused response pass",
            severity=EventSeverity.WARNING,
            current_agent_status=f"Development · review response round {work_item.review_round}",
        )
        run = run_claude(
            db,
            work_item,
            state.get("plan"),
            state.get("plan_review"),
            review_feedback=state.get("review"),
            node_id="review_response",
        )
        return {
            **state,
            "developed": True,
            "files_collected": False,
            "review": {},
            "review_response_done": True,
            "claude_run_id": run.id,
        }


def adjust_node(state: WorkflowState) -> WorkflowState:
    with SessionLocal() as db:
        work_item = db.get(WorkItem, state["work_item_id"])
        if work_item is None:
            return {**state, "blocked": True, "block_reason": "Work item not found"}
        if work_item.review_round >= _post_development_revision_limit(work_item):
            return {**state, "blocked": True, "block_reason": "Post-development revision limit reached"}
        work_item.review_round += 1
        work_item.status = WorkItemStatus.IN_DEVELOPMENT
        work_item.current_agent_status = f"Development · adjustment round {work_item.review_round}"
        db.commit()
        create_graph_event(
            db,
            work_item.id,
            "adjust",
            GRAPH_NODES["adjust"],
            "running",
            f"Adjustment round {work_item.review_round} started",
            severity=EventSeverity.WARNING,
            payload_json={"review_round": work_item.review_round},
            current_agent_status=f"Development · adjustment round {work_item.review_round}",
        )
        create_event(
            db,
            work_item.id,
            "revision_started",
            f"Blocking findings found; starting adjustment round {work_item.review_round}",
            severity=EventSeverity.WARNING,
            current_agent_status=f"Development · adjustment round {work_item.review_round}",
        )
        return {
            **state,
            "developed": False,
            "files_collected": False,
            "review": {},
        }


def human_review_node(state: WorkflowState) -> WorkflowState:
    with SessionLocal() as db:
        work_item = db.get(WorkItem, state["work_item_id"])
        if work_item is None:
            return {**state, "blocked": True, "block_reason": "Work item not found"}
        work_item.status = WorkItemStatus.HUMAN_REVIEW
        work_item.current_agent_status = "Review · waiting for human approval"
        db.commit()
        create_graph_event(
            db,
            work_item.id,
            "human_review",
            GRAPH_NODES["human_review"],
            "running",
            "Waiting for human approval",
            severity=EventSeverity.SUCCESS,
            current_agent_status="Review · waiting for human approval",
        )
        create_event(
            db,
            work_item.id,
            "moved_to_human_review",
            "Moved to Human Review by route decision",
            severity=EventSeverity.SUCCESS,
            current_agent_status="Review · waiting for human approval",
        )
        return {**state, "guarded_action": "end"}


def block_node(state: WorkflowState) -> WorkflowState:
    with SessionLocal() as db:
        work_item = db.get(WorkItem, state["work_item_id"])
        if work_item is None:
            return {**state, "blocked": True, "block_reason": "Work item not found"}
        reason = state.get("block_reason") or state.get("guardrail_reason") or "Workflow router blocked the workflow."
        work_item.status = WorkItemStatus.BLOCKED
        work_item.current_agent_status = f"Development · blocked: {reason}"
        db.commit()
        create_graph_event(
            db,
            work_item.id,
            "guardrails",
            GRAPH_NODES["guardrails"],
            "error",
            reason,
            severity=EventSeverity.ERROR,
            current_agent_status=f"Development · blocked: {reason}",
        )
        create_event(
            db,
            work_item.id,
            "failed",
            reason,
            severity=EventSeverity.ERROR,
            current_agent_status=f"Development · blocked: {reason}",
        )
        return {**state, "blocked": True, "block_reason": reason}


def build_agentic_workflow_graph(checkpointer=None):
    graph = StateGraph(WorkflowState)
    graph.add_node("cto_decide", cto_decide_node)
    graph.add_node("guardrails", guardrails_node)
    graph.add_node("prepare_worktree", prepare_worktree_node)
    graph.add_node("plan", plan_node)
    graph.add_node("plan_review", plan_review_node)
    graph.add_node("ask_user", questions_node)
    graph.add_node("develop", develop_node)
    graph.add_node("review_response", review_response_node)
    graph.add_node("collect_files", collect_files_node)
    graph.add_node("review", review_node)
    graph.add_node("adjust", adjust_node)
    graph.add_node("human_review", human_review_node)
    graph.add_node("block", block_node)

    graph.add_edge(START, "cto_decide")
    graph.add_edge("cto_decide", "guardrails")
    graph.add_conditional_edges(
        "guardrails",
        route_guarded_action,
        {
            "prepare_worktree": "prepare_worktree",
            "plan": "plan",
            "plan_review": "plan_review",
            "ask_user": "ask_user",
            "develop": "develop",
            "review_response": "review_response",
            "collect_files": "collect_files",
            "review": "review",
            "adjust": "adjust",
            "human_review": "human_review",
            "block": "block",
        },
    )
    for node in [
        "prepare_worktree",
        "plan",
        "plan_review",
        "develop",
        "review_response",
        "collect_files",
        "review",
        "adjust",
    ]:
        graph.add_edge(node, "cto_decide")
    graph.add_edge("ask_user", "cto_decide")
    graph.add_edge("human_review", END)
    graph.add_edge("block", END)
    return graph.compile(checkpointer=checkpointer)


def _interrupt_payload(interrupt_value: Any) -> dict[str, Any]:
    if isinstance(interrupt_value, dict):
        return interrupt_value
    return {"type": "input", "message": str(interrupt_value)}


def _chunk_interrupts(chunk: dict[str, Any]) -> tuple[Any, ...]:
    interrupts = chunk.get("__interrupt__")
    if isinstance(interrupts, tuple):
        return interrupts
    return ()


def _persist_workflow_interrupt(
    db: Session, work_item_id: int, thread_id: str, graph_interrupt: Any
) -> None:
    work_item = db.get(WorkItem, work_item_id)
    if work_item is None:
        return
    interrupt_id = str(getattr(graph_interrupt, "id", ""))
    payload = _interrupt_payload(getattr(graph_interrupt, "value", None))
    interrupt_type = str(payload.get("type") or "input")
    existing = db.scalar(
        select(WorkflowInterrupt).where(
            WorkflowInterrupt.work_item_id == work_item_id,
            WorkflowInterrupt.langgraph_interrupt_id == interrupt_id,
        )
    )
    if existing is not None:
        return

    db.query(WorkflowInterrupt).filter(
        WorkflowInterrupt.work_item_id == work_item_id,
        WorkflowInterrupt.status == WorkflowInterruptStatus.PENDING,
    ).update({WorkflowInterrupt.status: WorkflowInterruptStatus.CANCELLED})

    db.add(
        WorkflowInterrupt(
            work_item_id=work_item_id,
            workflow_thread_id=thread_id,
            langgraph_interrupt_id=interrupt_id,
            interrupt_type=interrupt_type,
            status=WorkflowInterruptStatus.PENDING,
            payload_json=payload,
        )
    )
    work_item.status = WorkItemStatus.BLOCKED
    current_status = (
        "Development · Claude needs write permission"
        if interrupt_type == "permission_request"
        else "Development · waiting for your answer"
    )
    work_item.current_agent_status = current_status
    db.commit()

    questions = [str(question).strip() for question in payload.get("questions", []) if str(question).strip()]
    if questions:
        body = "Agents need your input before development continues:\n\n" + "\n".join(
            f"- {question}" for question in questions
        )
    elif interrupt_type == "permission_request":
        body = str(
            payload.get("message")
            or "Claude needs permission to edit this project's isolated worktree before implementation can continue."
        )
    else:
        body = str(payload.get("message") or payload.get("title") or "Agents need your input.")
    node_id = "claude_development" if interrupt_type == "permission_request" else "questions"
    event_message = "Claude is waiting for write permission" if interrupt_type == "permission_request" else "Agents are waiting for your answer"
    create_comment(db, work_item_id, body, author_type=CommentAuthorType.SYSTEM)
    create_graph_event(
        db,
        work_item_id,
        node_id,
        GRAPH_NODES[node_id],
        "running",
        event_message,
        severity=EventSeverity.WARNING,
        payload_json=payload,
        current_agent_status=current_status,
    )
    create_event(
        db,
        work_item_id,
        "permission_required" if interrupt_type == "permission_request" else "human_input_required",
        event_message if interrupt_type == "permission_request" else "Workflow paused for human input",
        severity=EventSeverity.WARNING,
        current_agent_status=current_status,
    )


def _stream_workflow(work_item_id: int, graph_input: WorkflowState | Command | None) -> None:
    with SessionLocal() as db:
        work_item = db.get(WorkItem, work_item_id)
        if work_item is None:
            return
        thread_id = _ensure_workflow_thread_id(db, work_item)

    with _workflow_checkpointer() as checkpointer:
        workflow_graph = build_agentic_workflow_graph(checkpointer)
        for chunk in workflow_graph.stream(graph_input, config=cast(Any, _workflow_config(thread_id))):
            interrupts = _chunk_interrupts(chunk)
            if not interrupts:
                continue
            with SessionLocal() as db:
                _persist_workflow_interrupt(db, work_item_id, thread_id, interrupts[0])
            return


def execute_workflow(work_item_id: int) -> None:
    try:
        with SessionLocal() as db:
            work_item = db.get(WorkItem, work_item_id)
            if work_item is None:
                return
            validate_ready_for_implementation(work_item)
            _ensure_workflow_thread_id(db, work_item)
            work_item.status = WorkItemStatus.IN_DEVELOPMENT
            work_item.current_agent_status = "Implementation starting"
            db.commit()
            create_event(
                db,
                work_item.id,
                "workflow_started",
                "Implementation workflow started",
                current_agent_status="Implementation starting",
            )
        _stream_workflow(work_item_id, {"work_item_id": work_item_id, "step_count": 0})
    except WorkflowCancelled:
        return
    except Exception as exc:  # noqa: BLE001 - background task must persist failures.
        with SessionLocal() as db:
            work_item = db.get(WorkItem, work_item_id)
            if work_item is None:
                return
            failure_message = _workflow_failure_message("Workflow failed", exc)
            work_item.status = WorkItemStatus.BLOCKED
            work_item.current_agent_status = "Blocked · workflow failed"
            db.commit()
            create_event(
                db,
                work_item_id,
                "failed",
                failure_message,
                severity=EventSeverity.ERROR,
                current_agent_status="Blocked · workflow failed",
            )


def resume_workflow_with_payload(work_item_id: int, resume_payload: dict[str, Any], event_message: str) -> None:
    try:
        with SessionLocal() as db:
            work_item = db.get(WorkItem, work_item_id)
            if work_item is None:
                return
            validate_ready_for_implementation(work_item)
            if not work_item.workflow_thread_id:
                raise WorkflowError("Cannot resume workflow without a LangGraph thread")
            work_item.status = WorkItemStatus.IN_DEVELOPMENT
            work_item.current_agent_status = "Implementation resuming"
            db.commit()
            create_event(
                db,
                work_item.id,
                "workflow_resumed",
                event_message,
                current_agent_status="Implementation resuming",
            )
        _stream_workflow(work_item_id, Command(resume=resume_payload))
    except WorkflowCancelled:
        return
    except Exception as exc:  # noqa: BLE001 - background task must persist failures.
        with SessionLocal() as db:
            work_item = db.get(WorkItem, work_item_id)
            if work_item is None:
                return
            failure_message = _workflow_failure_message("Workflow resume failed", exc)
            work_item.status = WorkItemStatus.BLOCKED
            work_item.current_agent_status = "Blocked · workflow resume failed"
            db.commit()
            create_event(
                db,
                work_item_id,
                "failed",
                failure_message,
                severity=EventSeverity.ERROR,
                current_agent_status="Blocked · workflow resume failed",
            )


def resume_workflow(work_item_id: int, answer: str) -> None:
    resume_workflow_with_payload(
        work_item_id,
        {"answer": answer},
        "Implementation workflow resumed from human input",
    )


def continue_workflow(work_item_id: int) -> None:
    try:
        with SessionLocal() as db:
            work_item = db.get(WorkItem, work_item_id)
            if work_item is None:
                return
            validate_ready_for_implementation(work_item)
            if not work_item.workflow_thread_id:
                raise WorkflowError("Cannot resume workflow without a LangGraph thread")
            work_item.status = WorkItemStatus.IN_DEVELOPMENT
            work_item.current_agent_status = "Implementation resuming"
            db.commit()
            create_event(
                db,
                work_item.id,
                "workflow_resumed",
                "Implementation workflow resumed from last checkpoint",
                current_agent_status="Implementation resuming",
            )
        _stream_workflow(work_item_id, None)
    except WorkflowCancelled:
        return
    except Exception as exc:  # noqa: BLE001 - background task must persist failures.
        with SessionLocal() as db:
            work_item = db.get(WorkItem, work_item_id)
            if work_item is None:
                return
            failure_message = _workflow_failure_message("Workflow resume failed", exc)
            work_item.status = WorkItemStatus.BLOCKED
            work_item.current_agent_status = "Blocked · workflow resume failed"
            db.commit()
            create_event(
                db,
                work_item_id,
                "failed",
                failure_message,
                severity=EventSeverity.ERROR,
                current_agent_status="Blocked · workflow resume failed",
            )


def reject_and_restart(work_item_id: int, comment: str) -> None:
    with SessionLocal() as db:
        work_item = db.get(WorkItem, work_item_id)
        if work_item is None:
            return
        create_comment(db, work_item_id, comment, author_type=CommentAuthorType.HUMAN)
        create_decision(
            db,
            work_item_id,
            "Human rejected the result and requested revision.",
            decision_type=DecisionType.HUMAN_OVERRIDE,
            source=DecisionSource.HUMAN,
            blocking=True,
            rationale=comment,
        )
    execute_workflow(work_item_id)
