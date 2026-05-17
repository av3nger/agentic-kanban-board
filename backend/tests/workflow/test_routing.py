from app.artifacts.models import (
    ImplementationReviewArtifact,
    PlanArtifact,
    PlanReviewArtifact,
    ReviewFindingArtifact,
)
from app.workflow.routing import (
    PLAN_REVISION_LIMIT,
    next_after_ask_user,
    next_after_plan,
    next_after_plan_review,
    next_after_review,
)


def _plan(*, steps: list[str] | None = None, questions: list[str] | None = None) -> PlanArtifact:
    return PlanArtifact(
        steps=steps or [],
        questions_for_user=questions or [],
    )


def _review(verdict: str = "ok", questions: list[str] | None = None) -> PlanReviewArtifact:
    return PlanReviewArtifact(verdict=verdict, questions_for_user=questions or [])  # type: ignore[arg-type]


class TestNextAfterPlan:
    def test_actionable_plan_with_questions_still_reviews(self) -> None:
        # Codex must review the plan even when there are questions; the
        # questions get asked together with any review questions afterwards.
        state = {"plan": _plan(steps=["s"], questions=["why?"])}
        assert next_after_plan(state) == "plan_review"

    def test_actionable_plan_routes_to_review(self) -> None:
        state = {"plan": _plan(steps=["s"])}
        assert next_after_plan(state) == "plan_review"

    def test_non_actionable_plan_with_questions_asks_user(self) -> None:
        state = {"plan": _plan(questions=["what?"])}
        assert next_after_plan(state) == "ask_user"

    def test_non_actionable_plan_without_questions_blocks(self) -> None:
        state = {"plan": _plan()}
        assert next_after_plan(state) == "block"


class TestNextAfterPlanReview:
    def test_ok_proceeds_to_develop(self) -> None:
        state = {"plan": _plan(steps=["s"]), "plan_review": _review("ok")}
        assert next_after_plan_review(state) == "develop"

    def test_unsafe_blocks(self) -> None:
        state = {"plan": _plan(steps=["s"]), "plan_review": _review("unsafe")}
        assert next_after_plan_review(state) == "block"

    def test_revise_under_cap_returns_to_plan(self) -> None:
        state = {
            "plan": _plan(steps=["s"]),
            "plan_review": _review("revise"),
            "plan_revision_count": 0,
        }
        assert next_after_plan_review(state) == "plan"

    def test_revise_at_cap_proceeds_with_actionable_plan(self) -> None:
        state = {
            "plan": _plan(steps=["s"]),
            "plan_review": _review("revise"),
            "plan_revision_count": PLAN_REVISION_LIMIT,
        }
        assert next_after_plan_review(state) == "develop"

    def test_review_questions_route_to_ask_user(self) -> None:
        state = {
            "plan": _plan(steps=["s"]),
            "plan_review": _review("needs_user", questions=["which framework?"]),
        }
        assert next_after_plan_review(state) == "ask_user"


class TestNextAfterReview:
    def test_pass_routes_to_human_review(self) -> None:
        state = {"review": ImplementationReviewArtifact(verdict="pass")}  # type: ignore[arg-type]
        assert next_after_review(state, max_review_rounds=2) == "human_review"

    def test_blocking_fail_routes_to_review_response(self) -> None:
        review = ImplementationReviewArtifact(
            verdict="fail",
            findings=[ReviewFindingArtifact(blocking=True, severity="high")],
        )
        state = {"review": review, "review_response_count": 0}
        assert next_after_review(state, max_review_rounds=2) == "review_response"

    def test_blocking_fail_at_cap_routes_to_block(self) -> None:
        review = ImplementationReviewArtifact(
            verdict="fail",
            findings=[ReviewFindingArtifact(blocking=True, severity="high")],
        )
        state = {"review": review, "review_response_count": 2}
        assert next_after_review(state, max_review_rounds=2) == "block"

    def test_non_blocking_fail_routes_to_human(self) -> None:
        review = ImplementationReviewArtifact(
            verdict="fail",
            findings=[ReviewFindingArtifact(blocking=False, severity="low")],
        )
        state = {"review": review, "review_response_count": 0}
        assert next_after_review(state, max_review_rounds=2) == "human_review"


class TestNextAfterAskUser:
    def test_actionable_plan_with_ok_review_proceeds(self) -> None:
        state = {
            "plan": _plan(steps=["s"]),
            "plan_review": _review("ok"),
        }
        assert next_after_ask_user(state) == "develop"

    def test_no_review_yet_routes_to_review(self) -> None:
        state = {"plan": _plan(steps=["s"])}
        assert next_after_ask_user(state) == "plan_review"
