"""Typed artifacts produced by Claude/Codex agents.

Each model is the single source of truth for its shape. Backend persistence,
the streaming event payloads, and frontend rendering all consume these.
Validators normalise incoming JSON so loose CLI output (missing fields,
scalars-where-lists-expected, fenced JSON) becomes a stable typed shape.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.db.enums import DecisionType, FindingSeverity
from app.sanitization import clean_visible_text, sanitize_visible_payload
from app.text_utils import as_string_list


def _string_list(value: Any) -> list[str]:
    return as_string_list(value, cleaner=clean_visible_text, accept_scalar=True)


def _dict_items(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _clean(value: Any, default: str) -> str:
    return clean_visible_text(value or default)


def _clean_optional(value: Any) -> str | None:
    if value is None:
        return None
    cleaned = clean_visible_text(value)
    return cleaned or None


class _Artifact(BaseModel):
    model_config = ConfigDict(extra="ignore")


# ---------------------------------------------------------------------------
# Plan
# ---------------------------------------------------------------------------


class PlanArtifact(_Artifact):
    summary: str = "Claude produced an implementation plan."
    steps: list[str] = Field(default_factory=list)
    files_likely_touched: list[str] = Field(default_factory=list)
    questions_for_user: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    test_plan: list[str] = Field(default_factory=list)

    @field_validator("summary", mode="before")
    @classmethod
    def _summary(cls, v: Any) -> str:
        return _clean(v, "Claude produced an implementation plan.")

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
    def _strings(cls, v: Any) -> list[str]:
        return _string_list(v)


# ---------------------------------------------------------------------------
# Plan Review
# ---------------------------------------------------------------------------


PlanReviewVerdict = Literal["ok", "needs_user", "revise", "unsafe"]


class PlanReviewArtifact(_Artifact):
    verdict: PlanReviewVerdict = "needs_user"
    summary: str = "Codex reviewed the plan."
    questions_for_user: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)

    @field_validator("verdict", mode="before")
    @classmethod
    def _verdict(cls, v: Any) -> PlanReviewVerdict:
        return v if v in {"ok", "needs_user", "revise", "unsafe"} else "needs_user"

    @field_validator("summary", mode="before")
    @classmethod
    def _summary(cls, v: Any) -> str:
        return _clean(v, "Codex reviewed the plan.")

    @field_validator("questions_for_user", "risks", "recommendations", mode="before")
    @classmethod
    def _strings(cls, v: Any) -> list[str]:
        return _string_list(v)


# ---------------------------------------------------------------------------
# Findings & decisions (shared between implementation + review)
# ---------------------------------------------------------------------------


ReviewVerdict = Literal["pass", "fail", "needs_human"]
ReviewSeverity = Literal["low", "medium", "high", "critical"]


class ReviewFindingArtifact(_Artifact):
    title: str = "Review finding"
    description: str = "No description provided."
    severity: ReviewSeverity = "medium"
    blocking: bool = False
    file_path: str | None = None
    line_number: int | None = None
    suggested_fix: str | None = None

    @field_validator("title", mode="before")
    @classmethod
    def _title(cls, v: Any) -> str:
        return _clean(v, "Review finding")

    @field_validator("description", mode="before")
    @classmethod
    def _description(cls, v: Any) -> str:
        return _clean(v, "No description provided.")

    @field_validator("severity", mode="before")
    @classmethod
    def _severity(cls, v: Any) -> ReviewSeverity:
        return v if v in {"low", "medium", "high", "critical"} else "medium"

    @field_validator("file_path", "suggested_fix", mode="before")
    @classmethod
    def _optional_text(cls, v: Any) -> str | None:
        return _clean_optional(v)

    @field_validator("line_number", mode="before")
    @classmethod
    def _line_number(cls, v: Any) -> int | None:
        if v in (None, ""):
            return None
        try:
            return int(v)
        except (TypeError, ValueError):
            return None

    def to_finding_severity(self) -> FindingSeverity:
        return FindingSeverity(self.severity)


class ReviewDecisionArtifact(_Artifact):
    type: DecisionType = DecisionType.ASSUMPTION
    summary: str = ""
    rationale: str | None = None
    blocking: bool = False

    @field_validator("type", mode="before")
    @classmethod
    def _type(cls, v: Any) -> DecisionType:
        try:
            return DecisionType(v)
        except (ValueError, TypeError):
            return DecisionType.ASSUMPTION

    @field_validator("summary", mode="before")
    @classmethod
    def _summary(cls, v: Any) -> str:
        return clean_visible_text(v or "")

    @field_validator("rationale", mode="before")
    @classmethod
    def _rationale(cls, v: Any) -> str | None:
        return _clean_optional(v)


# ---------------------------------------------------------------------------
# Implementation
# ---------------------------------------------------------------------------


class ImplementationArtifact(_Artifact):
    summary: str = "Implementation completed."
    findings_addressed: list[str] = Field(default_factory=list)
    findings_pushed_back: list[dict[str, Any]] = Field(default_factory=list)
    files_changed: list[str] = Field(default_factory=list)
    commands_run: list[str] = Field(default_factory=list)
    checks_run: list[str] = Field(default_factory=list)
    unresolved_issues: list[str] = Field(default_factory=list)
    decisions: list[ReviewDecisionArtifact] = Field(default_factory=list)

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
    def _summary(cls, v: Any) -> str:
        return _clean(v, "Implementation completed.")

    @field_validator(
        "findings_addressed",
        "files_changed",
        "commands_run",
        "checks_run",
        "unresolved_issues",
        mode="before",
    )
    @classmethod
    def _strings(cls, v: Any) -> list[str]:
        return _string_list(v)

    @field_validator("findings_pushed_back", mode="before")
    @classmethod
    def _dicts(cls, v: Any) -> list[dict[str, Any]]:
        return [sanitize_visible_payload(item) for item in _dict_items(v)]

    @field_validator("decisions", mode="before")
    @classmethod
    def _decision_items(cls, v: Any) -> list[Any]:
        if not isinstance(v, list):
            return []
        return [item for item in v if isinstance(item, (dict, BaseModel))]


# ---------------------------------------------------------------------------
# Implementation review
# ---------------------------------------------------------------------------


class ImplementationReviewArtifact(_Artifact):
    verdict: ReviewVerdict = "needs_human"
    summary: str = "Codex review completed."
    findings: list[ReviewFindingArtifact] = Field(default_factory=list)
    decisions: list[ReviewDecisionArtifact] = Field(default_factory=list)

    @classmethod
    def unparseable(cls, raw_text: str | None = None) -> ImplementationReviewArtifact:
        return cls.model_validate(
            {
                "verdict": "needs_human",
                "summary": "Codex did not return parseable JSON.",
                "decisions": [
                    {
                        "type": "unresolved_question",
                        "summary": "Codex review output could not be parsed as structured JSON.",
                        "blocking": True,
                    }
                ],
            }
        )

    @field_validator("verdict", mode="before")
    @classmethod
    def _verdict(cls, v: Any) -> ReviewVerdict:
        return v if v in {"pass", "fail", "needs_human"} else "needs_human"

    @field_validator("summary", mode="before")
    @classmethod
    def _summary(cls, v: Any) -> str:
        return _clean(v, "Codex review completed.")

    @field_validator("findings", "decisions", mode="before")
    @classmethod
    def _list_of_items(cls, v: Any) -> list[Any]:
        if not isinstance(v, list):
            return []
        return [item for item in v if isinstance(item, (dict, BaseModel))]
