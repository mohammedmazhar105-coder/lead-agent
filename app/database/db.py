"""SQLite connection management."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from app.database.schema import SCHEMA_SQL, SCHEMA_VERSION

# Columns that existed before outreach drafts gained the QUEUED/REPLIED/BOUNCED
# statuses and the operator lifecycle timestamps (edited_at/queued_at/
# replied_at/bounced_at). Used only to copy rows forward during the additive
# rebuild below; the new columns fall back to their DDL defaults.
_LEGACY_DRAFT_COLUMNS = (
    "id, campaign_id, business_id, recipient_email, recipient_email_norm, "
    "recipient_source, subject, body, status, model, confidence, "
    "weakness_summary, evidence_json, validation_json, ungrounded_json, "
    "created_at, updated_at, approved_at, sent_at"
)


def _drafts_schema_current(table_sql: str) -> bool:
    return "'REPLIED'" in table_sql and "edited_at" in table_sql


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

        A final schema pass runs after :meth:`_migrate` so indexes dropped by a
        rebuild are recreated. The applied version is then recorded so a future
        release can detect (and refuse) a database written by newer code.
        """
        self._connection.executescript(SCHEMA_SQL)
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
        forward. The rebuild is additive: legacy rows keep every original value
        and new columns take their defaults.
        """
        row = self._connection.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='outreach_drafts'"
        ).fetchone()
        if row is None or not row[0] or _drafts_schema_current(str(row[0])):
            return
        self._connection.commit()
        self._connection.execute("PRAGMA foreign_keys = OFF")
        try:
            self._connection.executescript(
                "ALTER TABLE outreach_drafts RENAME TO outreach_drafts_legacy;"
            )
            self._connection.executescript(SCHEMA_SQL)
            self._connection.execute(
                f"INSERT INTO outreach_drafts ({_LEGACY_DRAFT_COLUMNS}) "
                f"SELECT {_LEGACY_DRAFT_COLUMNS} FROM outreach_drafts_legacy"
            )
            self._connection.execute("DROP TABLE outreach_drafts_legacy")
            self._connection.commit()
        finally:
            self._connection.execute("PRAGMA foreign_keys = ON")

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
