# Agentic Project Board MVP

Local single-user project board built from `agentic_project_board_frd.md`.

## What Is Included

- FastAPI backend with SQLAlchemy models for projects, work items, comments, events, runs, findings, decisions, tests, and file changes.
- Postgres persistence with app-database-only safety checks and automatic app table creation on backend startup.
- React/Vite frontend using the provided Kanban prototype's visual direction.
- Server-Sent Events for persisted live ticket activity.
- Git worktree isolation per ticket run.
- Worktree root is optional; if omitted the backend uses `~/.agentic-project-board/worktrees/project-{id}`.
- Configurable local `claude` and `codex` subprocess wrappers.
- Bounded Claude/Codex revision loop and human-only Done approval.

## Backend Setup

Create and use the Python virtual environment from the repository root:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e "backend[dev]"
```

Create a Postgres database if you have not already:

```bash
createdb -h 127.0.0.1 kanban
```

Set the database URL if your local credentials differ:

```bash
export DATABASE_URL="postgresql+psycopg://postgres@127.0.0.1:5432/kanban"
export EXPECTED_DATABASE_NAME="kanban"
```

The backend refuses to start if `DATABASE_URL` points at any Postgres database other than `EXPECTED_DATABASE_NAME`. It does not create databases or connect to the maintenance `postgres` database.

Run the backend:

```bash
uvicorn app.main:app --reload --app-dir backend
```

The backend listens on `http://127.0.0.1:8000` by default.

## Frontend Setup

```bash
cd frontend
npm install
npm run dev
```

The frontend listens on `http://127.0.0.1:5173`.

## Agent Commands

Default model policy:

```bash
CTO_MODEL="opus"
CTO_EFFORT="high"
CLAUDE_PLANNING_MODEL="opus"
CLAUDE_PLANNING_EFFORT="xhigh"
CODEX_PLANNING_MODEL="gpt-5.5"
CODEX_PLANNING_EFFORT="high"

USE_ECC_PLAN_COMMAND=1
CLAUDE_PLAN_SLASH_COMMAND="/everything-claude-code:plan"

CLAUDE_BUILD_MODEL="opus"
CLAUDE_BUILD_EFFORT="high"
CLAUDE_BUILD_AGENT="kanban-builder"
CLAUDE_BUILD_PERMISSION_MODE="acceptEdits"
CODEX_BUILD_MODEL="gpt-5.5"
CODEX_BUILD_EFFORT="high"
```

The CTO and build agents run at high effort. Claude planning runs at xhigh effort and uses the ECC plan slash command by default, then retries with the local command text embedded if the slash command does not produce structured JSON. Codex planning/review uses high effort.

Claude implementation runs through the managed `kanban-builder` agent with `acceptEdits` scoped to the generated isolated worktree. Project Settings must explicitly enable write access for isolated worktrees before implementation can run.

Override full commands if your local CLI needs exact model IDs:

```bash
CTO_COMMAND="claude -p --model opus --effort high"
CLAUDE_PLAN_COMMAND="claude -p --model opus --effort xhigh --permission-mode plan"
CODEX_PLAN_REVIEW_COMMAND='codex exec --model gpt-5.5 -c model_reasoning_effort="high" --sandbox read-only'
CLAUDE_BUILD_COMMAND="claude -p --model opus --effort high --permission-mode acceptEdits"
CODEX_REVIEW_COMMAND='codex exec --model gpt-5.5 -c model_reasoning_effort="high" --sandbox read-only'
```

The CTO command runs the supervisor agent. It returns a structured next-action decision, then backend guardrails validate that decision before any worker runs.

Override them if your local CLI invocation differs. For a workflow smoke test without launching agents:

```bash
export AGENTIC_FAKE_AGENTS=1
```

## Running Tests

```bash
source .venv/bin/activate
pytest backend
```

Frontend production build:

```bash
cd frontend
npm run build
```
