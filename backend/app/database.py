from __future__ import annotations

import os
from collections.abc import Generator

from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import StaticPool

load_dotenv()

DEFAULT_DATABASE_URL = "postgresql+psycopg://postgres@127.0.0.1:5432/kanban"


def get_database_url() -> str:
    return os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL)


def _engine_kwargs(database_url: str) -> dict:
    if database_url.startswith("sqlite"):
        kwargs: dict = {"connect_args": {"check_same_thread": False}}
        if database_url in {"sqlite://", "sqlite:///:memory:", "sqlite+pysqlite:///:memory:"}:
            kwargs["poolclass"] = StaticPool
        return kwargs
    return {"pool_pre_ping": True}


def _quote_postgres_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def ensure_database_exists(database_url: str) -> None:
    if not database_url.startswith("postgresql"):
        return

    url = make_url(database_url)
    database_name = url.database
    if not database_name or database_name in {"postgres", "template1", "template0"}:
        return

    maintenance_url = url.set(database="postgres")
    maintenance_engine = create_engine(
        maintenance_url,
        future=True,
        isolation_level="AUTOCOMMIT",
        pool_pre_ping=True,
    )
    try:
        with maintenance_engine.connect() as conn:
            exists = conn.scalar(
                text("select 1 from pg_database where datname = :database_name"),
                {"database_name": database_name},
            )
            if not exists:
                conn.execute(text(f"CREATE DATABASE {_quote_postgres_identifier(database_name)}"))
    except OperationalError as exc:
        raise RuntimeError(
            "Could not connect to local Postgres. Set DATABASE_URL to a role/database "
            f"that exists and can create tables. Tried: {database_url}"
        ) from exc
    finally:
        maintenance_engine.dispose()


class Base(DeclarativeBase):
    pass


DATABASE_URL = get_database_url()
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

    ensure_database_exists(DATABASE_URL)
    Base.metadata.create_all(bind=engine)


def reset_db_for_tests() -> None:
    from app import models  # noqa: F401

    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
