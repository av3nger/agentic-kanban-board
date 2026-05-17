from __future__ import annotations


def test_documented_app_main_entrypoint_imports() -> None:
    from app.main import app

    assert app.title == "Agentic Project Board"
