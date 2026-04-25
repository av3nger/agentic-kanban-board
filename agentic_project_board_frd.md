# Functional Requirements Document — Lean MVP Agentic Project Board

## 1. Purpose

Build a local-first project board that lets a single operator manage software tasks, approve an execution brief, run Claude Code to implement the task, run Codex CLI to review the work, inspect live agent activity, discuss the ticket, review agent decisions, and approve or reject the final result.

This MVP intentionally avoids the larger platform features until the core loop works.

The core loop is:

```txt
Project → Ticket → Approved Brief → Claude Implements → Codex Reviews → Human Approves/Rejects
```

The MVP proves whether an agent-assisted development board is actually useful before adding FRD import, retainer automation, project blueprints, repo scanning, advanced dashboards, or Deep Agents.

---

## 2. Product Summary

The application is a local single-user system.

The operator can:

- create projects
- configure a repository path, base branch, and test command
- create tickets manually
- write or generate a simple execution brief
- approve a ticket for development
- start Claude implementation from the board
- see live agent activity on the card and ticket
- run tests
- send the result to Codex for review
- see structured review findings
- see a short decision overview for the ticket
- discuss the ticket through comments
- approve the ticket as Done or reject it back to development

The MVP does not require an FRD.

---

## 3. MVP Design Rules

1. Do not build the full platform first.
2. Do not require FRD import.
3. Do not require project blueprints.
4. Do not require retainer automation.
5. Do not use Deep Agents in the MVP.
6. Use simple explicit workflow states.
7. A ticket cannot enter development until it has an approved execution brief.
8. Claude is the implementation worker.
9. Codex is the review worker.
10. Agents must work in an isolated git worktree.
11. Agent activity must be visible live on the ticket.
12. Agent decisions must be summarised on the ticket.
13. Human approval is required before a ticket is Done.
14. Store all useful logs, events, summaries, review findings, file changes, and decisions.
15. Prefer working end-to-end behavior over comprehensive modelling.

---

## 4. Recommended Stack

### Frontend

- React
- TypeScript
- Vite
- TanStack Query
- dnd-kit for drag/drop Kanban
- shadcn/ui or simple local component primitives
- Server-Sent Events for live ticket updates

### Backend

- FastAPI
- Python 3.12+
- Pydantic v2
- SQLAlchemy 2.x or SQLModel
- Alembic
- Postgres
- Redis optional for queueing; can be skipped in the earliest local version if background execution is handled simply

### Orchestration

For MVP, use a simple service-layer workflow first.

LangGraph may be introduced once the basic flow works, but the MVP should not be blocked on building a sophisticated graph runtime.

Initial workflow can be explicit Python services:

```txt
start_implementation(work_item_id)
run_claude(work_item_id)
run_tests(work_item_id)
run_codex_review(work_item_id)
route_after_review(work_item_id)
```

### Agent Workers

- Claude Code / Claude Agent SDK for implementation
- Codex CLI for review
- subprocess wrapper around CLI tools for MVP
- structured output parsing where possible

### Repository Isolation

- one ticket run = one branch
- one ticket run = one git worktree
- no direct changes to main working tree

---

## 5. Scope

### In Scope

- local single-user operation
- project creation and settings
- manual ticket creation
- Kanban board
- ticket detail view
- simple execution brief
- approve ticket for development
- git branch/worktree creation
- Claude implementation worker
- test runner
- Codex review worker
- bounded Claude/Codex revision loop
- live agent events
- ticket discussion/comments
- review findings
- agent decision summary
- file change list
- human approve/reject
- retry failed/cancelled run in a simple way

### Out of Scope for MVP

- FRD import
- project blueprints
- retainer-specific billing/scope automation
- Deep Agents
- advanced planning agents
- repo-wide architecture scan
- threaded comments
- multi-user auth
- client portal
- billing/invoicing
- advanced analytics dashboard
- approval rule engine
- dependency risk approval workflow
- deployment automation
- automatic merge to main
- GitHub/GitLab integration
- Slack/email integrations
- complex task dependencies
- parallel subtasks
- mobile app

---

## 6. Core User Flow

