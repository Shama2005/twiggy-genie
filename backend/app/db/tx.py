"""Shared database transaction and retry helpers for SQLite and PostgreSQL."""

import random
import time
from datetime import datetime, timezone

from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

MAX_TX_RETRIES = 5

# PostgreSQL transient SQLSTATEs safe to retry after full rollback:
# 40001 = serialization_failure, 40P01 = deadlock_detected.
_POSTGRES_RETRYABLE_SQLSTATES = frozenset({"40001", "40P01"})


def utcnow() -> datetime:
    """Return current timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


def dialect_name(db: Session) -> str:
    """Return SQLAlchemy dialect name for the session's bound engine."""
    return db.get_bind().dialect.name


def is_transient_sqlite_lock(exc: OperationalError) -> bool:
    """Identify transient SQLite writer-contention lock/busy errors."""
    message = str(exc).lower()
    return "locked" in message or "busy" in message


def is_transient_postgres_error(exc: OperationalError) -> bool:
    """Identify retryable PostgreSQL deadlock/serialization errors (never constraint errors)."""
    orig = getattr(exc, "orig", None)
    sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    return isinstance(sqlstate, str) and sqlstate in _POSTGRES_RETRYABLE_SQLSTATES


def is_retryable_db_error(db: Session, exc: OperationalError) -> bool:
    """Return True only for recognized transient contention errors for the active dialect."""
    dialect = dialect_name(db)
    if dialect == "sqlite":
        return is_transient_sqlite_lock(exc)
    if dialect == "postgresql":
        return is_transient_postgres_error(exc)
    return False


def begin_write_transaction(db: Session) -> None:
    """Start a write-locked transaction on SQLite before any SELECT runs.

    If FastAPI's auth dependency already opened an implicit read transaction on the
    shared Session, roll it back cleanly first so `BEGIN IMMEDIATE` acquires the lock
    directly before service-level reads execute. On PostgreSQL, row-level locking
    is performed via `SELECT ... FOR UPDATE` inside the active transaction.
    """
    if dialect_name(db) == "sqlite":
        if db.in_transaction():
            db.rollback()
        db.execute(text("BEGIN IMMEDIATE"))


def backoff(attempt: int) -> None:
    """Small jittered backoff between bounded transaction retries."""
    time.sleep(0.015 * (attempt + 1) + random.uniform(0.0, 0.015))
