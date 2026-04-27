# Backend Improvement Plan

## Constraints

- Keep Claude CLI-backed through `claude -p` to reuse the existing Claude subscription.
- Keep Codex CLI-backed for now.
- Use LangGraph more deeply for orchestration, checkpointing, interrupts, and streaming.
- Avoid migrating agent execution to paid SDK APIs unless explicitly revisited.

## Current State

- Backend uses FastAPI, SQLAlchemy, and LangGraph.
- Claude/Codex execution is CLI-backed through custom subprocess runners.
- LangGraph is used for graph structure and interrupts, but lifecycle events are mostly custom `AgentEvent` rows.
- `workflow.py` mixes prompts, routing, subprocess orchestration, artifact parsing, DB persistence, and graph node definitions.
- Frontend consumes custom SSE events and reconstructs workflow state from generic payloads.

## Proposed State

- CLI runners remain the execution backend.
- LangGraph owns workflow lifecycle, routing, checkpointing, interrupts, and stream structure.
- CLI runners become isolated graph-node implementations.
- Backend persists a normalized projection of LangGraph stream events.
- UI receives AI Elements-friendly events: tasks, artifacts, terminal chunks, human-input requests, and state updates.

## Phase 1: Stabilize Behavior

- Fix human rejection so it starts a fresh workflow thread or clears stale LangGraph state.
- Make work-item SSE resumable with `Last-Event-ID`, matching project SSE.
- Remove unused workflow paths only after coverage confirms they are dead.

Verification:

- `pytest backend`
- Fake-agent smoke test from ticket creation to Human Review to rejection and rerun.
- SSE reconnect test for work-item streams.

## Phase 2: Extract CLI Runner Boundary

- Move command construction and subprocess execution out of `workflow.py`.
- Add explicit `ClaudeCliRunner` and `CodexCliRunner` abstractions.
- Preserve existing CLI auth/subscription behavior.
- Standardize runner output shape across Claude and Codex.

Verification:

- Existing command tests continue passing.
- Unit tests cover Claude stream-json parsing through the runner interface.
- Tests confirm no SDK API keys are required.

## Phase 3: Add Typed Artifacts

- Define Pydantic models for plan, plan review, implementation artifact, implementation review, findings, and decisions.
- Keep JSON extraction for CLI output, but validate into typed models immediately.
- Store normalized artifact data consistently in `AgentRun.output_json`.

Verification:

- Tests for valid JSON, fenced JSON, malformed JSON, and missing required fields.
- Tests confirm clean user-visible failures and no internal transcript leakage.

## Phase 4: Make LangGraph Streaming First-Class

- Use LangGraph `version="v2"` stream output.
- Prefer `tasks`, `updates`, and `custom` stream modes.
- Use `get_stream_writer()` inside nodes for custom progress, artifacts, and terminal chunks.
- Persist `AgentEvent` as a projection of LangGraph stream parts.

Verification:

- Unit tests for stream-part to `AgentEvent` projection.
- Fake workflow asserts node lifecycle events are emitted.
- Interrupt tests prove questions and permission requests remain resumable.

## Phase 5: Simplify Routing

- Keep deterministic routing as default.
- Move simple route decisions into LangGraph conditional edges or node-returned `Command`.
- Keep optional LLM supervisor only if needed, with typed output.
- Remove duplicate routing functions after migration.

Verification:

- Graph-level route tests for plan revision cap, review response cap, blocking findings, and Human Review gating.
- Fake-agent full workflow scenarios for pass, needs-user, permission-request, review-fail, and review-pass.

## Phase 6: Add AI Elements-Friendly Stream Contract

Introduce a normalized workflow stream shape:

```ts
type WorkflowStreamEvent =
  | { type: "task"; taskId: string; title: string; status: "pending" | "running" | "completed" | "error"; detail?: string }
  | { type: "artifact"; artifactType: "plan" | "plan_review" | "implementation" | "implementation_review"; data: object; text?: string }
  | { type: "terminal"; runId: number | null; stream: "stdout" | "stderr"; chunk: string }
  | { type: "human_input"; inputType: "questions" | "permission_request"; payload: object }
  | { type: "state"; workItem: object }
```

- Keep existing endpoints temporarily.
- Add a versioned stream endpoint for the normalized contract.
- Frontend can map these events directly to AI Elements components.

Verification:

- Contract tests for every event variant.
- Fake workflow renders task progress and artifacts without parsing raw `payload_json`.

## Phase 7: Cleanup And DRY

- Centralize truncation, sanitization, slugification, and string-list normalization.
- Move prompts into dedicated modules.
- Move Git/worktree operations into a dedicated module.
- Move stream/event projection into a dedicated module.
- Keep cleanup incremental and behavior-preserving.

Verification:

- `pytest backend`
- `ruff check backend`
- Fake-agent workflow smoke test.
- One real CLI smoke test with Claude/Codex subscriptions.
