"""SQLite connection management."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from app.database.schema import (
    SCHEMA_SQL,
    SCHEMA_VERSION,
    outreach_drafts_ddl,
    outreach_drafts_index_statements,
)

# The follow-up columns are the newest addition to ``outreach_drafts``. Their
# presence (``follow_up_of`` in particular) marks a drafts table that matches the
# current layout; anything older is rebuilt during :meth:`Database._migrate`.
_FOLLOWUP_MARKER_COLUMN = "follow_up_of"
# The per-draft purpose (marketing vs transactional) is the next addition after
# the follow-up columns; its presence marks a fully current drafts table.
_PURPOSE_MARKER_COLUMN = "purpose"
# The grounded sales strategy/analysis blob is the next addition; its presence
# marks a drafts table that matches the current layout.
_ANALYSIS_MARKER_COLUMN = "analysis_json"
# The exact-version approval fingerprint is the newest addition; its presence is
# part of the current layout check.
_APPROVED_HASH_MARKER_COLUMN = "approved_content_hash"

# Scratch table used to rebuild ``outreach_drafts`` inside the migration
# transaction. It is renamed to ``outreach_drafts`` (and the old tables dropped)
# before the transaction commits, so it never survives a successful migration.
_DRAFTS_REBUILD_TABLE = "outreach_drafts_rebuild"
# Temporary name an interrupted migration may have left the old drafts table
# under. Recovery copies its rows forward rather than dropping it.
_DRAFTS_LEGACY_TABLE = "outreach_drafts_legacy"
# Wait for a concurrent migrator (another connection or process) to release the
# write lock instead of failing immediately with "database is locked".
_BUSY_TIMEOUT_MS = 5000


def _drafts_schema_current(table_sql: str) -> bool:
    return (
        "'REPLIED'" in table_sql
        and "edited_at" in table_sql
        and _FOLLOWUP_MARKER_COLUMN in table_sql
        and _PURPOSE_MARKER_COLUMN in table_sql
        and _ANALYSIS_MARKER_COLUMN in table_sql
        and _APPROVED_HASH_MARKER_COLUMN in table_sql
    )


def _table_columns(connection: sqlite3.Connection, table: str) -> list[str]:
    """Return the column names of ``table`` (empty if it does not exist)."""
    rows = connection.execute(f"PRAGMA table_info({table})").fetchall()
    return [str(row[1]) for row in rows]


def _table_sql(connection: sqlite3.Connection, table: str) -> str | None:
    """Return the ``CREATE TABLE`` DDL of ``table`` (``None`` if it is absent)."""
    row = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    if row is None or not row[0]:
        return None
    return str(row[0])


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
        # Set before ``initialize`` so a concurrent migration/build waits for the
        # lock (in this process or another) instead of failing instantly.
        self._connection.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")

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
        table is rebuilt from the current schema and its rows copied forward.
        The rebuild is additive: only columns shared by the old and current
        tables are copied (so every original value survives) and any new column
        takes its DDL default.

        The whole check-and-rebuild runs under ``BEGIN IMMEDIATE``. SQLite grants
        that write lock to a single connection across threads *and* processes, so
        a second initializer cannot observe the half-built schema: it blocks on
        the lock, then re-checks and finds the table already current. The rebuild
        must not use ``executescript`` -- it commits any open transaction before
        running, which would drop the lock and reopen the race -- so the current
        drafts DDL and its indexes come from
        :mod:`app.database.schema` and are executed statement by statement.

        ``PRAGMA foreign_keys`` is a no-op inside a transaction, so it is toggled
        around the transaction: foreign keys are off while the old drafts table
        is dropped (otherwise ``ON DELETE CASCADE`` would delete send attempts)
        and on again afterwards. ``legacy_alter_table`` keeps the rename from
        rewriting other tables' ``REFERENCES`` clauses.
        """
        if not self._drafts_migration_needed():
            return
        connection = self._connection
        # ``PRAGMA foreign_keys`` has no effect while a transaction is open and
        # ``BEGIN IMMEDIATE`` cannot nest, so start from a clean autocommit state.
        connection.commit()
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.execute("PRAGMA legacy_alter_table = ON")
        try:
            connection.execute("BEGIN IMMEDIATE")
            try:
                self._rebuild_outreach_drafts()
            except BaseException:
                connection.rollback()
                raise
            else:
                connection.commit()
        finally:
            connection.execute("PRAGMA legacy_alter_table = OFF")
            connection.execute("PRAGMA foreign_keys = ON")

    def _drafts_migration_needed(self) -> bool:
        """Cheap, unlocked check for whether a drafts rebuild may be required.

        This only decides whether to take the migration lock; the authoritative
        check runs again under ``BEGIN IMMEDIATE`` (see
        :meth:`_rebuild_outreach_drafts`). A fresh database (no drafts table) and
        an already-current table both skip the lock entirely.
        """
        drafts_sql = _table_sql(self._connection, "outreach_drafts")
        if _table_sql(self._connection, _DRAFTS_LEGACY_TABLE) is not None:
            # A leftover legacy table always needs handling, even if the current
            # table already looks right (an interrupted migration).
            return True
        if drafts_sql is None:
            return False
        return not _drafts_schema_current(drafts_sql)

    def _rebuild_outreach_drafts(self) -> None:
        """Rebuild ``outreach_drafts`` in place; called inside an IMMEDIATE txn.

        The schema is re-read here, *after* the write lock is held, so the state
        seen is the state acted on. Rows are copied from the current table and
        any legacy table into a scratch table, which is only promoted once the
        copy succeeds; the old tables are dropped at the end.
        """
        connection = self._connection
        drafts_sql = _table_sql(connection, "outreach_drafts")
        drafts_exists = drafts_sql is not None
        legacy_exists = _table_sql(connection, _DRAFTS_LEGACY_TABLE) is not None
        drafts_current = drafts_exists and _drafts_schema_current(drafts_sql or "")

        # Another initializer may have finished while we waited for the lock; a
        # fresh database needs no rebuild at all.
        if not legacy_exists and (not drafts_exists or drafts_current):
            return

        # Preserve the current table's rows first (most recent), then fill gaps
        # from a leftover legacy table. ``id`` de-duplication below keeps the
        # merge conflict-free when both tables hold the same drafts.
        sources: list[str] = []
        if drafts_exists:
            sources.append("outreach_drafts")
        if legacy_exists:
            sources.append(_DRAFTS_LEGACY_TABLE)

        connection.execute(f"DROP TABLE IF EXISTS {_DRAFTS_REBUILD_TABLE}")
        connection.execute(outreach_drafts_ddl(_DRAFTS_REBUILD_TABLE))
        target_columns = _table_columns(connection, _DRAFTS_REBUILD_TABLE)
        for source in sources:
            source_columns = set(_table_columns(connection, source))
            copy_columns = [name for name in target_columns if name in source_columns]
            if not copy_columns:
                continue
            column_list = ", ".join(copy_columns)
            connection.execute(  # noqa: S608 - identifiers from PRAGMA, not user input
                f"INSERT INTO {_DRAFTS_REBUILD_TABLE} ({column_list}) "
                f"SELECT {column_list} FROM {source} "
                f"WHERE {source}.id NOT IN (SELECT id FROM {_DRAFTS_REBUILD_TABLE})"
            )

        if drafts_exists:
            connection.execute("DROP TABLE outreach_drafts")
        if legacy_exists:
            connection.execute(f"DROP TABLE {_DRAFTS_LEGACY_TABLE}")
        connection.execute(
            f"ALTER TABLE {_DRAFTS_REBUILD_TABLE} RENAME TO outreach_drafts"
        )
        for statement in outreach_drafts_index_statements():
            connection.execute(statement)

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