```txt
1. Operator creates a project.
2. Operator configures repo path, base branch, and test command.
3. Operator creates a ticket.
4. Operator writes a concise execution brief.
5. Operator approves the ticket for development.
6. Operator moves the ticket to In Development or clicks Start Implementation.
7. System creates a branch and git worktree.
8. Claude implements the ticket.
9. System captures live events, logs, file changes, and summary.
10. System runs configured tests.
11. Codex reviews the diff against the execution brief.
12. Review findings and agent decisions appear on the ticket.
13. If review fails and revision rounds remain, Claude revises.
14. If review passes, the ticket moves to Human Review.
15. Operator approves to Done or rejects back to In Development with a comment.
```

---

## 7. Board Columns

Use only these MVP columns:

```txt
Backlog
Planning
Ready
In Development
Agent Review
Human Review
Done
Blocked
```

### Column Rules

#### Backlog

A ticket exists but is not ready for implementation.

#### Planning

The operator is writing or refining the execution brief.

#### Ready

The ticket has an approved execution brief and can be implemented.

#### In Development

Claude is implementing or revising the ticket.

#### Agent Review

Codex is reviewing the implementation.

#### Human Review

Agents think the task is complete. The operator must approve or reject.

#### Done

The operator accepted the work.

#### Blocked

The task cannot continue because of an error, missing input, failed run, or unresolved issue.

---

## 8. Ticket Requirements

Each ticket must include:

- title
- description
- project
- status
- priority
- execution brief
- approval state
- current agent status
- latest live activity message
- comments
- agent events
- agent runs
- review findings
- agent decisions
- file changes
- test runs

### Ticket Cannot Enter Development Unless

- execution brief exists
- execution brief is approved
- project repo path is set
- project base branch is set
- branch/worktree can be created

### Ticket Cannot Enter Done Unless

- ticket is in Human Review
- operator explicitly approves it

Agents must never mark a ticket Done.

---

## 9. Execution Brief

The execution brief is intentionally simple in the MVP.

Required fields:

- goal
- context
- acceptance criteria
- implementation notes
- test instructions
- out of scope

Example:

```txt
Goal:
Add ticket comments to the ticket detail page.

Context:
Comments are used for human notes, rejection reasons, and agent summaries.

Acceptance Criteria:
- User can add a comment to a ticket.
- Comments appear in chronological order.
- Comments persist after reload.
- Agent/system comments can be displayed differently from human comments.

Implementation Notes:
Use the existing ticket detail layout. Keep threaded comments out of scope.

Test Instructions:
Run backend tests for comment creation/listing and frontend smoke test if available.

Out of Scope:
Threaded replies, file attachments, mentions.
```

---

## 10. Live Agent Feedback

Each card must show a concise live status line.

Examples:

```txt
Claude running · editing files · 1m ago
Tests running · backend suite
Codex reviewing · checking diff
Blocked · tests failed
Human review · Codex passed
```

Each ticket must show a persisted live feed.

Feed events include:

- workflow started
- worktree created
- Claude started
- Claude emitted progress
- Claude completed
- file changes collected
- tests started
- tests passed/failed
- Codex started
- Codex completed
- review findings created
- revision started
- moved to Human Review
- approved
- rejected
- failed

Use Server-Sent Events for MVP.

Reloading the ticket must reconstruct the feed from persisted events.

---

## 11. Ticket Discussion

Each ticket must support comments.

MVP comment types:

- human
- agent
- system

Required behavior:

- add comment
- list comments in chronological order
- render markdown lightly or as plain text in first version
- store rejection comments
- store approval comments
- include relevant comments in future Claude prompts

Threaded comments are out of scope for MVP.

---

## 12. Agent Decision Overview

Each ticket must show a short decision overview.

This is not a full formal approval system in the MVP. It is a readable summary of important decisions and assumptions made during planning, implementation, and review.

Decision types:

- assumption
- implementation_choice
- test_choice
- review_finding
- unresolved_question
- human_override

Each decision includes:

- type
- summary
- rationale nullable
- source: planning, claude, codex, human, system
- blocking boolean
- created timestamp

Example:

```txt
Decisions

Blocking
- Codex found missing API validation for ticket comments.

Implementation Choices
- Claude added comments as a simple flat list, not threaded replies.
- Claude reused the ticket detail page instead of creating a separate comments page.

Assumptions
- Markdown support is basic in MVP.
```

