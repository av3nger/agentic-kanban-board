from datetime import datetime, timezone

from app.artifacts.models import PlanArtifact
from app.db.enums import (
    AgentRunStatus,
    AgentType,
    DecisionSource,
    DecisionType,
    FindingSeverity,
    FindingStatus,
)
from app.streaming.events import (
    ArtifactStreamEvent,
    DecisionStreamEvent,
    FindingStreamEvent,
    HumanInputStreamEvent,
    PermissionInterrupt,
    QuestionsInterrupt,
    RunStatusStreamEvent,
    TaskStreamEvent,
    TerminalStreamEvent,
)
from app.streaming.legacy import to_legacy_event


def _ts() -> datetime:
    return datetime(2026, 1, 1, tzinfo=timezone.utc)


class TestToLegacyEvent:
    def test_task_running(self) -> None:
        event = TaskStreamEvent(node_id="claude_plan", label="Plan", status="running")
        legacy = to_legacy_event(event, event_id=1, work_item_id=42, created_at=_ts())
        assert legacy["event_type"] == "graph_node_started"
        assert legacy["payload_json"]["node_id"] == "claude_plan"
        assert legacy["payload_json"]["status"] == "running"

    def test_task_completed_maps_to_success(self) -> None:
        event = TaskStreamEvent(node_id="x", label="X", status="completed", detail="done")
        legacy = to_legacy_event(event, event_id=1, work_item_id=1)
        assert legacy["event_type"] == "graph_node_completed"
        assert legacy["payload_json"]["status"] == "success"
        assert legacy["message"] == "done"

    def test_artifact_payload_carries_typed_data(self) -> None:
        event = ArtifactStreamEvent(
            node_id="claude_plan",
            artifact_type="plan",
            plan=PlanArtifact(summary="hi", steps=["a"]),
            summary_text="Plan: hi",
        )
        legacy = to_legacy_event(event, event_id=1, work_item_id=1)
        assert legacy["event_type"] == "graph_node_output"
        assert legacy["payload_json"]["display"] == "artifact"
        assert legacy["payload_json"]["artifact_type"] == "plan"
        assert legacy["payload_json"]["artifact"]["summary"] == "hi"

    def test_terminal_event_sanitizes_internal_reminders(self) -> None:
        event = TerminalStreamEvent(
            node_id="claude_plan",
            chunk="hello <system-reminder>hidden</system-reminder>world",
            stream="stdout",
        )
        legacy = to_legacy_event(event, event_id=1, work_item_id=1)
        assert legacy["event_type"] == "graph_node_output"
        assert legacy["payload_json"]["chunk"] == "hello world"
        assert legacy["payload_json"]["streams"] == ["stdout"]

    def test_questions_interrupt(self) -> None:
        event = HumanInputStreamEvent(
            interrupt_id="abc",
            payload=QuestionsInterrupt(questions=["q1", "q2"]),
        )
        legacy = to_legacy_event(event, event_id=1, work_item_id=1)
        assert legacy["event_type"] == "questions_pending"
        assert legacy["payload_json"]["type"] == "questions"
        assert legacy["payload_json"]["questions"] == ["q1", "q2"]

    def test_permission_interrupt(self) -> None:
        event = HumanInputStreamEvent(
            interrupt_id="x",
            payload=PermissionInterrupt(message="grant edit", worktree_path="/tmp/x"),
        )
        legacy = to_legacy_event(event, event_id=1, work_item_id=1)
        assert legacy["event_type"] == "permission_required"
        assert legacy["payload_json"]["worktree_path"] == "/tmp/x"

    def test_decision_event(self) -> None:
        event = DecisionStreamEvent(
            decision_id=7,
            decision_type=DecisionType.ASSUMPTION,
            summary="assumed Foo",
            source=DecisionSource.CLAUDE,
            blocking=False,
        )
        legacy = to_legacy_event(event, event_id=1, work_item_id=1)
        assert legacy["event_type"] == "decision_recorded"
        assert legacy["payload_json"]["decision_type"] == "assumption"

    def test_finding_event(self) -> None:
        event = FindingStreamEvent(
            finding_id=11,
            title="bug",
            severity=FindingSeverity.HIGH,
            blocking=True,
            status=FindingStatus.OPEN,
        )
        legacy = to_legacy_event(event, event_id=1, work_item_id=1)
        assert legacy["event_type"] == "review_finding_recorded"
        assert legacy["payload_json"]["severity"] == "high"
        assert legacy["payload_json"]["blocking"] is True

    def test_run_status_event(self) -> None:
        event = RunStatusStreamEvent(
            run_id=3,
            agent_type=AgentType.CLAUDE,
            status=AgentRunStatus.COMPLETED,
        )
        legacy = to_legacy_event(event, event_id=1, work_item_id=1)
        assert legacy["event_type"] == "agent_run_completed"
