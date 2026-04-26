from __future__ import annotations

import os
from collections.abc import Generator

from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import StaticPool

load_dotenv()

DEFAULT_DATABASE_URL = "postgresql+psycopg://postgres@127.0.0.1:5432/kanban"
DEFAULT_EXPECTED_DATABASE_NAME = "kanban"


def get_database_url() -> str:
    return os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL)


def expected_database_name() -> str:
    return os.getenv("EXPECTED_DATABASE_NAME", DEFAULT_EXPECTED_DATABASE_NAME)


def validate_database_url(database_url: str) -> None:
    if not database_url.startswith("postgresql"):
        return
    url = make_url(database_url)
    expected = expected_database_name()
    if url.database != expected:
        raise RuntimeError(
            "Refusing to start because DATABASE_URL points at database "
            f"{url.database!r}, expected {expected!r}. This app is only allowed to use its own database."
        )


def get_psycopg_database_url(database_url: str | None = None) -> str:
    url = make_url(database_url or DATABASE_URL)
    if not url.drivername.startswith("postgresql"):
        raise RuntimeError("Postgres connection URL requested for a non-Postgres database")
    return url.set(drivername="postgresql").render_as_string(hide_password=False)


def _engine_kwargs(database_url: str) -> dict:
    if database_url.startswith("sqlite"):
        kwargs: dict = {"connect_args": {"check_same_thread": False}}
        if database_url in {"sqlite://", "sqlite:///:memory:", "sqlite+pysqlite:///:memory:"}:
            kwargs["poolclass"] = StaticPool
        return kwargs
    return {"pool_pre_ping": True}


class Base(DeclarativeBase):
    pass


DATABASE_URL = get_database_url()
validate_database_url(DATABASE_URL)
engine = create_engine(DATABASE_URL, future=True, **_engine_kwargs(DATABASE_URL))
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    # Import models before create_all so SQLAlchemy registers every table.
    from app import models  # noqa: F401

    Base.metadata.create_all(bind=engine)
    apply_safe_schema_updates()


def apply_safe_schema_updates() -> None:
    if not DATABASE_URL.startswith("postgresql"):
        return
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE work_items ADD COLUMN IF NOT EXISTS workflow_thread_id VARCHAR(120)"))
        conn.execute(text("ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS process_pid INTEGER"))
        conn.execute(text("ALTER TABLE projects ADD COLUMN IF NOT EXISTS agent_write_access_enabled BOOLEAN DEFAULT FALSE NOT NULL"))
        conn.execute(text("ALTER TABLE projects ADD COLUMN IF NOT EXISTS agent_write_access_approved_at TIMESTAMP WITH TIME ZONE"))
        conn.execute(text("ALTER TABLE projects DROP COLUMN IF EXISTS project_type"))
        conn.execute(text("ALTER TABLE projects DROP COLUMN IF EXISTS worktree_root"))
        conn.execute(text("ALTER TABLE projects DROP COLUMN IF EXISTS test_command"))
        conn.execute(text("ALTER TABLE work_items DROP COLUMN IF EXISTS priority"))
        conn.execute(text("ALTER TABLE work_items DROP COLUMN IF EXISTS sort_order"))
        conn.execute(text("DROP TABLE IF EXISTS test_runs"))
        conn.execute(text("DELETE FROM agent_runs WHERE agent_type = 'test_runner'"))
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_work_items_workflow_thread_id "
                "ON work_items (workflow_thread_id)"
            )
        )


def reset_db_for_tests() -> None:
    from app import models  # noqa: F401

    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
