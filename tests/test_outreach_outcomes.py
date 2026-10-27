"""Meeting/outcome tracking: bookings, attendance and conversion are manual.

There is no calendar, CRM or inbound-mail integration, so an outcome is only
ever recorded by an operator with evidence. Sending an email never creates a
booking, and an unrecorded attendance/conversion stays ``UNKNOWN`` rather than
being treated as a negative.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from app.config.settings import Settings
from app.database.db import Database
from app.database.repository import Repository
from app.models import Business, Confidence, Signal, SignalCategory
from app.outreach import service
from app.outreach.models import (
    AttendanceStatus,
    ConversionStatus,
    DraftStatus,
    MessagePurpose,
    SendStatus,
)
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
            evidence="Please call us to book an appointment",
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
        "outreach_sending_enabled": False,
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


def _draft(store: OutreachStore, repository: Repository):
    business_id = _seed(repository)
    campaign = service.create_campaign(store, name="C", offer="booking automation")
    draft = service.generate_drafts(
        store, repository, _settings(), campaign.id, [business_id]
    )[0]
    assert draft.id is not None
    service.import_recipient(store, draft.id, "owner@acme.example")
    refreshed = store.get_draft(draft.id)
    assert refreshed is not None
    return campaign, refreshed


def _sent_draft(store: OutreachStore, repository: Repository):
    campaign, draft = _draft(store, repository)
    sent = store.set_draft_status(draft.id, DraftStatus.SENT)
    assert sent is not None
    return campaign, sent


# --- booking -----------------------------------------------------------


def test_booking_requires_a_sent_or_replied_draft() -> None:
    store, repository = _store()
    _, draft = _draft(store, repository)
    with pytest.raises(ValueError, match="sent or replied"):
        service.record_booking(
            store,
            draft.id,
            evidence="Calendly booking confirmation 2026-10-25",
            recorded_by="operator:alex",
        )


def test_booking_requires_evidence() -> None:
    store, repository = _store()
    _, draft = _sent_draft(store, repository)
    with pytest.raises(ValueError, match="evidence"):
        service.record_booking(store, draft.id, evidence="  ")


def test_booking_records_unknown_attendance_and_conversion() -> None:
    store, repository = _store()
    _, draft = _sent_draft(store, repository)
    outcome = service.record_booking(
        store,
        draft.id,
        evidence="Calendly confirmation 2026-10-25",
        evidence_source="manual:calendly",
        notes="Demo booked for 2026-10-30",
        recorded_by="operator:alex",
    )
    assert outcome.booked is True
    assert outcome.booking_evidence == "Calendly confirmation 2026-10-25"
    assert outcome.attendance is AttendanceStatus.UNKNOWN
    assert outcome.conversion is ConversionStatus.UNKNOWN
    assert outcome.draft_id == draft.id
    assert outcome.campaign_id == draft.campaign_id
    assert outcome.business_id == draft.business_id
    assert outcome.recorded_by == "operator:alex"


def test_booking_is_allowed_after_a_reply() -> None:
    store, repository = _store()
    _, draft = _sent_draft(store, repository)
    service.mark_replied(store, draft.id, note="interested")
    outcome = service.record_booking(
        store,
        draft.id,
        evidence="Email reply confirms a demo",
        recorded_by="operator:alex",
    )
    assert outcome.booked is True


def test_duplicate_booking_is_rejected() -> None:
    store, repository = _store()
    _, draft = _sent_draft(store, repository)
    service.record_booking(store, draft.id, evidence="first")
    with pytest.raises(ValueError, match="already"):
        service.record_booking(store, draft.id, evidence="second")


# --- attendance --------------------------------------------------------


def test_attendance_requires_a_booking() -> None:
    store, repository = _store()
    _, draft = _sent_draft(store, repository)
    with pytest.raises(ValueError, match="booking"):
        service.record_attendance(store, draft.id, attended=True)


def test_attendance_records_attended_and_no_show() -> None:
    store, repository = _store()
    _, attended_draft = _sent_draft(store, repository)
    service.record_booking(store, attended_draft.id, evidence="booking")
    attended = service.record_attendance(
        store,
        attended_draft.id,
        attended=True,
        notes="Joined the demo",
        recorded_by="operator:alex",
    )
    assert attended.attendance is AttendanceStatus.ATTENDED

    _, no_show_draft = _sent_draft(store, repository)
    service.record_booking(store, no_show_draft.id, evidence="booking")
    no_show = service.record_attendance(
        store,
        no_show_draft.id,
        attended=False,
        notes="Did not join the demo",
    )
    assert no_show.attendance is AttendanceStatus.NO_SHOW


def test_attendance_cannot_change_once_recorded() -> None:
    store, repository = _store()
    _, draft = _sent_draft(store, repository)
    service.record_booking(store, draft.id, evidence="booking")
    service.record_attendance(store, draft.id, attended=True)
    with pytest.raises(ValueError, match="already"):
        service.record_attendance(store, draft.id, attended=False)


# --- conversion --------------------------------------------------------


def test_conversion_requires_attended_attendance() -> None:
    store, repository = _store()
    _, draft = _sent_draft(store, repository)
    service.record_booking(store, draft.id, evidence="booking")

    with pytest.raises(ValueError, match="attended"):
        service.record_conversion(store, draft.id, converted=True)

    service.record_attendance(store, draft.id, attended=False)
    with pytest.raises(ValueError, match="attended"):
        service.record_conversion(store, draft.id, converted=True)


def test_conversion_records_converted_after_attendance() -> None:
    store, repository = _store()
    _, draft = _sent_draft(store, repository)
    service.record_booking(store, draft.id, evidence="booking")
    service.record_attendance(store, draft.id, attended=True)
    outcome = service.record_conversion(
        store,
        draft.id,
        converted=True,
        notes="Signed the starter plan",
        recorded_by="operator:alex",
    )
    assert outcome.conversion is ConversionStatus.CONVERTED
    assert outcome.converted_at


def test_conversion_records_not_converted_after_attendance() -> None:
    store, repository = _store()
    _, draft = _sent_draft(store, repository)
    service.record_booking(store, draft.id, evidence="booking")
    service.record_attendance(store, draft.id, attended=True)
    outcome = service.record_conversion(store, draft.id, converted=False)
    assert outcome.conversion is ConversionStatus.NOT_CONVERTED


def test_conversion_cannot_be_rewritten() -> None:
    store, repository = _store()
    _, draft = _sent_draft(store, repository)
    service.record_booking(store, draft.id, evidence="booking")
    service.record_attendance(store, draft.id, attended=True)
    service.record_conversion(store, draft.id, converted=True)
    with pytest.raises(ValueError, match="already"):
        service.record_conversion(store, draft.id, converted=False)


# --- sending never claims an outcome -----------------------------------


def test_sending_an_email_never_creates_an_outcome() -> None:
    store, repository = _store()
    campaign, draft = _draft(store, repository)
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

    attempts = service.send_campaign(
        store,
        _settings(outreach_sending_enabled=True),
        campaign.id,
        provider=FakeEmailProvider(),
    )
    assert attempts[0].status is SendStatus.SENT
    assert store.get_outcome(draft.id) is None


def test_outcome_is_scoped_to_its_draft_and_roundtrips() -> None:
    store, repository = _store()
    _, draft = _sent_draft(store, repository)
    service.record_booking(store, draft.id, evidence="booking")
    rows = store.list_outcomes(campaign_id=draft.campaign_id)
    assert [row.draft_id for row in rows] == [draft.id]
    assert rows[0].attendance is AttendanceStatus.UNKNOWN


def test_transactional_purpose_is_irrelevant_to_outcome_tracking() -> None:
    store, repository = _store()
    _, draft = _sent_draft(store, repository)
    store.upsert_draft(replace(draft, purpose=MessagePurpose.TRANSACTIONAL))
    outcome = service.record_booking(store, draft.id, evidence="booking")
    assert outcome.booked is True
