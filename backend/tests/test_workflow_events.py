from __future__ import annotations

from app.workflow_events import artifact_event_payload, terminal_event_payload


def test_artifact_event_payload_matches_existing_contract() -> None:
    artifact = {
        "summary": "Visible <system-reminder>hidden artifact text</system-reminder>artifact",
    }

    payload = artifact_event_payload(
        artifact_type="plan",
        artifact=artifact,
        text="Summary\nVisible <system-reminder>hidden chunk text</system-reminder>chunk",
    )

    assert payload == {
        "display": "artifact",
        "artifact_type": "plan",
        "artifact": {"summary": "Visible artifact"},
        "chunk": "Summary\nVisible chunk",
        "streams": ["summary"],
    }


def test_terminal_event_payload_matches_existing_contract() -> None:
    payload = terminal_event_payload(
        chunk="stdout <system-reminder>hidden terminal text</system-reminder>line",
        streams=["stdout", "stderr", "stdout"],
    )

    assert payload == {
        "chunk": "stdout line",
        "streams": ["stderr", "stdout"],
    }
