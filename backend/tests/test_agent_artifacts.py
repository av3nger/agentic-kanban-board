from __future__ import annotations

from app.agent_artifacts import (
    ImplementationArtifact,
    ImplementationReviewArtifact,
    PlanArtifact,
    PlanReviewArtifact,
)


def test_plan_artifact_normalizes_defaults_and_list_fields() -> None:
    artifact = PlanArtifact.from_raw(
        {
            "summary": " Plan ready <system-reminder>hidden</system-reminder> ",
            "steps": "Implement the fix",
            "files_likely_touched": [" app/main.py ", 42, ""],
            "questions_for_user": None,
            "assumptions": [" Existing auth applies "],
            "risks": "Regression risk",
            "test_plan": [" pytest backend "],
        }
    )

    assert artifact.model_dump() == {
        "summary": "Plan ready",
        "steps": ["Implement the fix"],
        "files_likely_touched": ["app/main.py", "42"],
        "questions_for_user": [],
        "assumptions": ["Existing auth applies"],
        "risks": ["Regression risk"],
        "test_plan": ["pytest backend"],
    }


def test_plan_artifact_uses_default_for_missing_summary() -> None:
    artifact = PlanArtifact.from_raw(None)

    assert artifact.summary == "Claude produced an implementation plan."
    assert artifact.steps == []


def test_plan_review_artifact_normalizes_verdict_and_fields() -> None:
    artifact = PlanReviewArtifact.from_raw(
        {
            "verdict": "ship_it",
            "summary": " Needs more detail <system-reminder>hidden</system-reminder> ",
            "questions_for_user": "Which branch?",
            "risks": [" scope creep ", ""],
            "recommendations": [" Narrow implementation "],
        }
    )

    assert artifact.model_dump() == {
        "verdict": "needs_user",
        "summary": "Needs more detail",
        "questions_for_user": ["Which branch?"],
        "risks": ["scope creep"],
        "recommendations": ["Narrow implementation"],
    }


def test_plan_review_artifact_uses_default_for_missing_summary() -> None:
    artifact = PlanReviewArtifact.from_raw({"verdict": "ok"})

    assert artifact.verdict == "ok"
    assert artifact.summary == "Codex reviewed the plan."


def test_implementation_artifact_normalizes_aliases_and_nested_items() -> None:
    artifact = ImplementationArtifact.from_raw(
        {
            "summary": " Done <system-reminder>hidden</system-reminder> ",
            "findings_addressed": "Fixed review item",
            "findings_pushed_back": [
                {"title": "Not a bug", "rationale": " Existing behavior "},
                "not a dict",
            ],
            "files": [" app/main.py ", 7],
            "commands_run": "pytest backend",
            "checks": [" ruff check backend "],
        }
    )

    assert artifact.model_dump() == {
        "summary": "Done",
        "findings_addressed": ["Fixed review item"],
        "findings_pushed_back": [{"title": "Not a bug", "rationale": " Existing behavior "}],
        "files_changed": ["app/main.py", "7"],
        "commands_run": ["pytest backend"],
        "checks_run": ["ruff check backend"],
    }


def test_implementation_artifact_uses_default_summary() -> None:
    artifact = ImplementationArtifact.from_raw(None)

    assert artifact.summary == "Implementation completed."
    assert artifact.files_changed == []


def test_implementation_review_artifact_normalizes_nested_findings_and_decisions() -> None:
    artifact = ImplementationReviewArtifact.from_raw(
        {
            "verdict": "ship_it",
            "summary": " Review done <system-reminder>hidden</system-reminder> ",
            "findings": [
                {
                    "title": " Missing coverage ",
                    "description": " Add a focused test ",
                    "severity": "critical",
                    "blocking": True,
                    "file_path": " tests/test_api.py ",
                    "line_number": "12",
                    "suggested_fix": " Add test ",
                },
                "not a dict",
            ],
            "decisions": [
                {
                    "type": "assumption",
                    "summary": " Existing API shape is stable ",
                    "rationale": " Matches current tests ",
                    "blocking": False,
                },
                {"summary": "Invalid type defaults", "type": "unknown", "blocking": "yes"},
            ],
        }
    )

    assert artifact.model_dump() == {
        "verdict": "needs_human",
        "summary": "Review done",
        "findings": [
            {
                "title": "Missing coverage",
                "description": "Add a focused test",
                "severity": "critical",
                "blocking": True,
                "file_path": "tests/test_api.py",
                "line_number": 12,
                "suggested_fix": "Add test",
            }
        ],
        "decisions": [
            {
                "type": "assumption",
                "summary": "Existing API shape is stable",
                "rationale": "Matches current tests",
                "blocking": False,
            },
            {
                "type": "assumption",
                "summary": "Invalid type defaults",
                "rationale": None,
                "blocking": True,
            },
        ],
    }


def test_implementation_review_artifact_preserves_parse_failure_fallback() -> None:
    artifact = ImplementationReviewArtifact.from_raw(None)

    assert artifact.model_dump() == {
        "verdict": "needs_human",
        "summary": "Codex did not return parseable JSON.",
        "findings": [],
        "decisions": [
            {
                "type": "unresolved_question",
                "summary": "Codex review output could not be parsed as structured JSON.",
                "rationale": None,
                "blocking": True,
            }
        ],
    }
