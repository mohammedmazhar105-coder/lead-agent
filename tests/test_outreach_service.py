"""Integration tests for the outreach store and service (fake provider only)."""

from __future__ import annotations

from app.config.settings import Settings
from app.database.db import Database
from app.database.repository import Repository
from app.models import Business, Confidence, Signal, SignalCategory
from app.outreach import service
from app.outreach.models import (
    CampaignStatus,
    DraftStatus,
    SendStatus,
)
from app.outreach.providers import FakeEmailProvider
from app.outreach.store import OutreachStore


def _seed(
    repository: Repository, *, key: str = "call_to_book", slug: str = "acme"
) -> int:
    business, _ = repository.upsert_business(
        Business(
            name=f"{slug.title()} Spa",
            website=f"https://{slug}.example",
            domain=f"{slug}.example",
            city="Austin",
            country="US",
            category="med spa",
            source="test",
        )
    )
    assert business.id is not None
    repository.add_signal(
        Signal(
            business_id=business.id,
            category=SignalCategory.OPERATIONAL,
            key=key,
            value="yes",
            evidence=f"{key} observed on the website",
            confidence=Confidence.VERIFIED,
            source_url=f"https://{slug}.example",
            source_type="website",
        )
    )
    return business.id


def _store() -> tuple[OutreachStore, Repository]:
    database = Database(":memory:")
    database.initialize()
    return OutreachStore(database), Repository(database)