The decision overview must appear on the ticket detail page and a blocking decision count must appear on the card.

---

## 13. Review Findings

Codex review output must be turned into structured review findings.

Each finding includes:

- title
- description
- severity: low, medium, high, critical
- blocking boolean
- status: open, resolved, dismissed
- file path nullable
- line number nullable
- suggested fix nullable

If blocking findings exist and revision rounds remain, the system sends them back to Claude.

If blocking findings remain after max review rounds, the ticket moves to Blocked or Human Review with warnings.

Default MVP behavior:

- max review rounds: 2
- pass with no blocking findings: move to Human Review
- blocking findings after final round: move to Blocked

---

## 14. Git Worktree Rules

When implementation starts:

1. validate repo path
2. fetch current base branch state if safe/available, otherwise use local branch
3. create branch name:

```txt
agent/{work_item_id}-{slug}
```

4. create worktree under configurable local worktree root
5. run Claude inside the worktree
6. collect git diff after Claude completes
7. keep the worktree until the ticket is Done or manually cleaned up

The system must not run Claude against the operator’s main working tree.

---

## 15. Agent Worker Contracts

### Claude Implementation Input

Claude receives:

- project name
- repo path/worktree path
- base branch
- ticket title
- ticket description
- approved execution brief
- relevant ticket comments
- previous Codex findings if this is a revision
- test command

Claude should produce:

- implementation summary
- files changed summary
- commands run
- tests run if any
- unresolved issues
- decisions made

### Codex Review Input

Codex receives:

- approved execution brief
- ticket title/description
- implementation summary
- git diff
- test output

Codex should return structured JSON:

```json
{
  "verdict": "pass | fail | needs_human",
  "summary": "string",
  "findings": [
    {
      "title": "string",
      "description": "string",
      "severity": "low | medium | high | critical",
      "blocking": true,
      "file_path": "nullable string",
      "line_number": "nullable number",
      "suggested_fix": "nullable string"
    }
  ],
  "decisions": [
    {
      "type": "review_finding | assumption | unresolved_question",
      "summary": "string",
      "rationale": "nullable string",
      "blocking": false
    }
  ]
}
```

---

## 16. Data Model

Keep the MVP schema small.

### `projects`

Fields:

- `id`
- `name`
- `description` nullable
- `project_type` enum: `fixed_scope`, `retainer`, `internal`, `maintenance`, `research`
- `repo_path` nullable
- `base_branch` nullable
- `test_command` nullable
- `worktree_root` nullable
- `created_at`
- `updated_at`

### `work_items`

Fields:

- `id`
- `project_id`
- `title`
- `description` nullable
- `status` enum: `backlog`, `planning`, `ready`, `in_development`, `agent_review`, `human_review`, `done`, `blocked`
- `priority` enum: `low`, `medium`, `high`, `critical`
- `execution_brief` text nullable
- `brief_approved_at` nullable
- `current_agent_status` nullable
- `latest_event_summary` nullable
- `review_round` integer default `0`
- `max_review_rounds` integer default `2`
- `branch_name` nullable
- `worktree_path` nullable
- `sort_order` integer default `0`
- `created_at`
- `updated_at`

### `ticket_comments`

Fields:

- `id`
- `work_item_id`
- `author_type` enum: `human`, `agent`, `system`
- `body` text
- `created_at`
- `updated_at`

### `agent_runs`

Fields:

- `id`
- `work_item_id`
- `agent_type` enum: `claude`, `codex`, `test_runner`, `system`
- `status` enum: `queued`, `running`, `completed`, `failed`, `cancelled`
- `input_json` nullable
- `output_json` nullable
- `error_text` nullable
- `started_at` nullable
- `completed_at` nullable
- `created_at`
- `updated_at`

### `agent_events`

Fields:

- `id`
- `work_item_id`
- `agent_run_id` nullable
- `event_type` string
- `severity` enum: `info`, `warning`, `error`, `success`
- `message` text
- `payload_json` nullable
- `created_at`

### `review_findings`

Fields:

- `id`
- `work_item_id`
- `agent_run_id` nullable
- `title`
- `description` text
- `severity` enum: `low`, `medium`, `high`, `critical`
- `blocking` boolean
- `status` enum: `open`, `resolved`, `dismissed`
- `file_path` nullable
- `line_number` nullable
- `suggested_fix` nullable
- `created_at`
- `updated_at`

