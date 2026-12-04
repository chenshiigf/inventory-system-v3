"""SQLite-first SQLAlchemy engine, session factory, and transaction helpers."""

from __future__ import annotations

import sqlite3
from collections.abc import Generator
from pathlib import Path

from fastapi import Request
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


class Base(DeclarativeBase):
    pass


def _is_file_sqlite(database_url: str) -> bool:
    parsed_url = make_url(database_url)
    database_path = parsed_url.database
    return (
        parsed_url.get_backend_name() == "sqlite"
        and bool(database_path)
        and database_path != ":memory:"
        and not database_path.startswith("file:")
    )


def ensure_sqlite_database_directory(database_url: str) -> None:
    if not _is_file_sqlite(database_url):
        return
    database_path = make_url(database_url).database
    assert database_path is not None
    Path(database_path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)


def create_db_engine(database_url: str) -> Engine:
    ensure_sqlite_database_directory(database_url)
    parsed_url = make_url(database_url)
    is_sqlite = parsed_url.get_backend_name() == "sqlite"
    file_sqlite = _is_file_sqlite(database_url)

    engine = create_engine(
        database_url,
        connect_args={"check_same_thread": False} if is_sqlite else {},
        pool_pre_ping=True,
    )

    if is_sqlite:

        @event.listens_for(engine, "connect")
        def _configure_sqlite(dbapi_connection, _connection_record) -> None:
            if isinstance(dbapi_connection, sqlite3.Connection):
                cursor = dbapi_connection.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.execute("PRAGMA busy_timeout=5000")
                if file_sqlite:
                    cursor.execute("PRAGMA journal_mode=WAL")
                    cursor.execute("PRAGMA synchronous=NORMAL")
                cursor.close()

    return engine


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
    )


def begin_write_transaction(db: Session) -> None:
    """Acquire SQLite's write reservation before reading counters or mutating state."""
    if db.get_bind().dialect.name == "sqlite" and not db.in_transaction():
        db.execute(text("BEGIN IMMEDIATE"))


def get_db(request: Request) -> Generator[Session, None, None]:
    session_factory: sessionmaker[Session] = request.app.state.session_factory
    db = session_factory()
    try:
        yield db
    finally:
        db.close()
