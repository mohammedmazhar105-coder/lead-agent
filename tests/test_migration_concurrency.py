"""Regression tests for the concurrent ``outreach_drafts`` migration.

The dashboard initializes the database on every request through
``ThreadingHTTPServer`` (and the CLI may run alongside it), so two connections
can migrate the same stale database at once. The old implementation checked
``sqlite_master`` and then renamed the table in separate steps, letting a second
connection observe a half-rebuilt schema and fail with ``no such table:
outreach_drafts`` or ``there is already another table or index with this name:
outreach_drafts_legacy``.

These tests use temporary database files only. They never touch ``data/``.
"""

from __future__ import annotations

import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from app.database.db import Database

# Drafts table one migration behind: it has the extended statuses and
# ``edited_at`` but predates the follow-up columns and ``purpose``. ``__TABLE__``
# lets a test create the same physical layout under the legacy table name.
_STALE_DRAFTS_TEMPLATE = """CREATE TABLE __TABLE__ (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id          INTEGER NOT NULL
        REFERENCES outreach_campaigns(id) ON DELETE CASCADE,
    business_id          INTEGER NOT NULL
        REFERENCES businesses(id) ON DELETE CASCADE,
    recipient_email      TEXT NOT NULL DEFAULT '',
    recipient_email_norm TEXT NOT NULL DEFAULT '',
    recipient_source     TEXT NOT NULL DEFAULT '',
    subject              TEXT NOT NULL DEFAULT '',
    body                 TEXT NOT NULL DEFAULT '',
    status               TEXT NOT NULL CHECK (
        status IN ('DRAFT','QUEUED','APPROVED','REJECTED','SENT','FAILED',
                   'SUPPRESSED','REPLIED','BOUNCED')),
    model                TEXT NOT NULL DEFAULT '',
    confidence           TEXT NOT NULL CHECK (
        confidence IN ('VERIFIED','INFERRED','UNKNOWN')),
    weakness_summary     TEXT NOT NULL DEFAULT '',
    evidence_json        TEXT NOT NULL DEFAULT '[]',
    validation_json      TEXT NOT NULL DEFAULT '[]',
    ungrounded_json      TEXT NOT NULL DEFAULT '[]',
    created_at           TEXT NOT NULL DEFAULT '',
    updated_at           TEXT NOT NULL DEFAULT '',
    approved_at          TEXT NOT NULL DEFAULT '',
    sent_at              TEXT NOT NULL DEFAULT '',
    edited_at            TEXT NOT NULL DEFAULT '',
    queued_at            TEXT NOT NULL DEFAULT '',
    replied_at           TEXT NOT NULL DEFAULT '',
    bounced_at           TEXT NOT NULL DEFAULT '',
    UNIQUE (campaign_id, business_id)
);"""

# Pre-migration support tables (a subset of the real schema) so a stale database
# can already hold a campaign and a recorded send attempt.
_PRE_MIGRATION_SUPPORT_DDL = """
CREATE TABLE outreach_campaigns (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL DEFAULT '',
    goal          TEXT NOT NULL DEFAULT '',
    offer         TEXT NOT NULL DEFAULT '',
    status        TEXT NOT NULL CHECK (
        status IN ('DRAFT','ACTIVE','PAUSED','COMPLETED','CANCELLED')),
    daily_limit   INTEGER NOT NULL DEFAULT 0,
    approved      INTEGER NOT NULL DEFAULT 0,
    approved_at   TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL DEFAULT '',
    updated_at    TEXT NOT NULL DEFAULT ''
);
CREATE TABLE outreach_send_attempts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    draft_id    INTEGER NOT NULL
        REFERENCES outreach_drafts(id) ON DELETE CASCADE,
    campaign_id INTEGER NOT NULL
        REFERENCES outreach_campaigns(id) ON DELETE CASCADE,
    provider    TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL CHECK (status IN ('SENT','FAILED','BLOCKED')),
    message_id  TEXT NOT NULL DEFAULT '',
    error       TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL DEFAULT ''
);
"""

