"""Per-request access to the existing SQLite engine.

The dashboard never changes ``Database``/``Repository``; it opens a fresh
connection per request or job (safe under threads) and enables WAL plus a
busy timeout so concurrent readers and the CLI do not collide.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from app.config.settings import Settings
from app.database.db import Database
from app.database.repository import Repository


@contextmanager
def open_engine(
    settings: Settings, *, wal: bool = True, busy_timeout_ms: int = 5000
) -> Iterator[Repository]:
    """Yield a :class:`Repository` backed by a fresh, WAL-enabled connection."""
    database = Database(settings.db_path)
    database.initialize()
    try:
        connection = database.connection
        connection.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
        if wal:
            connection.execute("PRAGMA journal_mode = WAL")
        yield Repository(database)
    finally:
        database.close()


__all__ = ["open_engine"]
