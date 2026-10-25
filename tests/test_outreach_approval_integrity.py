"""Approval-to-send integrity: approval binds the exact version that is sent.

Approval records a fingerprint of the recipient, subject and body. Any later
edit, regeneration or recipient change clears it, and sending refuses a draft
whose stored fingerprint is missing or no longer matches the current content.
Everything runs against the offline fake provider; nothing is sent.
"""

from __future__ import annotations

from app.config.settings import Settings
from app.database.db import Database
from app.database.repository import Repository, utc_now
from app.models import Business, Confidence, Signal, SignalCategory
from app.outreach import service
from app.outreach.integrity import draft_content_fingerprint
from app.outreach.models import DraftStatus, MessagePurpose, SendStatus
from app.outreach.providers import FakeEmailProvider
from app.outreach.store import OutreachStore

# --- fixtures ----------------------------------------------------------


def _seed(repository: Repository, *, slug: str = "acme") -> int:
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
            key="call_to_book",
            value="yes",
            evidence="call_to_book observed on the website",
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
        "outreach_send_max_retries": 0,
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def _ready(store: OutreachStore, repository: Repository):
    business_id = _seed(repository)
    campaign = service.create_campaign(store, name="C", offer="booking automation")
    draft = service.generate_drafts(
        store, repository, _settings(), campaign.id, [business_id]
    )[0]
    assert draft.id is not None
    service.import_recipient(store, draft.id, f"owner{draft.id}@acme.example")
    refreshed = store.get_draft(draft.id)
    assert refreshed is not None
    return campaign, refreshed


def _approve_for_sending(store: OutreachStore, campaign, draft) -> None:
    service.approve_draft(store, _settings(), draft.id)
    service.approve_campaign(store, campaign.id)
    service.record_permission(
        store,
        email=draft.recipient_email,
        basis="CONSENT",
        evidence="Signed marketing consent form dated 2026-05-01",
        evidence_source="consent_form",
        recorded_by="operator:alex",
    )


def _send(store: OutreachStore, campaign):
    return service.send_campaign(
        store, _settings(), campaign.id, provider=FakeEmailProvider()
    )


# --- fingerprint unit --------------------------------------------------


def test_fingerprint_binds_recipient_subject_body_and_purpose() -> None:
    base = draft_content_fingerprint(
        recipient_email="owner@acme.example",
        subject="Hello",
        body="Body",
        purpose=MessagePurpose.MARKETING,
    )
    assert len(base) == 64
    assert base == draft_content_fingerprint(
        recipient_email="OWNER@acme.example",  # addresses compare normalized
        subject="Hello",
        body="Body",
        purpose=MessagePurpose.MARKETING,
    )
    assert base != draft_content_fingerprint(
        recipient_email="other@acme.example",
        subject="Hello",
        body="Body",
        purpose=MessagePurpose.MARKETING,
    )
    assert base != draft_content_fingerprint(
        recipient_email="owner@acme.example",
        subject="Hello",
        body="Changed",
        purpose=MessagePurpose.MARKETING,
    )
    assert base != draft_content_fingerprint(
        recipient_email="owner@acme.example",
        subject="Hello",
        body="Body",
        purpose=MessagePurpose.TRANSACTIONAL,
    )


# --- lifecycle ---------------------------------------------------------


def test_approval_records_the_exact_content_fingerprint() -> None:
    store, repository = _store()
    campaign, draft = _ready(store, repository)
    approved = service.approve_draft(store, _settings(), draft.id)
    expected = draft_content_fingerprint(
        recipient_email=draft.recipient_email,
        subject=draft.subject,
        body=draft.body,
        purpose=draft.purpose,
    )
    assert approved.approved_content_hash == expected


def test_edit_clears_approval_and_fingerprint() -> None:
    store, repository = _store()
    campaign, draft = _ready(store, repository)
    service.approve_draft(store, _settings(), draft.id)

    edited = service.edit_draft(
        store,
        repository,
        _settings(),
        draft.id,
        subject="A better subject",
        body="Hello there, " + "x" * 200,
    )
    assert edited.status is DraftStatus.DRAFT
    assert edited.approved_content_hash == ""

    reapproved = service.approve_draft(store, _settings(), draft.id)
    expected = draft_content_fingerprint(
        recipient_email=reapproved.recipient_email,
        subject=reapproved.subject,
        body=reapproved.body,
        purpose=reapproved.purpose,
    )
    assert reapproved.approved_content_hash == expected


def test_recipient_change_clears_approval_and_fingerprint() -> None:
    store, repository = _store()
    campaign, draft = _ready(store, repository)
    service.approve_draft(store, _settings(), draft.id)

    updated = store.update_draft_recipient(draft.id, "new-owner@acme.example")
    assert updated is not None
    assert updated.status is DraftStatus.DRAFT
    assert updated.approved_content_hash == ""


def test_regeneration_clears_approval_and_fingerprint() -> None:
    store, repository = _store()
    campaign, draft = _ready(store, repository)
    service.approve_draft(store, _settings(), draft.id)

    regenerated = service.regenerate_draft(store, repository, _settings(), draft.id)
    assert regenerated.status is DraftStatus.DRAFT
    assert regenerated.approved_content_hash == ""


def test_queueing_preserves_the_fingerprint() -> None:
    store, repository = _store()
    campaign, draft = _ready(store, repository)
    _approve_for_sending(store, campaign, draft)
    approved_hash = store.get_draft(draft.id).approved_content_hash  # type: ignore[union-attr]
    assert approved_hash

    queued = service.queue_campaign(store, campaign.id)
    assert queued[0].status is DraftStatus.QUEUED
    assert queued[0].approved_content_hash == approved_hash

    attempts = _send(store, campaign)
    assert attempts[0].status is SendStatus.SENT
    assert store.get_draft(draft.id).status is DraftStatus.SENT  # type: ignore[union-attr]


# --- send-time enforcement --------------------------------------------


def test_content_changed_after_approval_blocks_the_send() -> None:
    store, repository = _store()
    campaign, draft = _ready(store, repository)
    _approve_for_sending(store, campaign, draft)

    # Simulate tampering that bypasses the service (a direct SQL edit keeps the
    # APPROVED status and the old fingerprint).
    store.connection.execute(
        "UPDATE outreach_drafts SET body = ? WHERE id = ?",
        (draft.body + "\n\nOne more line added after approval.", draft.id),
    )
    store.connection.commit()

    attempts = _send(store, campaign)
    assert attempts[0].status is SendStatus.BLOCKED
    assert "approval" in attempts[0].error.lower()
    assert store.get_draft(draft.id).status is DraftStatus.APPROVED  # type: ignore[union-attr]


def test_missing_fingerprint_blocks_legacy_approval() -> None:
    store, repository = _store()
    campaign, draft = _ready(store, repository)
    # An old approved row (pre-fingerprint) must fail closed rather than send.
    store.set_draft_status(draft.id, DraftStatus.APPROVED, approved_at=utc_now())
    service.approve_campaign(store, campaign.id)
    service.record_permission(
        store,
        email=draft.recipient_email,
        basis="CONSENT",
        evidence="Signed marketing consent form dated 2026-05-01",
        evidence_source="consent_form",
        recorded_by="operator:alex",
    )

    attempts = _send(store, campaign)
    assert attempts[0].status is SendStatus.BLOCKED
    assert "fingerprint" in attempts[0].error.lower()
    assert not store.has_sent_attempt(draft.id)