_REPO_ROOT = Path(__file__).resolve().parents[1]

_STALE_DRAFT_ROWS = """
INSERT INTO outreach_drafts (
    id, campaign_id, business_id, recipient_email, subject, body, status,
    confidence, created_at, updated_at
) VALUES (1, 5, 7, 'old@example.com', 'Old subject', 'Old body', 'SENT',
          'INFERRED', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00');
"""


def _stale_drafts_ddl(table: str) -> str:
    return _STALE_DRAFTS_TEMPLATE.replace("__TABLE__", table)


def _seed_stale_database(path: Path) -> None:
    """Create a stale ``outreach_drafts`` table (with one row) at ``path``."""
    connection = sqlite3.connect(str(path))
    try:
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.executescript(_stale_drafts_ddl("outreach_drafts"))
        connection.executescript(_STALE_DRAFT_ROWS)
        connection.commit()
    finally:
        connection.close()


def _qualified_table_names(path: Path) -> set[tuple[str, str]]:
    connection = sqlite3.connect(str(path))
    try:
        rows = connection.execute(
            "SELECT name, type FROM sqlite_master "
            "WHERE name LIKE 'outreach_drafts%'"
        ).fetchall()
    finally:
        connection.close()
    return {(str(row[0]), str(row[1])) for row in rows}


def _assert_current_drafts(path: Path) -> None:
    """Assert the rebuilt layout: one current table, no scratch/legacy leftovers."""
    connection = sqlite3.connect(str(path))
    try:
        ddl_row = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'outreach_drafts'"
        ).fetchone()
        assert ddl_row is not None, "outreach_drafts was not created"
        ddl = str(ddl_row[0])
        assert "purpose" in ddl and "follow_up_of" in ddl and "'REPLIED'" in ddl

        names = {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )}
        assert "outreach_drafts_legacy" not in names
        assert "outreach_drafts_rebuild" not in names

        index_names = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' "
                "AND name LIKE 'idx_outreach_drafts%'"
            )
        }
        assert index_names == {
            "idx_outreach_drafts_campaign",
            "idx_outreach_drafts_status",
            "idx_outreach_drafts_business",
            "idx_outreach_drafts_follow_up",
        }
    finally:
        connection.close()


def test_concurrent_initialize_on_stale_schema_both_succeed(tmp_path: Path) -> None:
    """Two connections racing to migrate the same stale file both complete.

    Started through a barrier so both threads enter ``initialize`` together; the
    post-lock re-check must let whichever loses the write lock finish cleanly.
    """
    path = tmp_path / "concurrent.db"
    _seed_stale_database(path)

    barrier = threading.Barrier(2)
    errors: list[BaseException] = []

    def worker() -> None:
        database = Database(path)
        try:
            barrier.wait(timeout=30)
            database.initialize()
        except BaseException as exc:  # noqa: BLE001 - recorded for the assertion
            errors.append(exc)
        finally:
            database.close()

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert not any(thread.is_alive() for thread in threads), "worker deadlocked"
    assert errors == []
    _assert_current_drafts(path)

    connection = sqlite3.connect(str(path))
    try:
        row = connection.execute(
            "SELECT subject, purpose FROM outreach_drafts WHERE id = 1"
        ).fetchone()
    finally:
        connection.close()
    assert row == ("Old subject", "MARKETING")


