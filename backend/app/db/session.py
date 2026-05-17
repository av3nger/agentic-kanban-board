"""Async SQLAlchemy session and engine.

A clean schema is created via ``Base.metadata.create_all``; there are no
migrations or auto-alters. Set ``KANBAN_RESET_DB=1`` to drop and recreate
on startup.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import StaticPool

load_dotenv()

DEFAULT_DATABASE_URL = "postgresql+psycopg://postgres@127.0.0.1:5432/kanban"
DEFAULT_EXPECTED_DATABASE_NAME = "kanban"


def database_url() -> str:
    return os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL)


def expected_database_name() -> str:
    return os.getenv("EXPECTED_DATABASE_NAME", DEFAULT_EXPECTED_DATABASE_NAME)


def validate_database_url(url: str) -> None:
    if not url.startswith("postgresql"):
        return
    parsed = make_url(url)
    expected = expected_database_name()
    if parsed.database != expected:
        raise RuntimeError(
            f"Refusing to start because DATABASE_URL points at database {parsed.database!r}, "
            f"expected {expected!r}."
        )


def _async_url(url: str) -> str:
    if url.startswith("postgresql+psycopg://") or url.startswith("postgresql://"):
        return url.replace("postgresql+psycopg://", "postgresql+psycopg_async://", 1).replace(
            "postgresql://", "postgresql+psycopg_async://", 1
        )
    if url.startswith("sqlite:///") or url.startswith("sqlite://"):
        return url.replace("sqlite", "sqlite+aiosqlite", 1)
    return url


def _engine_kwargs(url: str) -> dict[str, object]:
    if url.startswith("sqlite"):
        kwargs: dict[str, object] = {"connect_args": {"check_same_thread": False}}
        if "memory" in url:
            kwargs["poolclass"] = StaticPool
        return kwargs
    return {"pool_pre_ping": True}


class Base(DeclarativeBase):
    pass


_url = database_url()
validate_database_url(_url)


def _build_engine() -> AsyncEngine:
    return create_async_engine(_async_url(_url), future=True, **_engine_kwargs(_url))


async_engine: AsyncEngine = _build_engine()
async_session_factory: async_sessionmaker[AsyncSession] = async_sessionmaker(
    bind=async_engine, autoflush=False, expire_on_commit=False
)


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    """Yield an :class:`AsyncSession` and commit/rollback on exit."""
    session = async_session_factory()
    try:
        yield session
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()


async def init_db() -> None:
    """Create tables if they don't exist. Used on first boot."""
    # Import models so SQLAlchemy registers every table.
    from app.db import models  # noqa: F401  (registers metadata)

    async with async_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def reset_db() -> None:
    """Drop and recreate all tables. Triggered by ``KANBAN_RESET_DB=1``."""
    from app.db import models  # noqa: F401

    async with async_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