### `agent_decisions`

Fields:

- `id`
- `work_item_id`
- `agent_run_id` nullable
- `decision_type` enum: `assumption`, `implementation_choice`, `test_choice`, `review_finding`, `unresolved_question`, `human_override`
- `summary`
- `rationale` nullable
- `source` enum: `planning`, `claude`, `codex`, `human`, `system`
- `blocking` boolean default false
- `created_at`
- `updated_at`

### `test_runs`

Fields:

- `id`
- `work_item_id`
- `agent_run_id` nullable
- `command`
- `status` enum: `running`, `passed`, `failed`, `skipped`
- `stdout` nullable
- `stderr` nullable
- `exit_code` nullable
- `started_at` nullable
- `completed_at` nullable
- `created_at`
- `updated_at`

### `file_changes`

Fields:

- `id`
- `work_item_id`
- `agent_run_id` nullable
- `file_path`
- `change_type` enum: `added`, `modified`, `deleted`, `renamed`
- `diff_summary` nullable
- `created_at`
- `updated_at`

---

## 17. API Requirements

### Project APIs

- `GET /projects`
- `POST /projects`
- `GET /projects/{project_id}`
- `PATCH /projects/{project_id}`

### Work Item APIs

- `GET /projects/{project_id}/work-items`
- `POST /projects/{project_id}/work-items`
- `GET /work-items/{work_item_id}`
- `PATCH /work-items/{work_item_id}`
- `POST /work-items/{work_item_id}/move`
- `POST /work-items/{work_item_id}/approve-brief`
- `POST /work-items/{work_item_id}/start-implementation`
- `POST /work-items/{work_item_id}/approve-done`
- `POST /work-items/{work_item_id}/reject`

### Comment APIs

- `GET /work-items/{work_item_id}/comments`
- `POST /work-items/{work_item_id}/comments`

### Agent Event APIs

- `GET /work-items/{work_item_id}/events`
- `GET /work-items/{work_item_id}/events/stream`

### Review APIs

- `GET /work-items/{work_item_id}/review-findings`
- `POST /review-findings/{finding_id}/resolve`
- `POST /review-findings/{finding_id}/dismiss`

### Decision APIs

- `GET /work-items/{work_item_id}/decisions`

### Agent Run APIs

- `GET /work-items/{work_item_id}/agent-runs`
- `POST /agent-runs/{agent_run_id}/cancel`

### Test/File APIs

- `GET /work-items/{work_item_id}/test-runs`
- `GET /work-items/{work_item_id}/file-changes`

---

## 18. UI Requirements

### Project List

Shows:

- project name
- project type
- repo configured yes/no
- active ticket count
- human review count
- blocked count

### Project Settings

Fields:

- name
- description
- project type
- repo path
- base branch
- test command
- worktree root

### Board View

Shows columns:

- Backlog
- Planning
- Ready
- In Development
- Agent Review
- Human Review
- Done
- Blocked

Each card shows:

- title
- priority
- latest event summary
- current agent status
- review finding count
- blocking decision count
- comment count

### Ticket Detail

Use a simple layout with sections:

1. Overview
2. Execution Brief
3. Discussion
4. Agent Activity
5. Review Findings
6. Decisions
7. Files Changed
8. Test Runs

### Overview Section

Shows:

- title
- description
- status
- priority
- project
- branch
- worktree path
- current agent status
- next available action

### Execution Brief Section

Shows editable text field for execution brief.

Actions:

- save brief
- approve brief
- start implementation if approved and repo settings exist

### Discussion Section

Shows comments and add-comment form.

### Agent Activity Section

Shows live event feed with SSE updates.

### Review Findings Section

Shows structured Codex findings.

### Decisions Section

Shows grouped agent decisions.

### Files Changed Section

Shows changed file list and summaries.

### Test Runs Section

Shows command, status, output, and exit code.

---

## 19. Workflow Details

### Start Implementation

When the operator starts implementation:

1. validate ticket has approved brief
2. validate project repo path, base branch, and worktree root
3. set status to `in_development`
4. create system event: implementation started
5. create branch/worktree
6. create Claude agent run
7. run Claude
8. stream/persist events
9. collect file changes
10. run tests if command exists
11. set status to `agent_review`
12. run Codex review
13. process review result
14. either revise, block, or move to Human Review