def test_stale_table_with_existing_legacy_is_rebuilt_safely(tmp_path: Path) -> None:
    """Reproduces the exact ``already another table ... outreach_drafts_legacy``.

    A crash between the rename and the drop can leave both a stale
    ``outreach_drafts`` and an ``outreach_drafts_legacy``. The old rename-based
    migration then raised ``there is already another table or index with this
    name: outreach_drafts_legacy``; the rebuild must fold both tables into one,
    de-duplicating by ``id``.
    """
    path = tmp_path / "stale_with_legacy.db"
    _seed_stale_database(path)

    connection = sqlite3.connect(str(path))
    try:
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.executescript(_stale_drafts_ddl("outreach_drafts_legacy"))
        connection.execute(
            """
            INSERT INTO outreach_drafts_legacy (
                id, campaign_id, business_id, subject, status, confidence
            ) VALUES (1, 5, 7, 'Legacy duplicate', 'SENT', 'INFERRED')
            """
        )
        connection.execute(
            """
            INSERT INTO outreach_drafts_legacy (
                id, campaign_id, business_id, subject, status, confidence
            ) VALUES (2, 5, 8, 'Legacy extra', 'SENT', 'INFERRED')
            """
        )
        connection.commit()
    finally:
        connection.close()

    database = Database(path)
    try:
        database.initialize()
    finally:
        database.close()

    _assert_current_drafts(path)
    connection = sqlite3.connect(str(path))
    try:
        rows = dict(
            connection.execute("SELECT id, subject FROM outreach_drafts").fetchall()
        )
    finally:
        connection.close()
    # id 1 keeps the current table's value; id 2 comes across from the legacy table.
    assert rows == {1: "Old subject", 2: "Legacy extra"}


def test_leftover_legacy_table_is_merged_and_removed(tmp_path: Path) -> None:
    """An interrupted migration's leftover legacy table is folded in, not lost.

    The current table already exists (so the old code would have raised on the
    rename); a stale row that only exists in the legacy table must survive, and a
    duplicate ``id`` must not be copied twice.
    """
    path = tmp_path / "leftover.db"
    database = Database(path)
    database.initialize()
    connection = database.connection
    connection.execute("PRAGMA foreign_keys = OFF")
    connection.execute(
        """
        INSERT INTO outreach_drafts (id, campaign_id, business_id, subject, status, confidence)
        VALUES (1, 5, 7, 'Current row', 'SENT', 'INFERRED')
        """
    )
    connection.executescript(_stale_drafts_ddl("outreach_drafts_legacy"))
    connection.execute(
        """
        INSERT INTO outreach_drafts_legacy (
            id, campaign_id, business_id, subject, status, confidence
        ) VALUES (1, 5, 7, 'Legacy duplicate', 'SENT', 'INFERRED')
        """
    )
    connection.execute(
        """
        INSERT INTO outreach_drafts_legacy (
            id, campaign_id, business_id, subject, status, confidence
        ) VALUES (999, 5, 8, 'Legacy extra', 'SENT', 'INFERRED')
        """
    )
    connection.commit()
    database.close()

    rebuilt = Database(path)
    try:
        rebuilt.initialize()
    finally:
        rebuilt.close()

    _assert_current_drafts(path)
    connection = sqlite3.connect(str(path))
    try:
        rows = dict(
            connection.execute("SELECT id, subject FROM outreach_drafts").fetchall()
        )
    finally:
        connection.close()
    assert rows == {1: "Current row", 999: "Legacy extra"}


def test_interrupted_migration_recovers_legacy_rows(tmp_path: Path) -> None:
    """Current table absent but legacy present: rows are recovered, not dropped."""
    path = tmp_path / "interrupted.db"
    connection = sqlite3.connect(str(path))
    try:
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.executescript(_PRE_MIGRATION_SUPPORT_DDL)
        connection.executescript(_stale_drafts_ddl("outreach_drafts_legacy"))
        connection.execute(
            """
            INSERT INTO outreach_drafts_legacy (
                id, campaign_id, business_id, subject, status, confidence
            ) VALUES (1, 5, 7, 'Recovered one', 'SENT', 'INFERRED')
            """
        )
        connection.execute(
            """
            INSERT INTO outreach_drafts_legacy (
                id, campaign_id, business_id, subject, status, confidence
            ) VALUES (2, 5, 8, 'Recovered two', 'REPLIED', 'INFERRED')
            """
        )
        connection.commit()
    finally:
        connection.close()

    database = Database(path)
    try:
        database.initialize()
    finally:
        database.close()

    _assert_current_drafts(path)
    connection = sqlite3.connect(str(path))
    try:
        rows = dict(
            connection.execute("SELECT id, subject FROM outreach_drafts").fetchall()
        )
    finally:
        connection.close()
    assert rows == {1: "Recovered one", 2: "Recovered two"}


