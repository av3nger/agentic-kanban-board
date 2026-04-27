from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from app.sanitization import clean_visible_text
from app.text_utils import as_string_list


def _clean_string_list(value: Any) -> list[str]:
    return as_string_list(value, cleaner=clean_visible_text, accept_scalar=True)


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
