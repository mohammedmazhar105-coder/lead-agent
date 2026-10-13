from __future__ import annotations

import gc
import sqlite3

import pytest

from app.database.db import Database
from app.database.repository import Repository
from app.database.schema import SCHEMA_VERSION
from app.models import (
    Business,
    Classification,
    Confidence,
    LeadScore,
    Location,
    Opportunity,
    ResearchOutcome,
    ScoreContribution,
    Signal,
    SignalCategory,
    SourceRecord,
)
from tests.test_config import EXPECTED_TABLES


def test_initialize_creates_all_tables(db: Database) -> None:
    rows = db.connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    ).fetchall()
    names = {row["name"] for row in rows}
    assert EXPECTED_TABLES.issubset(names)


def test_initialize_is_idempotent(db: Database) -> None:
    db.initialize()
    db.initialize()
    assert EXPECTED_TABLES.issubset(_table_names(db))


def test_initialize_records_schema_version(db: Database) -> None:
    assert db.schema_version == SCHEMA_VERSION


def test_schema_version_is_stable_across_reinitialize(db: Database) -> None:
    db.initialize()
    db.initialize()
    assert db.schema_version == SCHEMA_VERSION


def test_newer_on_disk_schema_version_is_refused(db: Database) -> None:
    db.connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    db.connection.commit()
    with pytest.raises(RuntimeError):
        db.initialize()


def test_initialize_adds_research_outcomes_to_existing_db(db: Database) -> None:
    db.connection.execute("DROP TABLE research_outcomes")
    db.connection.commit()
    db.initialize()
    assert "research_outcomes" in _table_names(db)


def test_research_outcome_roundtrip(db: Database) -> None:
    repo = Repository(db)
    business, _ = repo.upsert_business(Business(name="Glow", city="Austin", country="US"))
    saved = repo.save_research_outcome(
        ResearchOutcome(
            business_id=business.id,
            source_url="https://glow.example/",
            outcome="no_extractable_text",
            pages_fetched=2,
            signals_added=0,
            reason="fetched 2 page(s) with no extractable text",
            created_at="2026-10-07T00:00:00+00:00",
        )
    )
    assert saved.id is not None
    outcomes = repo.research_outcomes_for(business.id)
    assert len(outcomes) == 1
    assert outcomes[0].outcome == "no_extractable_text"
    assert outcomes[0].pages_fetched == 2
    assert outcomes[0].reason == "fetched 2 page(s) with no extractable text"
    assert outcomes[0].created_at == "2026-10-07T00:00:00+00:00"


def test_business_create_read_update_delete(db: Database) -> None:
    repo = Repository(db)
    created, is_new = repo.upsert_business(
        Business(
            name="Glow Med Spa",
            website="https://glowmedspa.example",
            city="Austin",
            region="Texas",
            country="US",
            category="med spa",
            source="fixture",
            source_url="https://example.org/1",
        )
    )
    assert is_new is True
    assert created.id is not None

    fetched = repo.get_business(created.id)
    assert fetched is not None
    assert fetched.name == "Glow Med Spa"

    updated = repo.update_business(
        Business(
            id=created.id,
            name="Glow Med Spa",
            phone="+1 512 555 0100",
            city="Austin",
            region="Texas",
            country="US",
            category="med spa",
            source="fixture",
        )
    )
    assert updated.phone == "+1 512 555 0100"

    assert repo.delete_business(created.id) is True
    assert repo.get_business(created.id) is None
    assert repo.delete_business(created.id) is False


def test_list_businesses(db: Database) -> None:
    repo = Repository(db)
    for i in range(3):
        repo.upsert_business(Business(name=f"B{i}", city="X", country="US"))
    assert len(repo.list_businesses()) == 3
    assert len(repo.list_businesses(limit=2)) == 2


def test_locations_roundtrip(db: Database) -> None:
    repo = Repository(db)
    business, _ = repo.upsert_business(Business(name="Chain Spa", city="Dallas", country="US"))
    assert business.id is not None
    repo.add_locations(
        business.id,
        [
            Location(name="Branch A", city="Dallas", country="US", latitude=32.7, longitude=-96.8),
            Location(name="Branch B", city="Austin", country="US"),
        ],
    )
    locations = repo.locations_for(business.id)
    assert len(locations) == 2
    assert locations[0].latitude == 32.7


