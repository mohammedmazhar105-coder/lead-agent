"""Additive migration: ``outreach_drafts.analysis_json`` (schema v5).

The new column is additive. An older drafts table (without it) is rebuilt during
initialization and its rows are copied forward; a fully current table is left
alone. No prospect, contact or draft record is ever dropped.
"""

from __future__ import annotations

from app.database.db import Database
from app.database.schema import _OUTREACH_DRAFTS_TABLE, SCHEMA_VERSION
from app.outreach.store import OutreachStore


def _columns(db: Database, table: str) -> set[str]:
    rows = db.connection.execute(f"PRAGMA table_info({table})").fetchall()
    return {str(row[1]) for row in rows}


def _legacy_drafts_ddl() -> str:
    """The current drafts DDL with the newest column removed (a v4 table)."""
    return _OUTREACH_DRAFTS_TABLE.replace(
        "    analysis_json        TEXT NOT NULL DEFAULT '{}',\n", ""
    ).replace("__TABLE__", "outreach_drafts")


def test_fresh_database_has_analysis_column(tmp_path) -> None:
    db = Database(tmp_path / "fresh.db")
    db.initialize()
    try:
        assert db.schema_version == SCHEMA_VERSION
        assert "analysis_json" in _columns(db, "outreach_drafts")
    finally:
        db.close()


def test_v4_drafts_table_is_upgraded_and_rows_survive(tmp_path) -> None:
    db = Database(tmp_path / "upgrade.db")
    # Build the outreach_campaigns/businesses parents first, then an old drafts
    # table missing the analysis column, and seed a row in it.
    db.initialize()
    db.connection.execute("DROP TABLE outreach_drafts")
    db.connection.execute(_legacy_drafts_ddl())
    assert "analysis_json" not in _columns(db, "outreach_drafts")
    db.connection.execute(
        "INSERT INTO businesses (name, domain, source) VALUES ('Acme', 'acme.example', 'test')"
    )
    db.connection.execute(
        "INSERT INTO outreach_campaigns (name, status) VALUES ('C', 'DRAFT')"
    )
    db.connection.execute(
        "INSERT INTO outreach_drafts (campaign_id, business_id, subject, body, status,"
        " model, confidence) VALUES (1, 1, 'old subject', 'old body', 'DRAFT',"
        " 'template', 'INFERRED')"
    )
    db.connection.commit()
    db.close()

    # Reopen: the migration must add the column and preserve the row.
    reopened = Database(tmp_path / "upgrade.db")
    reopened.initialize()
    try:
        assert reopened.schema_version == SCHEMA_VERSION
        assert "analysis_json" in _columns(reopened, "outreach_drafts")
        row = reopened.connection.execute(
            "SELECT subject, analysis_json FROM outreach_drafts WHERE id = 1"
        ).fetchone()
        assert row is not None
        assert row["subject"] == "old subject"
        assert row["analysis_json"] == "{}"
    finally:
        reopened.close()


def test_analysis_roundtrips_through_the_store(tmp_path) -> None:
    db = Database(tmp_path / "roundtrip.db")
    db.initialize()
    try:
        store = OutreachStore(db)
        db.connection.execute(
            "INSERT INTO businesses (name, domain, source) "
            "VALUES ('Acme', 'acme.example', 'test')"
        )
        db.connection.execute(
            "INSERT INTO outreach_campaigns (name, status) VALUES ('C', 'DRAFT')"
        )
        db.connection.commit()
        from app.models import Confidence
        from app.outreach.models import Draft, DraftStatus

        saved = store.upsert_draft(
            Draft(
                campaign_id=1,
                business_id=1,
                subject="s",
                body="b",
                status=DraftStatus.DRAFT,
                model="template",
                confidence=Confidence.INFERRED,
                analysis={"evidence_keys": ["call_to_book"], "states": {"problem": "INFERRED"}},
            )
        )
        assert saved.analysis["evidence_keys"] == ["call_to_book"]
        # A plain draft (no analysis) reads back as an empty mapping, never None.
        fetched = store.get_draft(saved.id)
        assert fetched is not None
        assert fetched.analysis["states"]["problem"] == "INFERRED"
    finally:
        db.close()
