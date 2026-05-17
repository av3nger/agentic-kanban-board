"""ImplementationArtifact must round-trip the ``decisions`` JSON field."""

from __future__ import annotations

from app.artifacts.models import ImplementationArtifact
from app.db.enums import DecisionType


class TestImplementationArtifactDecisions:
    def test_decisions_are_typed(self) -> None:
        artifact = ImplementationArtifact.from_raw(
            {
                "summary": "ok",
                "decisions": [
                    {
                        "type": "implementation_choice",
                        "summary": "chose lib X over Y",
                        "rationale": "smaller deps",
                        "blocking": False,
                    },
                    {
                        "type": "test_choice",
                        "summary": "skipped E2E",
                        "blocking": False,
                    },
                ],
            }
        )
        assert len(artifact.decisions) == 2
        first, second = artifact.decisions
        assert first.type == DecisionType.IMPLEMENTATION_CHOICE
        assert first.summary == "chose lib X over Y"
        assert first.rationale == "smaller deps"
        assert second.type == DecisionType.TEST_CHOICE

    def test_invalid_decision_type_falls_back_to_assumption(self) -> None:
        artifact = ImplementationArtifact.from_raw(
            {"decisions": [{"type": "weird_type", "summary": "x"}]}
        )
        assert artifact.decisions[0].type == DecisionType.ASSUMPTION

    def test_non_dict_decisions_are_dropped(self) -> None:
        artifact = ImplementationArtifact.from_raw(
            {"decisions": ["string", 42, {"type": "assumption", "summary": "valid"}]}
        )
        assert len(artifact.decisions) == 1
        assert artifact.decisions[0].summary == "valid"

    def test_default_decisions_empty(self) -> None:
        assert ImplementationArtifact().decisions == []
