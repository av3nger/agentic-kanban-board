"""Async LangGraph checkpointer helpers."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver

from app.db.session import database_url

_TEST_CHECKPOINTER = InMemorySaver()


def _is_sqlite() -> bool:
    return database_url().startswith("sqlite") or os.getenv("KANBAN_TEST_MODE") == "1"


@asynccontextmanager
async def workflow_checkpointer() -> AsyncIterator[BaseCheckpointSaver]:
    """Yield a checkpointer for the duration of a workflow execution.

    For Postgres, opens an :class:`AsyncPostgresSaver` context. For SQLite or
    test mode, returns a shared in-memory saver so a single thread of execution
    can be replayed across calls.
    """
    if _is_sqlite():
        yield _TEST_CHECKPOINTER
        return

    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    url = _async_psycopg_url(database_url())
    async with AsyncPostgresSaver.from_conn_string(url) as saver:
        await saver.setup()
        yield saver


def _async_psycopg_url(url: str) -> str:
    """Return a psycopg-async DSN string for ``AsyncPostgresSaver``."""
    if url.startswith("postgresql+psycopg_async://"):
        return url.replace("postgresql+psycopg_async://", "postgresql://", 1)
    if url.startswith("postgresql+psycopg://"):
        return url.replace("postgresql+psycopg://", "postgresql://", 1)
    return url