### Review Routing

If Codex returns pass:

- create success event
- set status to `human_review`

If Codex returns fail with blocking findings and review round < max:

- increment review round
- create event
- send findings back to Claude

If Codex returns fail and max rounds reached:

- create event
- set status to `blocked`

If Codex returns needs_human:

- create blocking decision
- set status to `blocked`

### Human Approval

If approved:

- create approval comment/system event
- set status to `done`

If rejected:

- require or request rejection comment
- create comment
- set status to `in_development`
- start revision using original brief + rejection comment + previous review context

---

## 20. Implementation Tasks

# Task 1 — Project Foundation

**Goal:** Create project CRUD and settings.

### Backend

- implement `projects`
- create migrations
- create model
- create CRUD endpoints
- support repo path, base branch, test command, and worktree root

### Frontend

- build project list
- build create/edit project form
- build project settings screen

### Tests

- create project
- update project
- require name
- persist repo settings

### Manual Validation

1. Create project.
2. Configure repo path/base branch/test command.
3. Reload and confirm settings persist.

### Pass

Projects can be created and configured.

### Fail

Tickets have no stable project/repo context.

---

# Task 2 — Work Items and Board

**Goal:** Build the basic Kanban board.

### Backend

- implement `work_items`
- support create/list/update/move
- preserve sort order
- enforce valid statuses

### Frontend

- build board columns
- build draggable cards
- create ticket modal/form
- show basic card status

### Tests

- create work item
- move work item
- preserve order
- reject invalid project id

### Manual Validation

1. Create a ticket.
2. Move it through columns.
3. Reload and confirm order/status persists.

### Pass

Board works as the main task surface.

### Fail

Cards do not persist or cannot be moved reliably.

---

# Task 3 — Ticket Detail and Execution Brief

**Goal:** Build ticket detail page and approved execution brief gate.

### Backend

- add execution brief fields to work item
- add approve brief endpoint
- block implementation start without approved brief

### Frontend

- build ticket detail page
- show overview
- add execution brief editor
- add approve brief action
- show whether ticket is ready for development

### Tests

- save execution brief
- approve execution brief
- reject start implementation without approved brief

### Manual Validation

1. Open ticket.
2. Write brief.
3. Approve brief.
4. Confirm ticket can move to Ready.

### Pass

Agents cannot code without an approved brief.

### Fail

Raw/vague tickets can enter implementation.

---

# Task 4 — Ticket Comments

**Goal:** Add persistent discussion on tickets.

### Backend

- implement `ticket_comments`
- create list/create endpoints
- support human/agent/system author types

### Frontend

- add Discussion section
- add comment form
- show comments chronologically
- show comment count on card

### Tests

- create comment
- list comments
- persist author type

### Manual Validation

1. Add comment.
2. Reload ticket.
3. Confirm comment persists.

### Pass

Tickets can carry discussion and human context.

### Fail

Important feedback must live outside the system.

---

# Task 5 — Agent Events and Live Feed

**Goal:** Show live status from agents on cards and tickets.

### Backend

- implement `agent_events`
- create event service
- create list endpoint
- create SSE stream endpoint

### Frontend

- show latest event summary on card
- build Agent Activity section
- connect to SSE stream
- update feed live

### Tests

- create event
- list events
- stream event
- update work item latest summary

### Manual Validation

1. Emit test events for ticket.
2. Confirm card status updates.
3. Confirm ticket live feed updates.
4. Reload and confirm history remains.

### Pass

Agent activity is visible while it happens.

### Fail

Agent work is a black box.

---

# Task 6 — Agent Runs

**Goal:** Track Claude, Codex, test runner, and system runs.

### Backend

- implement `agent_runs`
- create run service
- support queued/running/completed/failed/cancelled
- link events to runs

### Frontend

- show active run in ticket overview
- show run history in Agent Activity section

### Tests

- create agent run
- update run status
- attach events
- mark failure

### Manual Validation

1. Create fake run.
2. Add events.
3. Complete run.
4. Confirm timeline is readable.

### Pass

Automated work is auditable.

### Fail

The system cannot explain what happened during an agent run.