def test_sources_and_signals_roundtrip(db: Database) -> None:
    repo = Repository(db)
    business, _ = repo.upsert_business(Business(name="Salon", city="Leeds", country="UK"))
    assert business.id is not None
    source = repo.add_source(
        SourceRecord(
            business_id=business.id,
            source_type="website",
            source_url="https://salon.example/",
            provider="website_fetcher",
            summary="fetched homepage",
            retrieved_at="2026-10-07T00:00:00+00:00",
        )
    )
    assert source.id is not None
    signal = repo.add_signal(
        Signal(
            business_id=business.id,
            source_id=source.id,
            category=SignalCategory.OPERATIONAL,
            key="online_booking",
            value="present",
            evidence="Book online via our scheduling page",
            confidence=Confidence.VERIFIED,
            source_url="https://salon.example/book",
            source_type="website",
            observed_at="2026-10-07T00:00:00+00:00",
        )
    )
    assert signal.id is not None
    stored = repo.signals_for(business.id)
    assert len(stored) == 1
    assert stored[0].confidence == Confidence.VERIFIED
    assert stored[0].source_url == "https://salon.example/book"


def test_add_metadata_signal_dedupes_key_within_business(db: Database) -> None:
    repo = Repository(db)
    business, _ = repo.upsert_business(Business(name="Chain Spa", city="Dallas", country="US"))
    assert business.id is not None

    stored, inserted = repo.add_metadata_signal_ex(
        Signal(
            business_id=business.id,
            category=SignalCategory.SCALE,
            key="multiple_locations",
            value="2",
            evidence="2 locations recorded from fixtures",
            confidence=Confidence.VERIFIED,
            source_url="",
            source_type="discovery",
        )
    )
    assert inserted is True
    assert stored.id is not None

    again, reinserted = repo.add_metadata_signal_ex(
        Signal(
            business_id=business.id,
            category=SignalCategory.SCALE,
            key="multiple_locations",
            value="2",
            evidence="2 locations recorded from a second source",
            confidence=Confidence.VERIFIED,
            source_url="https://new.example/url",
            source_type="discovery",
        )
    )
    assert reinserted is False
    assert again.id == stored.id
    assert again.source_url == ""
    assert again.evidence == "2 locations recorded from fixtures"
    assert len(repo.signals_for(business.id)) == 1


def test_website_signals_from_distinct_source_urls_are_kept(db: Database) -> None:
    repo = Repository(db)
    business, _ = repo.upsert_business(Business(name="Site Spa", city="Austin", country="US"))
    assert business.id is not None

    def add(url: str) -> tuple[Signal, bool]:
        return repo.add_signal_ex(
            Signal(
                business_id=business.id,
                category=SignalCategory.SCALE,
                key="multiple_locations",
                value="present",
                evidence="Our locations page",
                confidence=Confidence.VERIFIED,
                source_url=url,
                source_type="website",
            )
        )

    _, first = add("https://a.example/")
    _, second = add("https://b.example/")
    _, duplicate = add("https://a.example/")

    assert first is True
    assert second is True
    assert duplicate is False
    row_sources = {s.source_url for s in repo.signals_for(business.id)}
    assert row_sources == {"https://a.example/", "https://b.example/"}


def test_lead_score_roundtrip(db: Database) -> None:
    repo = Repository(db)
    business, _ = repo.upsert_business(Business(name="Spa Co", city="Austin", country="US"))
    assert business.id is not None
    score = repo.save_score(
        LeadScore(
            business_id=business.id,
            total=80,
            classification=Classification.HOT,
            fit=20,
            complexity=20,
            automation=20,
            buying=20,
            contributions=(
                ScoreContribution(
                    component="fit",
                    key="target_category_exact",
                    label="Target category match",
                    points=15,
                    confidence=Confidence.VERIFIED,
                    evidence="med spa",
                ),
            ),
            scored_at="2026-10-07T00:00:00+00:00",
        )
    )
    assert score.id is not None
    latest = repo.latest_score(business.id)
    assert latest is not None
    assert latest.total == 80
    assert latest.classification == Classification.HOT
    assert latest.contributions[0].key == "target_category_exact"


