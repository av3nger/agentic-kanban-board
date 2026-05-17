from app.artifacts.extract import extract_json_object, parse_artifact
from app.artifacts.models import (
    ImplementationArtifact,
    ImplementationReviewArtifact,
    PlanArtifact,
    PlanReviewArtifact,
)


class TestExtractJsonObject:
    def test_returns_none_for_empty(self) -> None:
        assert extract_json_object("") is None
        assert extract_json_object(None) is None

    def test_parses_fenced_json(self) -> None:
        text = 'noise\n```json\n{"a": 1, "b": [1, 2]}\n```\nmore'
        assert extract_json_object(text) == {"a": 1, "b": [1, 2]}

    def test_parses_inline_json(self) -> None:
        text = "noise then {\"a\": 1, \"b\": 2} trailing"
        assert extract_json_object(text) == {"a": 1, "b": 2}

    def test_returns_none_for_garbage(self) -> None:
        assert extract_json_object("no json here") is None


class TestPlanArtifact:
    def test_defaults(self) -> None:
        artifact = PlanArtifact()
        assert artifact.summary == "Claude produced an implementation plan."
        assert artifact.steps == []

    def test_normalises_string_lists(self) -> None:
        artifact = PlanArtifact.model_validate(
            {
                "summary": "  ok  ",
                "steps": ["a", "  b  ", None, "", "c"],
                "questions_for_user": "single",
            }
        )
        assert artifact.summary == "ok"
        assert artifact.steps == ["a", "b", "c"]
        assert artifact.questions_for_user == ["single"]


class TestPlanReviewArtifact:
    def test_invalid_verdict_falls_back(self) -> None:
        artifact = PlanReviewArtifact.model_validate({"verdict": "weird"})
        assert artifact.verdict == "needs_user"

    def test_valid_verdict_preserved(self) -> None:
        artifact = PlanReviewArtifact.model_validate({"verdict": "ok"})
        assert artifact.verdict == "ok"


class TestImplementationArtifact:
    def test_legacy_aliases(self) -> None:
        artifact = ImplementationArtifact.from_raw(
            {"files": ["a.py"], "checks": ["pytest"]}
        )
        assert artifact.files_changed == ["a.py"]
        assert artifact.checks_run == ["pytest"]

    def test_sanitizes_nested_pushed_back_findings(self) -> None:
        artifact = ImplementationArtifact.model_validate(
            {
                "findings_pushed_back": [
                    {
                        "title": "Visible <system-reminder>hidden</system-reminder>title",
                        "rationale": "Keep <system-reminder>secret</system-reminder>minimal",
                    }
                ]
            }
        )

        assert artifact.findings_pushed_back == [
            {"title": "Visible title", "rationale": "Keep minimal"}
        ]


class TestImplementationReviewArtifact:
    def test_unparseable_returns_blocking_decision(self) -> None:
        artifact = ImplementationReviewArtifact.unparseable()
        assert artifact.verdict == "needs_human"
        assert artifact.decisions and artifact.decisions[0].blocking


class TestParseArtifact:
    def test_parses_typed_artifact(self) -> None:
        text = '```json\n{"summary": "ok", "steps": ["a"]}\n```'
        plan = parse_artifact(PlanArtifact, text)
        assert plan is not None
        assert plan.summary == "ok"
        assert plan.steps == ["a"]

    def test_returns_none_for_invalid(self) -> None:
        assert parse_artifact(PlanArtifact, "no json") is None