---

# Task 7 — Git Worktree Manager

**Goal:** Isolate implementation work.

### Backend

- create worktree service
- validate repo path
- create branch
- create worktree
- store branch/worktree on work item
- emit events

### Frontend

- show branch and worktree path on ticket

### Tests

- reject missing repo path
- create worktree for valid repo
- handle branch collision

### Manual Validation

1. Configure repo path.
2. Start worktree creation.
3. Confirm branch/worktree exists.
4. Confirm ticket shows paths.

### Pass

Agent changes are isolated.

### Fail

Agents modify the main checkout directly.

---

# Task 8 — Claude Implementation Worker

**Goal:** Run Claude against an approved ticket.

### Backend

- create Claude worker wrapper
- build prompt from project + ticket + brief + comments + prior findings
- run in worktree
- persist agent run
- emit live events
- store output summary

### Frontend

- add Start Implementation button
- show live Claude status
- show implementation output summary

### Tests

- block without approved brief
- create Claude run
- emit events
- handle failed run

### Manual Validation

1. Approve brief.
2. Start implementation.
3. Confirm Claude run starts.
4. Confirm events appear.
5. Confirm output persists.

### Pass

Claude can be launched from the board in a controlled way.

### Fail

Implementation remains manual or untracked.

---

# Task 9 — File Change Collection

**Goal:** Capture changed files after Claude implementation.

### Backend

- implement `file_changes`
- collect git diff file list
- detect added/modified/deleted/renamed
- store diff summary if simple

### Frontend

- add Files Changed section
- show changed files on ticket

### Tests

- detect modified file
- detect added file
- associate changes to ticket

### Manual Validation

1. Run implementation that changes files.
2. Confirm file changes appear.

### Pass

Operator can see what changed.

### Fail

Code changes are opaque.

---

# Task 10 — Test Runner

**Goal:** Run configured tests after implementation.

### Backend

- implement `test_runs`
- run project test command in worktree
- capture stdout/stderr/exit code
- emit events

### Frontend

- add Test Runs section
- show pass/fail status on card

### Tests

- run passing command
- run failing command
- capture output
- handle missing test command as skipped

### Manual Validation

1. Configure test command.
2. Run implementation.
3. Confirm tests run and result appears.

### Pass

Test results are visible and ticket-linked.

### Fail

Review happens without deterministic test context.

---

# Task 11 — Codex Review Worker

**Goal:** Review Claude’s diff against the brief.

### Backend

- create Codex worker wrapper
- build review prompt from brief, diff, summary, and test output
- require structured JSON response
- parse review output
- create review findings
- create decisions
- emit events

### Frontend

- add Review Findings section
- show Codex status on card

### Tests

- parse pass review
- parse fail review
- create blocking finding
- create advisory finding

### Manual Validation

1. Run Codex review on a ticket.
2. Confirm findings appear.
3. Confirm pass moves toward Human Review.

### Pass

Codex provides structured independent review.

### Fail

Review is unstructured prose or not workflow-driving.

---

# Task 12 — Review Findings

**Goal:** Make review findings actionable.

### Backend

- implement `review_findings`
- support resolve/dismiss
- count blocking open findings

### Frontend

- show finding list
- show severity/blocking
- resolve/dismiss findings
- show count on card

### Tests

- create finding
- resolve finding
- dismiss finding
- count open blocking findings

### Manual Validation

1. Create blocking finding.
2. Confirm card badge appears.
3. Resolve finding.
4. Confirm badge updates.

### Pass

Review output becomes actionable workflow state.

### Fail

Review findings are buried in logs.

---

# Task 13 — Agent Decisions

**Goal:** Summarise important agent choices and assumptions.

### Backend

- implement `agent_decisions`
- create list endpoint
- create decisions from Claude/Codex output
- flag blocking decisions

### Frontend

- add Decisions section
- group blocking decisions first
- show decision count on card

### Tests

- create assumption
- create implementation choice
- create blocking unresolved question
- list decisions by ticket

### Manual Validation

1. Add decisions to a ticket.
2. Confirm overview is readable.
3. Confirm blocking decision count appears on card.

### Pass

Operator can quickly see what agents decided.

### Fail

Agent reasoning requires reading raw logs.

---

