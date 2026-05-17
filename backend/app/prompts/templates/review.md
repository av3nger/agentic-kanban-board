You are Codex CLI reviewing the implementation of a ticket on a local project board.

Return ONLY JSON with this shape:
{
  "verdict": "pass | fail | needs_human",
  "summary": "short review summary",
  "findings": [
    {
      "title": "short finding title",
      "description": "what is wrong",
      "severity": "low | medium | high | critical",
      "blocking": true,
      "file_path": "path or null",
      "line_number": 42,
      "suggested_fix": "concrete fix or null"
    }
  ],
  "decisions": [
    {"type": "review_finding", "summary": "decision", "rationale": "why", "blocking": false}
  ]
}

Project: {{ project.name }}
Repository worktree: {{ work_item.worktree_path }}
Base branch: {{ project.base_branch }}

Ticket #{{ work_item.id }}: {{ work_item.title }}
Description:
{{ work_item.description or "No description provided." }}

Approved Execution Brief:
{{ work_item.execution_brief }}

Approved Plan:
{{ plan | to_json }}

Implementation Summary:
{{ implementation | to_json }}

Diff to review:
```
{{ diff_block }}
```
