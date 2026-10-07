"""SQLite connection management."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from app.database.schema import SCHEMA_SQL


class Database:
    """A single SQLite connection with schema initialization.

    All queries elsewhere in the codebase use parameterized statements.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        if str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(str(self.path))
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA foreign_keys = ON")

    @property
    def connection(self) -> sqlite3.Connection:
        return self._connection

    def initialize(self) -> None:
        """Create tables/indexes if they do not exist (idempotent)."""
        self._connection.executescript(SCHEMA_SQL)
        self._connection.commit()

    def close(self) -> None:
        self._connection.close()

    def __enter__(self) -> Database:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


__all__ = ["Database"]
