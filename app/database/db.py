"""SQLite connection management."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from app.database.schema import SCHEMA_SQL, SCHEMA_VERSION

# The follow-up columns are the newest addition to ``outreach_drafts``. Their
# presence (``follow_up_of`` in particular) marks a drafts table that matches the
# current layout; anything older is rebuilt during :meth:`Database._migrate`.
_FOLLOWUP_MARKER_COLUMN = "follow_up_of"
# The per-draft purpose (marketing vs transactional) is the next addition after
# the follow-up columns; its presence marks a fully current drafts table.
_PURPOSE_MARKER_COLUMN = "purpose"


def _drafts_schema_current(table_sql: str) -> bool:
    return (
        "'REPLIED'" in table_sql
        and "edited_at" in table_sql
        and _FOLLOWUP_MARKER_COLUMN in table_sql
        and _PURPOSE_MARKER_COLUMN in table_sql
    )


def _table_columns(connection: sqlite3.Connection, table: str) -> list[str]:
    """Return the column names of ``table`` (empty if it does not exist)."""
    rows = connection.execute(f"PRAGMA table_info({table})").fetchall()
    return [str(row[1]) for row in rows]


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

    @property
    def schema_version(self) -> int:
        """The on-disk schema version stored in SQLite's ``user_version``."""
        return int(self._connection.execute("PRAGMA user_version").fetchone()[0])

    def initialize(self) -> None:
        """Create tables/indexes if they do not exist (idempotent).

        Any stale ``outreach_drafts`` table is rebuilt first, then the full
        schema (including indexes) is applied, and finally the applied version is
        recorded so a future release can detect (and refuse) a database written
        by newer code. Migrating before the script matters because a stale table
        can lack columns that newer indexes reference.
        """
        self._migrate()
        self._connection.executescript(SCHEMA_SQL)
        self._record_schema_version()
        self._connection.commit()

    def _record_schema_version(self) -> None:
        """Validate and stamp ``PRAGMA user_version``.

        A database from a newer release than this code understands is refused
        rather than silently misread. ``SCHEMA_VERSION`` is an int constant, so
        interpolating it into the statement carries no injection risk (the
        pragma does not accept bound parameters).
        """
        current = self.schema_version
        if current > SCHEMA_VERSION:
            raise RuntimeError(
                f"database schema version {current} is newer than supported "
                f"{SCHEMA_VERSION}; upgrade Lead Agent before opening it"
            )
        if current != SCHEMA_VERSION:
            self._connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def _migrate(self) -> None:
        """Rebuild ``outreach_drafts`` when it predates the current schema.

        SQLite cannot alter a CHECK constraint in place, so an outdated drafts
        table is renamed, recreated from the current schema and its rows copied
        forward. The rebuild is additive: only columns shared by the legacy and
        current tables are copied (so every original value survives) and any new
        column takes its DDL default. Intersecting columns dynamically means a
        table one migration behind (for example missing only the follow-up
        columns) is handled without a per-version code path.

        The rename runs with ``legacy_alter_table`` enabled so SQLite leaves
        other tables' ``REFERENCES`` clauses untouched. Otherwise the rename
        would rewrite ``outreach_send_attempts.draft_id`` to point at the
        temporary ``outreach_drafts_legacy`` name, and dropping that table at
        the end of the migration would leave an upgraded database unable to
        record any further send attempts.
        """
        row = self._connection.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='outreach_drafts'"
        ).fetchone()
        if row is None or not row[0] or _drafts_schema_current(str(row[0])):
            return
        self._connection.commit()
        self._connection.execute("PRAGMA foreign_keys = OFF")
        self._connection.execute("PRAGMA legacy_alter_table = ON")
        try:
            self._connection.executescript(
                "ALTER TABLE outreach_drafts RENAME TO outreach_drafts_legacy;"
            )
            self._connection.executescript(SCHEMA_SQL)
            target = _table_columns(self._connection, "outreach_drafts")
            legacy = set(_table_columns(self._connection, "outreach_drafts_legacy"))
            copy_columns = [name for name in target if name in legacy]
            column_list = ", ".join(copy_columns)
            self._connection.execute(
                f"INSERT INTO outreach_drafts ({column_list}) "  # noqa: S608
                f"SELECT {column_list} FROM outreach_drafts_legacy"  # noqa: S608
            )
            self._connection.execute("DROP TABLE outreach_drafts_legacy")
            self._connection.commit()
        finally:
            self._connection.execute("PRAGMA foreign_keys = ON")
            self._connection.execute("PRAGMA legacy_alter_table = OFF")

    def close(self) -> None:
        self._connection.close()

    def __del__(self) -> None:
        # Best-effort safety net for callers that drop a Database without
        # closing it. Explicit ``close`` (or the context-manager protocol) is
        # still preferred for deterministic release; this only keeps an
        # abandoned connection from emitting a ResourceWarning when garbage
        # collected (Python 3.14 surfaces that as suite noise). ``close`` is
        # idempotent, so double-closing after an explicit close is harmless.
        try:
            self._connection.close()
        except Exception:  # noqa: BLE001 - __del__ must never raise
            pass

    def __enter__(self) -> Database:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


__all__ = ["Database"]