# Task 14 — Revision Loop

**Goal:** Let Claude revise based on Codex findings with strict limits.

### Backend

- implement review routing
- if blocking findings and rounds remain, rerun Claude with findings
- increment review round
- stop at max rounds
- route to Human Review or Blocked

### Frontend

- show review round count
- show revision events
- show blocked when max rounds reached

### Tests

- pass review moves to Human Review
- fail review triggers revision
- max rounds moves to Blocked

### Manual Validation

1. Simulate blocking Codex finding.
2. Confirm Claude revision starts.
3. Simulate repeated failure.
4. Confirm task blocks after max rounds.

### Pass

Agents iterate usefully but cannot loop forever.

### Fail

Agent loop is either missing or unbounded.

---

# Task 15 — Human Approval / Rejection

**Goal:** Make the operator the final approval gate.

### Backend

- implement approve done endpoint
- implement reject endpoint
- rejection creates comment
- reject can restart development workflow
- prevent Done unless human-approved

### Frontend

- add Human Review actions
- approve to Done
- reject with comment
- show approval/rejection in discussion/activity

### Tests

- approve Human Review ticket to Done
- reject ticket with comment
- prevent agent from marking Done

### Manual Validation

1. Move ticket to Human Review.
2. Reject with comment.
3. Confirm ticket returns to development/revision.
4. Approve final result.
5. Confirm Done.

### Pass

Human approval controls completion.

### Fail

Agents can complete work without operator acceptance.

---

# Task 16 — Failure, Cancellation, and Retry

**Goal:** Keep failed runs recoverable.

### Backend

- support cancel active run if possible
- mark run failed
- preserve events/logs
- allow retry implementation from safe state
- allow manually move to Blocked

### Frontend

- show failed state
- show retry action
- show cancel action while running

### Tests

- cancel run
- fail run
- retry run
- preserve event history

### Manual Validation

1. Start fake/real run.
2. Cancel or force failure.
3. Confirm failure is visible.
4. Retry.

### Pass

Failures are inspectable and recoverable.

### Fail

Tickets get stuck or lose context.

---

## 21. Definition of Done

The MVP is complete when:

1. Projects can be created and configured.
2. Tickets can be created and moved on the board.
3. Ticket detail page exists.
4. Execution brief can be written and approved.
5. Development is blocked without approved brief.
6. Ticket comments work.
7. Agent events are persisted and streamed live.
8. Cards show latest agent status.
9. Agent runs are tracked.
10. Git worktree is created per implementation run.
11. Claude can run from the board.
12. File changes are captured.
13. Tests can run and attach to the ticket.
14. Codex can review the diff.
15. Review findings are structured and visible.
16. Agent decisions are summarised and visible.
17. Claude/Codex revision loop is bounded.
18. Human can approve to Done.
19. Human can reject with comment and send back to development.
20. Failed runs can be inspected and retried.

---

## 22. Explicit Future Features

Do not implement these in the MVP unless specifically requested later:

- FRD import
- source input library
- project blueprints
- retainer billing/scope automation
- advanced planning agents
- Deep Agents
- LangGraph conversion
- repo scan and architecture memory
- complex dependency graph
- approval rule engine
- dependency install approvals
- destructive command approvals
- GitHub/GitLab pull request creation
- automatic merge
- hosted multi-user mode
- client portal
- Slack/email integration
- dashboards and analytics
- threaded comments
- file attachments
- calendar/time tracking

---

## 23. Implementation Instruction for Codex CLI

Build this as a working vertical MVP.

Do not implement future architecture unless it is required by one of the MVP tasks.

Prioritize in this exact order:

1. Project Foundation
2. Work Items and Board
3. Ticket Detail and Execution Brief
4. Ticket Comments
5. Agent Events and Live Feed
6. Agent Runs
7. Git Worktree Manager
8. Claude Implementation Worker
9. File Change Collection
10. Test Runner
11. Codex Review Worker
12. Review Findings
13. Agent Decisions
14. Revision Loop
15. Human Approval / Rejection
16. Failure, Cancellation, and Retry

The first useful milestone is not a complete platform. It is one ticket successfully moving through:

```txt
Ready → In Development → Agent Review → Human Review → Done
```

with visible live events, review findings, decisions, file changes, comments, and human approval.

