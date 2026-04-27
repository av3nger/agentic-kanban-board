from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from app.sanitization import clean_visible_text
from app.text_utils import as_string_list


def _clean_string_list(value: Any) -> list[str]:
    return as_string_list(value, cleaner=clean_visible_text, accept_scalar=True)


def _dict_items(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


class PlanArtifact(BaseModel):
    summary: str = "Claude produced an implementation plan."
    steps: list[str] = Field(default_factory=list)
    files_likely_touched: list[str] = Field(default_factory=list)
    questions_for_user: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    test_plan: list[str] = Field(default_factory=list)

    @classmethod
    def from_raw(cls, value: dict[str, Any] | None) -> PlanArtifact:
        return cls.model_validate(value if isinstance(value, dict) else {})

    @field_validator("summary", mode="before")
    @classmethod
    def normalize_summary(cls, value: Any) -> str:
        return clean_visible_text(value or "Claude produced an implementation plan.")

    @field_validator(
        "steps",
        "files_likely_touched",
        "questions_for_user",
        "assumptions",
        "risks",
        "test_plan",
        mode="before",
    )
    @classmethod
    def normalize_string_list(cls, value: Any) -> list[str]:
        return _clean_string_list(value)


PlanReviewVerdict = Literal["ok", "needs_user", "revise", "unsafe"]


class PlanReviewArtifact(BaseModel):
    verdict: PlanReviewVerdict = "needs_user"
    summary: str = "Codex reviewed the plan."
    questions_for_user: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)

    @classmethod
    def from_raw(cls, value: dict[str, Any] | None) -> PlanReviewArtifact:
        return cls.model_validate(value if isinstance(value, dict) else {})

    @field_validator("verdict", mode="before")
    @classmethod
    def normalize_verdict(cls, value: Any) -> PlanReviewVerdict:
        return value if value in {"ok", "needs_user", "revise", "unsafe"} else "needs_user"

    @field_validator("summary", mode="before")
    @classmethod
    def normalize_summary(cls, value: Any) -> str:
        return clean_visible_text(value or "Codex reviewed the plan.")

    @field_validator("questions_for_user", "risks", "recommendations", mode="before")
    @classmethod
    def normalize_string_list(cls, value: Any) -> list[str]:
        return _clean_string_list(value)


class ImplementationArtifact(BaseModel):
    summary: str = "Implementation completed."
    findings_addressed: list[str] = Field(default_factory=list)
    findings_pushed_back: list[dict[str, Any]] = Field(default_factory=list)
    files_changed: list[str] = Field(default_factory=list)
    commands_run: list[str] = Field(default_factory=list)
    checks_run: list[str] = Field(default_factory=list)

    @classmethod
    def from_raw(cls, value: dict[str, Any] | None) -> ImplementationArtifact:
        raw = dict(value) if isinstance(value, dict) else {}
        if "files_changed" not in raw and "files" in raw:
            raw["files_changed"] = raw.get("files")
        if "checks_run" not in raw and "checks" in raw:
            raw["checks_run"] = raw.get("checks")
        return cls.model_validate(raw)

    @field_validator("summary", mode="before")
    @classmethod
    def normalize_summary(cls, value: Any) -> str:
        return clean_visible_text(value or "Implementation completed.")

    @field_validator("findings_addressed", "files_changed", "commands_run", "checks_run", mode="before")
    @classmethod
    def normalize_string_list(cls, value: Any) -> list[str]:
        return _clean_string_list(value)

    @field_validator("findings_pushed_back", mode="before")
    @classmethod
    def normalize_dict_items(cls, value: Any) -> list[dict[str, Any]]:
        return _dict_items(value)


ReviewVerdict = Literal["pass", "fail", "needs_human"]
FindingSeverity = Literal["low", "medium", "high", "critical"]
ReviewDecisionType = Literal[
    "assumption",
    "implementation_choice",
    "test_choice",
    "review_finding",
    "unresolved_question",
    "human_override",
]


class ReviewFindingArtifact(BaseModel):
    title: str = "Review finding"
    description: str = "No description provided."
    severity: FindingSeverity = "medium"
    blocking: bool = False
    file_path: str | None = None
    line_number: int | None = None
    suggested_fix: str | None = None

    @field_validator("title", mode="before")
    @classmethod
    def normalize_title(cls, value: Any) -> str:
        return clean_visible_text(value or "Review finding")

    @field_validator("description", mode="before")
    @classmethod
    def normalize_description(cls, value: Any) -> str:
        return clean_visible_text(value or "No description provided.")

    @field_validator("severity", mode="before")
    @classmethod
    def normalize_severity(cls, value: Any) -> FindingSeverity:
        return value if value in {"low", "medium", "high", "critical"} else "medium"

    @field_validator("file_path", "suggested_fix", mode="before")
    @classmethod
    def normalize_optional_text(cls, value: Any) -> str | None:
        if value is None:
            return None
        cleaned = clean_visible_text(value)
        return cleaned or None

    @field_validator("line_number", mode="before")
    @classmethod
    def normalize_line_number(cls, value: Any) -> int | None:
        if value in {None, ""}:
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None


class ReviewDecisionArtifact(BaseModel):
    type: ReviewDecisionType = "assumption"
    summary: str = ""
    rationale: str | None = None
    blocking: bool = False

    @field_validator("type", mode="before")
    @classmethod
    def normalize_type(cls, value: Any) -> ReviewDecisionType:
        allowed = {
            "assumption",
            "implementation_choice",
            "test_choice",
            "review_finding",
            "unresolved_question",
            "human_override",
        }
        return value if value in allowed else "assumption"

    @field_validator("summary", mode="before")
    @classmethod
    def normalize_summary(cls, value: Any) -> str:
        return clean_visible_text(value or "")

    @field_validator("rationale", mode="before")
    @classmethod
    def normalize_rationale(cls, value: Any) -> str | None:
        if value is None:
            return None
        cleaned = clean_visible_text(value)
        return cleaned or None


class ImplementationReviewArtifact(BaseModel):
    verdict: ReviewVerdict = "needs_human"
    summary: str = "Codex review completed."
    findings: list[ReviewFindingArtifact] = Field(default_factory=list)
    decisions: list[ReviewDecisionArtifact] = Field(default_factory=list)

    @classmethod
    def from_raw(cls, value: dict[str, Any] | None) -> ImplementationReviewArtifact:
        if not isinstance(value, dict):
            return cls(
                verdict="needs_human",
                summary="Codex did not return parseable JSON.",
                decisions=[
                    {
                        "type": "unresolved_question",
                        "summary": "Codex review output could not be parsed as structured JSON.",
                        "rationale": None,
                        "blocking": True,
                    }
                ],
            )
        return cls.model_validate(value)

    @field_validator("verdict", mode="before")
    @classmethod
    def normalize_verdict(cls, value: Any) -> ReviewVerdict:
        return value if value in {"pass", "fail", "needs_human"} else "needs_human"

    @field_validator("summary", mode="before")
    @classmethod
    def normalize_summary(cls, value: Any) -> str:
        return clean_visible_text(value or "Codex review completed.")

    @field_validator("findings", "decisions", mode="before")
    @classmethod
    def normalize_nested_items(cls, value: Any) -> list[dict[str, Any]]:
        return _dict_items(value)