def test_failed_rebuild_rolls_back_and_restores_pragmas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An error inside the rebuild leaves the database exactly as it was.

    The fault is injected deterministically at the *last* step of the rebuild
    (index creation), so the transaction has already created the scratch table,
    copied the rows, dropped the old table and renamed -- but has not committed.
    The explicit transaction must roll all of that back: the stale table and its
    row survive, no rebuild/legacy table remains, the pragmas are restored, the
    connection is left outside a transaction, and a later clean ``initialize``
    migrates successfully.
    """
    path = tmp_path / "rollback.db"
    _seed_stale_database(path)  # one draft: id = 1, subject = "Old subject"

    def _fail() -> tuple[str, ...]:
        raise RuntimeError("injected failure during rebuild")

    database = Database(path)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(
                "app.database.db.outreach_drafts_index_statements", _fail
            )
            with pytest.raises(RuntimeError, match="injected failure"):
                database.initialize()

        # The aborted transaction is invisible: original table and row survive,
        # and no partial rebuild or renamed legacy table was left behind.
        assert _qualified_table_names(path) == {("outreach_drafts", "table")}
        inspector = sqlite3.connect(str(path))
        try:
            ddl_row = inspector.execute(
                "SELECT sql FROM sqlite_master "
                "WHERE type = 'table' AND name = 'outreach_drafts'"
            ).fetchone()
            assert ddl_row is not None
            assert "purpose" not in str(ddl_row[0])
            rows = inspector.execute(
                "SELECT id, subject FROM outreach_drafts"
            ).fetchall()
        finally:
            inspector.close()
        assert rows == [(1, "Old subject")]

        # The transaction-scoped PRAGMAs were restored and the connection is in
        # autocommit, so the aborted rebuild cannot leave FK enforcement off.
        connection = database.connection
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert connection.execute("PRAGMA legacy_alter_table").fetchone()[0] == 0
        assert connection.in_transaction is False

        # With the fault removed, a clean initialization migrates and keeps the row.
        database.initialize()
        _assert_current_drafts(path)
        cleaned = sqlite3.connect(str(path))
        try:
            migrated = cleaned.execute(
                "SELECT id, subject, purpose FROM outreach_drafts"
            ).fetchall()
        finally:
            cleaned.close()
        assert migrated == [(1, "Old subject", "MARKETING")]
    finally:
        database.close()


def test_migration_preserves_foreign_keys_and_send_attempts(tmp_path: Path) -> None:
    """The drafts rebuild keeps ``outreach_send_attempts`` resolvable and intact."""
    path = tmp_path / "foreign_keys.db"
    connection = sqlite3.connect(str(path))
    try:
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.executescript(_PRE_MIGRATION_SUPPORT_DDL)
        connection.executescript(_stale_drafts_ddl("outreach_drafts"))
        connection.execute(
            "INSERT INTO outreach_campaigns (id, name, status) VALUES (5, 'c', 'ACTIVE')"
        )
        connection.executescript(_STALE_DRAFT_ROWS)
        connection.execute(
            """
            INSERT INTO outreach_send_attempts (id, draft_id, campaign_id, status)
            VALUES (1, 1, 5, 'SENT')
            """
        )
        connection.commit()
    finally:
        connection.close()

    database = Database(path)
    try:
        database.initialize()
        # Seed the parent business row so foreign_key_check has all parents.
        database.connection.execute("INSERT INTO businesses (id, name) VALUES (7, 'Acme')")
        database.connection.commit()
        violations = database.connection.execute("PRAGMA foreign_key_check").fetchall()
        assert violations == []
        attempts = database.connection.execute(
            "SELECT id, draft_id, status FROM outreach_send_attempts"
        ).fetchall()
        assert [(int(a[0]), int(a[1]), str(a[2])) for a in attempts] == [(1, 1, "SENT")]
        # A new attempt still resolves the drafts foreign key.
        database.connection.execute(
            """
            INSERT INTO outreach_send_attempts (draft_id, campaign_id, status)
            VALUES (1, 5, 'FAILED')
            """
        )
        database.connection.commit()
    finally:
        database.close()

    _assert_current_drafts(path)


def test_fresh_concurrent_initialize_both_succeed(tmp_path: Path) -> None:
    """Concurrent initialization of an empty file is safe (no migration needed)."""
    path = tmp_path / "fresh.db"
    barrier = threading.Barrier(2)
    errors: list[BaseException] = []

    def worker() -> None:
        database = Database(path)
        try:
            barrier.wait(timeout=30)
            database.initialize()
        except BaseException as exc:  # noqa: BLE001 - recorded for the assertion
            errors.append(exc)
        finally:
            database.close()

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert not any(thread.is_alive() for thread in threads), "worker deadlocked"
    assert errors == []
    _assert_current_drafts(path)


def test_rebuild_keeps_autoincrement_above_copied_rows(tmp_path: Path) -> None:
    """A row inserted after the rebuild gets an id above every copied row.

    Guards the ``sqlite_sequence`` question: even if the rename under
    ``legacy_alter_table`` leaves a stale sequence entry, AUTOINCREMENT must not
    reuse an id that a copied row already holds.
    """
    path = tmp_path / "autoincrement.db"
    _seed_stale_database(path)  # one draft with id = 1

    database = Database(path)
    try:
        database.initialize()
        database.connection.execute(
            "INSERT INTO businesses (id, name) VALUES (7, 'Acme'), (8, 'Beta')"
        )
        database.connection.execute(
            "INSERT INTO outreach_campaigns (id, name, status) VALUES (5, 'c', 'ACTIVE')"
        )
        cursor = database.connection.execute(
            "INSERT INTO outreach_drafts "
            "(campaign_id, business_id, status, confidence) "
            "VALUES (5, 8, 'DRAFT', 'INFERRED')"
        )
        new_id = int(cursor.lastrowid or 0)
        database.connection.commit()
    finally:
        database.close()

    assert new_id == 2  # strictly above the copied id (1)


def test_reinitialize_is_idempotent_and_creates_no_scratch_table(tmp_path: Path) -> None:
    """A second initialize on a current database is a cheap no-op."""
    path = tmp_path / "idempotent.db"
    _seed_stale_database(path)

    database = Database(path)
    try:
        database.initialize()
        database.initialize()
    finally:
        database.close()

    _assert_current_drafts(path)
    assert _qualified_table_names(path) == {("outreach_drafts", "table")}


_CROSS_PROCESS_INIT = (
    "import sys\n"
    "from app.database.db import Database\n"
    "database = Database(sys.argv[1])\n"
    "database.initialize()\n"
    "database.close()\n"
)


def test_cross_process_initializers_are_serialized(tmp_path: Path) -> None:
    """Separate OS processes migrating the same file all succeed.

    ``BEGIN IMMEDIATE`` plus ``busy_timeout`` protects across processes, not just
    threads -- the in-process lock-only approach would not.
    """
    path = tmp_path / "cross_process.db"
    _seed_stale_database(path)

    processes = [
        subprocess.Popen(
            [sys.executable, "-c", _CROSS_PROCESS_INIT, str(path)],
            cwd=str(_REPO_ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(3)
    ]
    for process in processes:
        _, stderr = process.communicate(timeout=120)
        assert process.returncode == 0, stderr

    _assert_current_drafts(path)
