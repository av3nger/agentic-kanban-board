from __future__ import annotations

from app.agent_artifacts import PlanArtifact, PlanReviewArtifact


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