def test_latest_observed_at_and_score_staleness(db: Database) -> None:
    repo = Repository(db)
    business, _ = repo.upsert_business(Business(name="Spa Co", city="Austin", country="US"))
    assert business.id is not None

    # No evidence and no score yet.
    assert repo.latest_observed_at(business.id) == ""
    assert repo.is_score_stale(business.id) is False

    repo.add_signal(
        Signal(
            business_id=business.id,
            category=SignalCategory.SCALE,
            key="online_booking",
            value="present",
            evidence="Book online",
            confidence=Confidence.VERIFIED,
            source_url="https://spa.example/",
            observed_at="2026-10-01T00:00:00+00:00",
        )
    )
    assert repo.latest_observed_at(business.id) == "2026-10-01T00:00:00+00:00"
    # Evidence without a score is unscored, not stale.
    assert repo.is_score_stale(business.id) is False

    repo.save_score(
        LeadScore(
            business_id=business.id,
            total=50,
            classification=Classification.POSSIBLE,
            fit=15,
            complexity=10,
            automation=15,
            buying=10,
            scored_at="2026-10-02T00:00:00+00:00",
        )
    )
    assert repo.is_score_stale(business.id) is False

    # A newer source makes the stored score stale.
    repo.add_source(
        SourceRecord(
            business_id=business.id,
            source_type="website",
            source_url="https://spa.example/",
            provider="website_fetcher",
            summary="refetched",
            retrieved_at="2026-10-03T00:00:00+00:00",
        )
    )
    assert repo.latest_observed_at(business.id) == "2026-10-03T00:00:00+00:00"
    assert repo.is_score_stale(business.id) is True


def test_opportunity_roundtrip(db: Database) -> None:
    repo = Repository(db)
    business, _ = repo.upsert_business(
        Business(name="Wellness Hub", city="UK-London", country="UK")
    )
    assert business.id is not None
    repo.save_opportunity(
        Opportunity(
            business_id=business.id,
            pain_points=("Phone-only booking",),
            opportunities=("Online booking flow",),
            recommended_solution="Automated booking + reminders",
            recommended_package="Basic Business Automation",
            package_price_usd=500,
            estimated_monthly_value_usd=300,
            confidence=Confidence.INFERRED,
            reasoning="Based on booking friction signals",
            created_at="2026-10-07T00:00:00+00:00",
        )
    )
    opportunity = repo.opportunity_for(business.id)
    assert opportunity is not None
    assert opportunity.package_price_usd == 500
    assert opportunity.confidence == Confidence.INFERRED


def test_foreign_key_constraints_enforced(db: Database) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        with db.connection:
            db.connection.execute(
                "INSERT INTO signals (business_id, source_id, category, key, value,"
                " evidence, confidence, source_url, source_type, observed_at)"
                " VALUES (9999, NULL, 'scale', 'k', 'v', 'e', 'VERIFIED', '', '', '')"
            )


def test_database_releases_connection_when_garbage_collected() -> None:
    # Regression: a Database dropped without close() must release its SQLite
    # handle on collection, otherwise Python 3.14's sqlite3 emits a
    # ResourceWarning ("unclosed database") during the test run.
    database = Database(":memory:")
    database.initialize()
    connection = database.connection

    del database
    gc.collect()

    with pytest.raises(sqlite3.ProgrammingError):
        connection.execute("SELECT 1")


def _table_names(db: Database) -> set[str]:
    rows = db.connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    ).fetchall()
    return {row["name"] for row in rows}


def test_repository_rejects_duplicate_domains(db: Database) -> None:
    repo = Repository(db)
    repo.upsert_business(Business(name="A Spa", domain="spa.example", city="Austin", country="US"))
    _, created = repo.upsert_business(
        Business(name="A Spa LLC", domain="www.spa.example/", city="Houston", country="US")
    )
    assert created is False
    assert len(repo.list_businesses()) == 1


def test_schema_uses_parameterized_design(db: Database) -> None:
    # Schema must not depend on string-concatenated values; verify column types
    # exist and that a value with quotes is stored verbatim.
    repo = Repository(db)
    weird = "O'Hara's \"Best\" Spa"
    business, _ = repo.upsert_business(Business(name=weird, city="Austin", country="US"))
    assert business.id is not None
    assert repo.get_business(business.id).name == weird


def test_transaction_rollback_on_error(db: Database) -> None:
    repo = Repository(db)
    business, _ = repo.upsert_business(Business(name="Rollback Co", city="Austin", country="US"))
    assert business.id is not None
    try:
        with db.connection:
            db.connection.execute(
                "INSERT INTO signals (business_id, source_id, category, key, value,"
                " evidence, confidence, source_url, source_type, observed_at)"
                " VALUES (?, NULL, 'scale', 'k', 'v', 'e', 'NOT_A_CONFIDENCE', '', '', '')",
                (business.id,),
            )
    except sqlite3.IntegrityError:
        pass
    # Bad enum value must not persist.
    assert repo.signals_for(business.id) == []
