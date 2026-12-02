"""Database session management.

SQLite is the runtime DB (file-backed in production at
``/data/fundflow.db`` on the Render persistent disk). For a
portfolio/demo workload we deliberately stay on SQLite — but it
must be configured correctly so single-worker uvicorn can serve
concurrent reads without serialising every transaction through the
default journal.

Two non-default options are set for SQLite:

  1. ``journal_mode=WAL`` — readers do not block writers, and
     writers do not block readers. This is the same option the
     Dockerfile comment has long recommended; PROMPT 5 applies
     it.
  2. ``busy_timeout=5000`` (5 s) — instead of raising
     ``OperationalError: database is locked`` on the first
     contention, SQLite waits up to 5 seconds for the lock.
     5 seconds is generous for the actual workload (one writer,
     one reader) but short enough that a stuck writer does not
     block a request forever.

The PRAGMAs are issued in an ``event.listens_for(engine, "connect")``
hook so they apply to every new connection (including pooled ones).
The hook is a no-op for non-SQLite databases, so PostgreSQL /
MySQL deployments are unaffected.

A separate one-shot check in ``main.py`` (``_ensure_sqlite_wal``)
verifies the configured mode after startup so a misconfigured
deployment fails loud rather than silently.
"""
from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker

from app.core.config import settings

logger = logging.getLogger("fundflow.db")


def _is_sqlite(database_url: str) -> bool:
    """True when DATABASE_URL targets a SQLite file or :memory:."""
    return database_url.startswith("sqlite")


def _sqlite_connect_listener(dbapi_connection: Any, _connection_record: Any) -> None:
    """PRAGMAs applied to every new SQLite connection."""
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.execute("PRAGMA synchronous=NORMAL")
    finally:
        cursor.close()


# Create database engine. SQLite needs check_same_thread=False because
# the single uvicorn worker reuses connections across async tasks;
# the WAL + busy_timeout settings above keep that reuse safe.
_engine_kwargs: dict = {}
if _is_sqlite(settings.DATABASE_URL):
    _engine_kwargs["connect_args"] = {"check_same_thread": False}

engine = create_engine(
    settings.DATABASE_URL,
    echo=settings.DEBUG,
    future=True,
    **_engine_kwargs,
)

# Attach the WAL hook only on SQLite. ``listen`` accepts a target
# engine so the hook is scoped.
if _is_sqlite(settings.DATABASE_URL):
    event.listen(engine, "connect", _sqlite_connect_listener)
    logger.info(
        "SQLite: enabled WAL journal_mode, busy_timeout=5000, "
        "synchronous=NORMAL"
    )

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()


def get_db():
    """FastAPI dependency yielding a database session.

    Each request gets its own Session. The session is closed on
    exit even if the route raises — see ``finally``.
    """
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def get_sqlite_journal_mode() -> str | None:
    """Return the configured SQLite journal mode, or None for non-SQLite.

    Used by ``main.py`` startup checks to verify WAL is actually
    applied (a misconfigured ``connect_args`` silently falls back
    to ``delete`` mode).
    """
    if not _is_sqlite(settings.DATABASE_URL):
        return None
    with engine.connect() as conn:
        from sqlalchemy import text
        mode = conn.execute(text("PRAGMA journal_mode")).scalar()
    return mode