def _settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "outreach_sending_enabled": True,
        "outreach_provider": "fake",
        "outreach_sender_name": "Alex",
        "outreach_sender_email": "founder@oppleai.com",
        "outreach_physical_address": "1 Test St, Austin, TX",
        "outreach_unsubscribe_base_url": "https://oppleai.com/u",
        "outreach_unsubscribe_secret": "test-unsubscribe-secret",
        "outreach_daily_limit": 50,
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def test_schema_creates_outreach_tables():
    store, _ = _store()
    names = {
        row[0]
        for row in store.connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    assert {
        "outreach_campaigns",
        "outreach_drafts",
        "outreach_suppression",
        "outreach_send_attempts",
        "outreach_audit",
    } <= names


def test_create_and_generate_drafts():
    store, repository = _store()
    business_id = _seed(repository)
    settings = _settings()
    campaign = service.create_campaign(
        store, name="Spring", goal="book more", offer="booking automation"
    )
    assert campaign.status is CampaignStatus.DRAFT

    drafts = service.generate_drafts(
        store, repository, settings, campaign.id, [business_id]
    )
    assert len(drafts) == 1
    draft = drafts[0]
    assert draft.status is DraftStatus.DRAFT
    assert draft.model == "template"
    assert "Acme Spa" in draft.subject
    assert draft.validation == ()

    # Regenerating keeps the same row id (idempotent upsert).
    again = service.generate_drafts(
        store, repository, settings, campaign.id, [business_id]
    )
    assert again[0].id == draft.id


def test_generate_skips_ineligible_business():
    store, repository = _store()
    business, _ = repository.upsert_business(
        Business(name="No Signals", website="https://x.example", source="test")
    )
    assert business.id is not None
    repository.add_signal(
        Signal(
            business_id=business.id,
            category=SignalCategory.SCALE,
            key="online_booking",
            value="yes",
            evidence="online booking is available on the site",
            confidence=Confidence.VERIFIED,
            source_url="https://x.example",
            source_type="website",
        )
    )
    campaign = service.create_campaign(store, name="C")
    drafts = service.generate_drafts(store, repository, _settings(), campaign.id, [business.id])
    assert drafts == []


def test_approve_requires_recipient_and_clean_validation():
    store, repository = _store()
    business_id = _seed(repository)
    campaign = service.create_campaign(store, name="C")
    draft = service.generate_drafts(
        store, repository, _settings(), campaign.id, [business_id]
    )[0]
    assert draft.id is not None

    try:
        service.approve_draft(store, _settings(), draft.id)
    except ValueError as exc:
        assert "recipient" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected ValueError for missing recipient")

    updated = service.import_recipient(store, draft.id, "owner@acme.example")
    assert updated.recipient_email == "owner@acme.example"
    approved = service.approve_draft(store, _settings(), draft.id)
    assert approved.status is DraftStatus.APPROVED


def test_approve_blocks_suppressed_recipient():
    store, repository = _store()
    business_id = _seed(repository)
    campaign = service.create_campaign(store, name="C")
    draft = service.generate_drafts(
        store, repository, _settings(), campaign.id, [business_id]
    )[0]
    assert draft.id is not None
    service.import_recipient(store, draft.id, "owner@acme.example")
    store.add_suppression("owner@acme.example", reason="opt_out")
    try:
        service.approve_draft(store, _settings(), draft.id)
    except ValueError as exc:
        assert "suppressed" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected ValueError for suppressed recipient")


def test_send_blocked_when_disabled():
    store, repository = _store()
    business_id = _seed(repository)
    campaign = service.create_campaign(store, name="C")
    draft = service.generate_drafts(
        store, repository, _settings(), campaign.id, [business_id]
    )[0]
    assert draft.id is not None
    service.import_recipient(store, draft.id, "owner@acme.example")
    service.approve_draft(store, _settings(), draft.id)
    service.approve_campaign(store, campaign.id)

    attempts = service.send_campaign(
        store, _settings(outreach_sending_enabled=False), campaign.id
    )
    assert attempts[0].status is SendStatus.BLOCKED
    assert "disabled" in attempts[0].error


def test_send_blocked_without_compliance_configuration():
    store, repository = _store()
    business_id = _seed(repository)
    campaign = service.create_campaign(store, name="C")
    draft = service.generate_drafts(
        store, repository, _settings(), campaign.id, [business_id]
    )[0]
    assert draft.id is not None
    service.import_recipient(store, draft.id, "owner@acme.example")
    service.approve_draft(store, _settings(), draft.id)
    service.approve_campaign(store, campaign.id)
    service.record_permission(
        store,
        email="owner@acme.example",
        basis="CONSENT",
        evidence="Signed marketing consent form dated 2026-05-01",
        evidence_source="consent_form",
        recorded_by="operator:alex",
    )

    attempts = service.send_campaign(
        store,
        _settings(outreach_physical_address="", outreach_sender_email=""),
        campaign.id,
        provider=FakeEmailProvider(),
    )
    assert attempts[0].status is SendStatus.BLOCKED
    assert "compliance" in attempts[0].error


def test_send_success_and_idempotency():
    store, repository = _store()
    business_id = _seed(repository)
    campaign = service.create_campaign(store, name="C")
    draft = service.generate_drafts(
        store, repository, _settings(), campaign.id, [business_id]
    )[0]
    assert draft.id is not None
    service.import_recipient(store, draft.id, "owner@acme.example")
    service.approve_draft(store, _settings(), draft.id)
    service.approve_campaign(store, campaign.id)

    provider = FakeEmailProvider()
    service.record_permission(
        store,
        email="owner@acme.example",
        basis="CONSENT",
        evidence="Signed marketing consent form dated 2026-05-01",
        evidence_source="consent_form",
        recorded_by="operator:alex",
    )
    attempts = service.send_campaign(store, _settings(), campaign.id, provider=provider)
    assert len(attempts) == 1
    assert attempts[0].status is SendStatus.SENT
    assert len(provider.sent) == 1
    # The final body carries the unsubscribe link and postal address.
    assert "unsubscribe" in provider.sent[0].body.lower()
    assert "1 Test St" in provider.sent[0].body

    sent = store.get_draft(draft.id)
    assert sent is not None and sent.status is DraftStatus.SENT

    # A second send finds no APPROVED drafts and sends nothing more.
    again = service.send_campaign(store, _settings(), campaign.id, provider=provider)
    assert again == []
    assert len(provider.sent) == 1


def test_send_respects_daily_limit():
    store, repository = _store()
    first = _seed(repository)
    second = _seed(repository, key="manual_booking_language", slug="bloom")
    campaign = service.create_campaign(store, name="C", daily_limit=1)
    drafts = service.generate_drafts(
        store, repository, _settings(), campaign.id, [first, second]
    )
    for draft in drafts:
        assert draft.id is not None
        service.import_recipient(store, draft.id, f"owner{draft.id}@acme.example")
        service.approve_draft(store, _settings(), draft.id)
        service.record_permission(
            store,
            email=f"owner{draft.id}@acme.example",
            basis="CONSENT",
            evidence="Signed marketing consent form dated 2026-05-01",
            evidence_source="consent_form",
            recorded_by="operator:alex",
        )
    service.approve_campaign(store, campaign.id)

    attempts = service.send_campaign(store, _settings(), campaign.id, provider=FakeEmailProvider())
    statuses = sorted(attempt.status for attempt in attempts)
    assert statuses == [SendStatus.BLOCKED, SendStatus.SENT]
    assert any("daily limit" in a.error for a in attempts)


def test_suppression_blocks_send_and_marks_draft():
    store, repository = _store()
    business_id = _seed(repository)
    campaign = service.create_campaign(store, name="C")
    draft = service.generate_drafts(
        store, repository, _settings(), campaign.id, [business_id]
    )[0]
    assert draft.id is not None
    service.import_recipient(store, draft.id, "owner@acme.example")
    service.approve_draft(store, _settings(), draft.id)
    service.approve_campaign(store, campaign.id)
    store.add_suppression("owner@acme.example", reason="opt_out")

    attempts = service.send_campaign(store, _settings(), campaign.id, provider=FakeEmailProvider())
    assert attempts[0].status is SendStatus.BLOCKED
    updated = store.get_draft(draft.id)
    assert updated is not None and updated.status is DraftStatus.SUPPRESSED


def test_audit_trail_records_lifecycle():
    store, repository = _store()
    business_id = _seed(repository)
    campaign = service.create_campaign(store, name="C")
    draft = service.generate_drafts(
        store, repository, _settings(), campaign.id, [business_id]
    )[0]
    assert draft.id is not None
    service.import_recipient(store, draft.id, "owner@acme.example")
    service.approve_draft(store, _settings(), draft.id)
    service.approve_campaign(store, campaign.id)
    service.send_campaign(store, _settings(), campaign.id, provider=FakeEmailProvider())

    events = {event.event_type for event in store.list_audit()}
    assert {
        "campaign_created",
        "campaign_approved",
        "draft_generated",
        "recipient_imported",
        "draft_approved",
        "send_attempt",
    } <= events
