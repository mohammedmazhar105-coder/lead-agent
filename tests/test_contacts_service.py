"""Contact discovery service: persistence, freshness, failure isolation.

Uses real repositories against temporary databases and injected fake
providers, so no test performs network I/O.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest

from app.config.settings import Settings
from app.contacts.base import ContactDiscoveryResult
from app.contacts.service import (
    STATUS_FOUND,
    STATUS_INFERRED,
    STATUS_NEEDS_REVIEW,
    STATUS_NOT_FOUND,
    STATUS_PENDING,
    discover_contacts,
    summarize_contacts,
)
from app.database.repository import Repository
from app.models import (
    Business,
    Confidence,
    Contact,
    ContactDiscoveryRun,
    EmailStatus,
)


@dataclass
class FakeProvider:
    """Provider stub returning fixed contacts (or a failure)."""

    name: str = "website"
    contacts: tuple[Contact, ...] = ()
    pages_fetched: int = 1
    reason: str = "ok"
    detail: str = ""
    notes: tuple[str, ...] = ()
    raises: Exception | None = None
    rejected: int = 0
    rejected_by_reason: dict[str, int] = field(default_factory=dict)

    def discover(self, business, *, force=False):  # noqa: ANN001, ARG002
        if self.raises is not None:
            raise self.raises
        return ContactDiscoveryResult(
            provider=self.name,
            contacts=self.contacts,
            pages_fetched=self.pages_fetched,
            reason=self.reason,
            detail=self.detail,
            notes=self.notes,
            rejected=self.rejected,
            rejected_by_reason=self.rejected_by_reason,
        )


def _settings(**overrides) -> Settings:
    base = {"db_path": ":memory:", "contacts_freshness_seconds": 604800}
    base.update(overrides)
    return Settings(**base)


def _contact(**overrides) -> Contact:
    base = {
        "business_id": 0,
        "full_name": "Jane Roe",
        "title": "Owner",
        "role_tier": 1,
        "email": "jane.roe@avaspa.com",
        "email_status": EmailStatus.VERIFIED,
        "confidence": Confidence.VERIFIED,
        "provider": "website",
        "source_url": "https://avaspa.com/team",
        "evidence": "Jane Roe, Owner",
    }
    base.update(overrides)
    return Contact(**base)


def _seed_business(database, **overrides) -> Business:  # noqa: ANN001
    repository = Repository(database)
    base = {
        "name": "Ava Spa & Nails",
        "website": "https://avaspa.com",
        "domain": "avaspa.com",
        "country": "US",
    }
    base.update(overrides)
    business, _created = repository.upsert_business(Business(**base))
    assert business.id is not None
    return business


@pytest.fixture
def database(tmp_path):
    from app.database.db import Database

    db = Database(str(tmp_path / "contacts.db"))
    db.initialize()
    yield db
    db.close()


@pytest.fixture
def repository(database):
    return Repository(database)


# --- persistence and dedup ------------------------------------------------


def test_upsert_contact_is_idempotent_and_updates_in_place(repository) -> None:
    business = _seed_business(repository.db)
    first, created = repository.upsert_contact(
        _contact(business_id=business.id, checked_at="2026-01-01T00:00:00+00:00")
    )
    assert created is True
    again, created_again = repository.upsert_contact(
        _contact(business_id=business.id, checked_at="2026-02-01T00:00:00+00:00")
    )
    assert created_again is False
    assert again.id == first.id
    assert len(repository.contacts_for(business.id)) == 1
    # A re-run records that we checked again.
    assert again.checked_at == "2026-02-01T00:00:00+00:00"


def test_named_person_without_address_inherits_it_later(repository) -> None:
    business = _seed_business(repository.db)
    repository.upsert_contact(
        _contact(
            business_id=business.id,
            email="",
            email_status=EmailStatus.UNKNOWN,
            confidence=Confidence.VERIFIED,
        )
    )
    updated, created = repository.upsert_contact(_contact(business_id=business.id))
    assert created is False
    rows = repository.contacts_for(business.id)
    assert len(rows) == 1
    assert rows[0].email == "jane.roe@avaspa.com"
    assert rows[0].email_status is EmailStatus.VERIFIED


def test_generic_row_cannot_erase_a_named_person(repository) -> None:
    business = _seed_business(repository.db)
    repository.upsert_contact(_contact(business_id=business.id))
    # Same mailbox reported later with no name: the person must survive.
    repository.upsert_contact(
        _contact(
            business_id=business.id,
            full_name="",
            title="General business contact",
            role_tier=6,
        )
    )
    rows = repository.contacts_for(business.id)
    assert len(rows) == 1
    assert rows[0].full_name == "Jane Roe"
    assert rows[0].title == "Owner"


def test_weaker_observation_never_downgrades_verified_evidence(repository) -> None:
    business = _seed_business(repository.db)
    repository.upsert_contact(
        _contact(business_id=business.id, evidence="published on contact page")
    )
    repository.upsert_contact(
        _contact(
            business_id=business.id,
            email_status=EmailStatus.INFERRED,
            confidence=Confidence.INFERRED,
            evidence="provider guess",
        )
    )
    rows = repository.contacts_for(business.id)
    assert rows[0].email_status is EmailStatus.VERIFIED
    assert rows[0].evidence == "published on contact page"


def test_authoritative_invalid_overrides_a_verified_observation(repository) -> None:
    business = _seed_business(repository.db)
    repository.upsert_contact(_contact(business_id=business.id))
    repository.upsert_contact(
        _contact(
            business_id=business.id,
            email_status=EmailStatus.INVALID,
            confidence=Confidence.VERIFIED,
            evidence="provider reports the mailbox is disabled",
        )
    )
    rows = repository.contacts_for(business.id)
    assert rows[0].email_status is EmailStatus.INVALID


def test_duplicate_across_pages_merges_by_normalized_email(repository) -> None:
    business = _seed_business(repository.db)
    repository.upsert_contact(
        _contact(business_id=business.id, email="Jane.Roe@AvaSpa.com")
    )
    repository.upsert_contact(
        _contact(business_id=business.id, email="jane.roe@avaspa.com")
    )
    assert len(repository.contacts_for(business.id)) == 1


# --- discovery flow -------------------------------------------------------


def test_discovery_persists_provider_contacts_and_records_a_run(
    repository,
) -> None:
    business = _seed_business(repository.db)
    provider = FakeProvider(contacts=(_contact(),))
    outcome = discover_contacts(
        repository, business.id, _settings(), providers=[provider]
    )
    assert outcome.reason == "ok"
    assert outcome.contacts_stored == 1
    assert outcome.emails_found == 1
    assert outcome.summary is not None
    assert outcome.summary.status == STATUS_FOUND
    run = repository.latest_contact_run(business.id)
    assert run is not None
    assert run.provider == "website"
    assert run.reason == "ok"


def test_rejected_addresses_are_aggregated_without_being_stored(repository) -> None:
    business = _seed_business(repository.db, city="Austin")
    provider = FakeProvider(
        contacts=(),
        rejected=3,
        rejected_by_reason={
            "insufficient_attribution": 2,
            "invalid_or_placeholder": 1,
        },
    )
    outcome = discover_contacts(
        repository, business.id, _settings(), providers=[provider]
    )
    assert outcome.rejected == 3
    assert outcome.rejected_by_reason == {
        "insufficient_attribution": 2,
        "invalid_or_placeholder": 1,
    }
    assert any("rejected" in note for note in outcome.notes)
    assert repository.contacts_for(business.id) == []


def test_no_website_provider_result_is_not_a_failure(repository) -> None:
    business = _seed_business(repository.db, website="", domain="")
    provider = FakeProvider(
        contacts=(), pages_fetched=0, reason="no_website", detail="no website"
    )
    outcome = discover_contacts(
        repository, business.id, _settings(), providers=[provider]
    )
    assert outcome.reason == "no_website"
    assert outcome.summary is not None
    assert outcome.summary.status == STATUS_NOT_FOUND


def test_recent_successful_run_is_reused_unless_forced(repository) -> None:
    business = _seed_business(repository.db)
    discover_contacts(
        repository, business.id, _settings(), providers=[FakeProvider(contacts=(_contact(),))]
    )
    skipped = discover_contacts(
        repository, business.id, _settings(), providers=[FakeProvider(contacts=())]
    )
    assert skipped.skipped is True
    assert skipped.reason == "fresh"
    # The stored contact survives the skip.
    assert len(repository.contacts_for(business.id)) == 1

    forced = discover_contacts(
        repository,
        business.id,
        _settings(),
        force=True,
        providers=[FakeProvider(contacts=(_contact(),))],
    )
    assert forced.skipped is False
    assert forced.reason == "ok"


def test_failed_run_does_not_block_the_next_attempt(repository) -> None:
    business = _seed_business(repository.db)
    failed = discover_contacts(
        repository,
        business.id,
        _settings(),
        providers=[FakeProvider(contacts=(), pages_fetched=0, reason="failure", detail="boom")],
    )
    assert failed.reason == "failure"
    # A later successful run is not suppressed by the failed attempt.
    retry = discover_contacts(
        repository, business.id, _settings(), providers=[FakeProvider(contacts=(_contact(),))]
    )
    assert retry.skipped is False
    assert retry.contacts_stored == 1


def test_provider_failure_keeps_existing_contacts(repository) -> None:
    business = _seed_business(repository.db)
    discover_contacts(
        repository, business.id, _settings(), providers=[FakeProvider(contacts=(_contact(),))]
    )
    # force=True so the freshness window cannot mask the failing provider.
    outcome = discover_contacts(
        repository,
        business.id,
        _settings(),
        force=True,
        providers=[FakeProvider(raises=RuntimeError("provider exploded"))],
    )
    assert outcome.reason == "failure"
    rows = repository.contacts_for(business.id)
    assert len(rows) == 1
    assert rows[0].email == "jane.roe@avaspa.com"


def test_unexpected_exception_is_isolated_and_reported(repository) -> None:
    business = _seed_business(repository.db)
    outcome = discover_contacts(
        repository,
        business.id,
        _settings(),
        providers=[FakeProvider(raises=ValueError("bad target"))],
    )
    assert outcome.reason == "failure"
    assert any("bad target" in note for note in outcome.notes)


def test_empty_result_is_recorded_as_not_found_with_a_timestamp(repository) -> None:
    business = _seed_business(repository.db)
    outcome = discover_contacts(
        repository, business.id, _settings(), providers=[FakeProvider(contacts=())]
    )
    assert outcome.contacts_stored == 0
    run = repository.latest_contact_run(business.id)
    assert run is not None
    assert run.checked_at
    assert outcome.summary is not None
    assert outcome.summary.status == STATUS_NOT_FOUND


def test_coverage_note_reports_missing_external_provider(repository) -> None:
    business = _seed_business(repository.db)
    outcome = discover_contacts(
        repository, business.id, _settings(), providers=[FakeProvider(contacts=())]
    )
    assert any("external email-discovery provider" in note for note in outcome.notes)


def test_no_coverage_note_when_an_address_was_found(repository) -> None:
    business = _seed_business(repository.db)
    outcome = discover_contacts(
        repository, business.id, _settings(), providers=[FakeProvider(contacts=(_contact(),))]
    )
    assert not any("external email-discovery provider" in n for n in outcome.notes)


def test_unknown_business_raises_lookup_error(repository) -> None:
    with pytest.raises(LookupError):
        discover_contacts(repository, 4242, _settings(), providers=[FakeProvider()])


def test_contact_discovery_does_not_touch_scores(repository) -> None:
    business = _seed_business(repository.db)
    before = repository.latest_score(business.id)
    discover_contacts(
        repository, business.id, _settings(), providers=[FakeProvider(contacts=(_contact(),))]
    )
    after = repository.latest_score(business.id)
    assert before is None and after is None


# --- summary / status -----------------------------------------------------


def _run(checked_at: str, reason: str = "ok") -> ContactDiscoveryRun:
    return ContactDiscoveryRun(
        business_id=1, provider="website", reason=reason, checked_at=checked_at
    )


def test_summary_statuses() -> None:
    now = datetime(2026, 3, 1, tzinfo=UTC)
    fresh = (now - timedelta(days=1)).isoformat(timespec="seconds")
    old = (now - timedelta(days=30)).isoformat(timespec="seconds")
    settings = _settings()

    assert (
        summarize_contacts([], None, freshness_seconds=604800, now=now).status
        == STATUS_PENDING
    )
    assert (
        summarize_contacts([], _run(fresh), freshness_seconds=604800, now=now).status
        == STATUS_NOT_FOUND
    )
    verified = summarize_contacts(
        [_contact()], _run(fresh), freshness_seconds=604800, now=now
    )
    assert verified.status == STATUS_FOUND
    assert verified.verified == 1
    assert verified.stale is False

    inferred = summarize_contacts(
        [_contact(email_status=EmailStatus.INFERRED, confidence=Confidence.INFERRED)],
        _run(fresh),
        freshness_seconds=604800,
        now=now,
    )
    assert inferred.status == STATUS_INFERRED
    assert inferred.inferred == 1

    no_email = summarize_contacts(
        [_contact(email="", email_status=EmailStatus.UNKNOWN)],
        _run(fresh),
        freshness_seconds=604800,
        now=now,
    )
    assert no_email.status == STATUS_NEEDS_REVIEW

    invalid = summarize_contacts(
        [_contact(email_status=EmailStatus.INVALID)], _run(fresh), freshness_seconds=604800, now=now
    )
    assert invalid.status == STATUS_NEEDS_REVIEW

    stale = summarize_contacts(
        [_contact()], _run(old), freshness_seconds=604800, now=now
    )
    assert stale.stale is True
    assert stale.status == STATUS_FOUND
    assert settings.contacts_freshness_seconds == 604800
