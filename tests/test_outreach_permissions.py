"""Tests for recipient permission (consent) safeguards on marketing sends.

These cover the safety milestone: a marketing/prospecting email must carry a
documented, reviewable permission record for the recipient before it can be
sent. Approval never bypasses the requirement, follow-ups inherit it, and a
withdrawn permission blocks all future contact. Everything runs against the
offline fake provider; no real email is ever sent.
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
    DraftStatus,
    MessagePurpose,
    PermissionBasis,
    PermissionStatus,
    SendStatus,
)
from app.outreach.providers import FakeEmailProvider
from app.outreach.store import OutreachStore

_GOOD_EVIDENCE = "Signed marketing consent form dated 2026-05-01"
_GOOD_SOURCE = "consent_form"
_GOOD_BY = "operator:alex"
_AFTER_DUE = "2026-10-25T12:00:00+00:00"
# Schedule the follow-up from a fixed instant so its due date (delay_days after
# this) is deterministic and always precedes _AFTER_DUE. Using the real clock
# made this test lapse once wall-clock time drifted past the constant.
_SCHEDULED_AT = "2026-10-20T12:00:00+00:00"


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


def _approved_marketing_draft(
    store: OutreachStore, repository: Repository, *, email: str = "owner@acme.example"
):
    """A clean, approved MARKETING draft with a recipient, ready to send."""
    business_id = _seed(repository)
    campaign = service.create_campaign(store, name="C")
    draft = service.generate_drafts(
        store, repository, _settings(), campaign.id, [business_id]
    )[0]
    assert draft.id is not None
    service.import_recipient(store, draft.id, email)
    service.approve_draft(store, _settings(), draft.id)
    service.approve_campaign(store, campaign.id)
    return store.get_draft(draft.id), campaign


def _grant(
    store: OutreachStore,
    email: str = "owner@acme.example",
    *,
    purpose: MessagePurpose = MessagePurpose.MARKETING,
):
    return service.record_permission(
        store,
        email=email,
        purpose=purpose,
        basis=PermissionBasis.CONSENT,
        evidence=_GOOD_EVIDENCE,
        evidence_source=_GOOD_SOURCE,
        recorded_by=_GOOD_BY,
    )


# --- 1. marketing sends blocked without a permission record -----------------


def test_marketing_send_blocked_without_permission():
    store, repository = _store()
    draft, campaign = _approved_marketing_draft(store, repository)
    provider = FakeEmailProvider()

    attempts = service.send_campaign(store, _settings(), campaign.id, provider=provider)

    assert attempts[0].status is SendStatus.BLOCKED
    assert "permission" in attempts[0].error.lower()
    # Never touches the provider.
    assert provider.sent == []
    # Attempt is recorded so the block is auditable.
    assert store.attempts_for_draft(draft.id)[0].status is SendStatus.BLOCKED


def test_marketing_send_allowed_with_recorded_permission():
    store, repository = _store()
    draft, campaign = _approved_marketing_draft(store, repository)
    _grant(store)
    provider = FakeEmailProvider()

    attempts = service.send_campaign(store, _settings(), campaign.id, provider=provider)

    assert attempts[0].status is SendStatus.SENT
    assert len(provider.sent) == 1


# --- 2. approval does not bypass the permission requirement ------------------


def test_approval_does_not_grant_permission():
    store, repository = _store()
    business_id = _seed(repository)
    campaign = service.create_campaign(store, name="C")
    draft = service.generate_drafts(
        store, repository, _settings(), campaign.id, [business_id]
    )[0]
    assert draft.id is not None
    service.import_recipient(store, draft.id, "owner@acme.example")

    # Approving the draft and the campaign still succeeds...
    approved = service.approve_draft(store, _settings(), draft.id)
    assert approved.status is DraftStatus.APPROVED
    service.approve_campaign(store, campaign.id)

    # ...but the send is still blocked by the missing permission.
    attempts = service.send_campaign(
        store, _settings(), campaign.id, provider=FakeEmailProvider()
    )
    assert attempts[0].status is SendStatus.BLOCKED
    assert "permission" in attempts[0].error.lower()


# --- 3. evidence quality gate ------------------------------------------------


def test_record_permission_rejects_arbitrary_evidence():
    store, repository = _store()
    _approved_marketing_draft(store, repository)

    with pytest.raises(ValueError):
        service.record_permission(
            store,
            email="owner@acme.example",
            basis=PermissionBasis.CONSENT,
            evidence="hi",
            evidence_source=_GOOD_SOURCE,
            recorded_by=_GOOD_BY,
        )


def test_record_permission_rejects_public_email_as_evidence():
    store, repository = _store()
    _approved_marketing_draft(store, repository)

    # A bare email address is not proof of permission.
    with pytest.raises(ValueError):
        service.record_permission(
            store,
            email="owner@acme.example",
            basis=PermissionBasis.CONSENT,
            evidence="owner@acme.example",
            evidence_source=_GOOD_SOURCE,
            recorded_by=_GOOD_BY,
        )


def test_record_permission_requires_provenance():
    store, repository = _store()
    _approved_marketing_draft(store, repository)

    for kwargs in (
        {"evidence_source": "", "recorded_by": _GOOD_BY},
        {"evidence_source": _GOOD_SOURCE, "recorded_by": ""},
    ):
        with pytest.raises(ValueError):
            service.record_permission(
                store,
                email="owner@acme.example",
                basis=PermissionBasis.CONSENT,
                evidence=_GOOD_EVIDENCE,
                **kwargs,
            )


def test_record_permission_rejects_unknown_basis():
    store, repository = _store()
    _approved_marketing_draft(store, repository)

    with pytest.raises(ValueError):
        service.record_permission(
            store,
            email="owner@acme.example",
            basis="PUBLIC_EMAIL",  # type: ignore[arg-type]
            evidence=_GOOD_EVIDENCE,
            evidence_source=_GOOD_SOURCE,
            recorded_by=_GOOD_BY,
        )


def test_record_permission_rejects_invalid_email():
    store, _ = _store()

    with pytest.raises(ValueError):
        service.record_permission(
            store,
            email="not-an-email",
            basis=PermissionBasis.CONSENT,
            evidence=_GOOD_EVIDENCE,
            evidence_source=_GOOD_SOURCE,
            recorded_by=_GOOD_BY,
        )


# --- 4. follow-ups inherit the permission requirement -----------------------


def test_followup_send_requires_permission():
    store, repository = _store()
    parent, campaign = _approved_marketing_draft(store, repository)
    assert parent.id is not None
    _grant(store)
    service.send_campaign(store, _settings(), campaign.id, provider=FakeEmailProvider())

    # Schedule + approve the follow-up, then withdraw permission before sending.
    followup = service.schedule_followup(
        store, repository, _settings(), parent.id, now=_SCHEDULED_AT
    )
    assert followup is not None and followup.id is not None
    # Guard the coupling: the follow-up must actually be due at _AFTER_DUE,
    # otherwise the send gate skips it and the block under test never runs.
    assert followup.due_at < _AFTER_DUE
    service.approve_draft(store, _settings(), followup.id)
    service.withdraw_permission(store, email="owner@acme.example")

    provider = FakeEmailProvider()
    attempts = service.send_campaign(
        store, _settings(), campaign.id, provider=provider, now=_AFTER_DUE
    )
    assert attempts[-1].status is SendStatus.BLOCKED
    assert "permission" in attempts[-1].error.lower()
    assert provider.sent == []


# --- 5. withdrawal blocks subsequent sends ----------------------------------


def test_withdrawn_permission_blocks_send():
    store, repository = _store()
    draft, campaign = _approved_marketing_draft(store, repository)
    _grant(store)
    assert service.has_marketing_permission(store, "owner@acme.example") is True

    withdrawn = service.withdraw_permission(store, email="owner@acme.example")
    assert withdrawn.status is PermissionStatus.WITHDRAWN
    assert service.has_marketing_permission(store, "owner@acme.example") is False

    attempts = service.send_campaign(
        store, _settings(), campaign.id, provider=FakeEmailProvider()
    )
    assert attempts[0].status is SendStatus.BLOCKED
    assert "permission" in attempts[0].error.lower()


def test_withdraw_cancels_pending_drafts():
    store, repository = _store()
    parent, campaign = _approved_marketing_draft(store, repository)
    assert parent.id is not None
    _grant(store)
    service.send_campaign(store, _settings(), campaign.id, provider=FakeEmailProvider())
    followup = service.schedule_followup(store, repository, _settings(), parent.id)
    assert followup is not None and followup.id is not None

    service.withdraw_permission(store, email="owner@acme.example")

    cancelled = store.get_draft(followup.id)
    assert cancelled is not None and cancelled.status is DraftStatus.REJECTED


def test_recording_permission_reactivates_withdrawn():
    store, _ = _store()
    _grant(store)
    service.withdraw_permission(store, email="owner@acme.example")
    assert service.has_marketing_permission(store, "owner@acme.example") is False

    _grant(store)
    assert service.has_marketing_permission(store, "owner@acme.example") is True


# --- 6. removing suppression does not restore permission --------------------


def test_removing_suppression_does_not_restore_permission():
    store, repository = _store()
    draft, campaign = _approved_marketing_draft(store, repository)
    _grant(store)
    service.withdraw_permission(store, email="owner@acme.example")

    store.add_suppression("owner@acme.example", reason="opt_out")
    store.remove_suppression("owner@acme.example")
    assert store.is_suppressed("owner@acme.example") is False

    attempts = service.send_campaign(
        store, _settings(), campaign.id, provider=FakeEmailProvider()
    )
    assert attempts[0].status is SendStatus.BLOCKED
    assert "permission" in attempts[0].error.lower()


# --- 7. blocked sends never reach the provider ------------------------------


def test_blocked_send_never_calls_provider_and_is_recorded():
    store, repository = _store()
    draft, campaign = _approved_marketing_draft(store, repository)
    provider = FakeEmailProvider()

    service.send_campaign(store, _settings(), campaign.id, provider=provider)

    assert provider.sent == []
    attempts = store.attempts_for_draft(draft.id)
    assert len(attempts) == 1
    assert attempts[0].status is SendStatus.BLOCKED
    assert "permission" in attempts[0].error.lower()
    # The draft is not advanced to SENT.
    current = store.get_draft(draft.id)
    assert current is not None and current.status is not DraftStatus.SENT


# --- 8. transactional vs marketing ------------------------------------------


def test_transactional_purpose_bypasses_marketing_requirement():
    store, repository = _store()
    draft, campaign = _approved_marketing_draft(store, repository)
    assert draft.campaign_id is not None and draft.business_id is not None

    transactional = replace(draft, purpose=MessagePurpose.TRANSACTIONAL)
    store.upsert_draft(transactional)
    # Purpose is part of the exact-version approval fingerprint, so changing it
    # invalidates the old approval. Re-open the draft and approve the new version.
    store.set_draft_status(draft.id, DraftStatus.DRAFT)
    service.approve_draft(store, _settings(), draft.id)

    provider = FakeEmailProvider()
    attempts = service.send_campaign(store, _settings(), campaign.id, provider=provider)
    assert attempts[0].status is SendStatus.SENT
    assert len(provider.sent) == 1


def test_draft_purpose_defaults_to_marketing_and_roundtrips():
    store, repository = _store()
    draft, _ = _approved_marketing_draft(store, repository)
    assert draft.purpose is MessagePurpose.MARKETING

    store.upsert_draft(replace(draft, purpose=MessagePurpose.TRANSACTIONAL))
    reloaded = store.get_draft(draft.id)
    assert reloaded is not None
    assert reloaded.purpose is MessagePurpose.TRANSACTIONAL


# --- 9. existing controls remain in force -----------------------------------


def test_permission_does_not_bypass_suppression():
    store, repository = _store()
    draft, campaign = _approved_marketing_draft(store, repository)
    _grant(store)
    store.add_suppression("owner@acme.example", reason="opt_out")

    attempts = service.send_campaign(
        store, _settings(), campaign.id, provider=FakeEmailProvider()
    )
    assert attempts[0].status is SendStatus.BLOCKED
    assert "suppressed" in attempts[0].error.lower()


def test_permission_does_not_bypass_compliance():
    store, repository = _store()
    draft, campaign = _approved_marketing_draft(store, repository)
    _grant(store)

    attempts = service.send_campaign(
        store,
        _settings(outreach_physical_address="", outreach_sender_email=""),
        campaign.id,
        provider=FakeEmailProvider(),
    )
    assert attempts[0].status is SendStatus.BLOCKED
    assert "compliance" in attempts[0].error.lower()


# --- 10. switch + defaults ---------------------------------------------------


def test_require_permission_defaults_on_and_is_configurable():
    store, repository = _store()
    draft, campaign = _approved_marketing_draft(store, repository)

    assert Settings().outreach_require_permission is True

    provider = FakeEmailProvider()
    attempts = service.send_campaign(
        store,
        _settings(outreach_require_permission=False),
        campaign.id,
        provider=provider,
    )
    assert attempts[0].status is SendStatus.SENT
    assert len(provider.sent) == 1


def test_schema_creates_permissions_table():
    store, _ = _store()
    names = {
        row[0]
        for row in store.connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    assert "outreach_permissions" in names
