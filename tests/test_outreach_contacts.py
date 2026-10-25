"""Outreach integration with discovered contacts: recipient pre-fill rules.

Only VERIFIED addresses are auto-filled. INFERRED requires an explicit
operator action, and INVALID addresses are refused outright. Nothing here
sends email (the fake provider is never invoked).
"""

from __future__ import annotations

import pytest

from app.config.settings import Settings
from app.database.db import Database
from app.database.repository import Repository
from app.models import (
    Business,
    Confidence,
    Contact,
    EmailStatus,
    Signal,
    SignalCategory,
)
from app.outreach import service
from app.outreach.store import OutreachStore


def _contact(**overrides) -> Contact:
    base = {
        "business_id": 0,
        "full_name": "Jane Roe",
        "title": "Owner",
        "role_tier": 1,
        "email": "jane.roe@acme.example",
        "email_status": EmailStatus.VERIFIED,
        "confidence": Confidence.VERIFIED,
        "provider": "website",
        "source_url": "https://acme.example/team",
        "evidence": "Jane Roe, Owner | email observed: jane.roe@acme.example",
    }
    base.update(overrides)
    return Contact(**base)


def _seed(repository: Repository) -> int:
    business, _ = repository.upsert_business(
        Business(
            name="Acme Spa",
            website="https://acme.example",
            domain="acme.example",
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
            evidence="call to book observed on the website",
            confidence=Confidence.VERIFIED,
            source_url="https://acme.example",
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
        "outreach_provider": "fake",
        "outreach_sender_name": "Alex",
        "outreach_sender_email": "founder@oppleai.com",
        "outreach_physical_address": "1 Test St, Austin, TX",
        "outreach_unsubscribe_base_url": "https://oppleai.com/u",
        "outreach_unsubscribe_secret": "test-unsubscribe-secret",
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def _campaign(store: OutreachStore):  # noqa: ANN202
    return service.create_campaign(
        store, name="Spring", goal="book more", offer="booking automation"
    )


def test_verified_contact_is_auto_filled_as_recipient() -> None:
    store, repository = _store()
    business_id = _seed(repository)
    repository.upsert_contact(_contact(business_id=business_id))
    campaign = _campaign(store)

    drafts = service.generate_drafts(
        store, repository, _settings(), campaign.id, [business_id]
    )
    assert len(drafts) == 1
    assert drafts[0].recipient_email == "jane.roe@acme.example"
    assert drafts[0].recipient_source == "contact_discovery"


def test_inferred_contact_is_not_auto_filled() -> None:
    store, repository = _store()
    business_id = _seed(repository)
    repository.upsert_contact(
        _contact(
            business_id=business_id,
            email_status=EmailStatus.INFERRED,
            confidence=Confidence.INFERRED,
        )
    )
    campaign = _campaign(store)

    drafts = service.generate_drafts(
        store, repository, _settings(), campaign.id, [business_id]
    )
    # Requires operator review: never send-ready automatically.
    assert drafts[0].recipient_email == ""
    assert drafts[0].recipient_source == ""


def test_unknown_contact_has_no_auto_recipient() -> None:
    store, repository = _store()
    business_id = _seed(repository)
    repository.upsert_contact(
        _contact(business_id=business_id, email="", email_status=EmailStatus.UNKNOWN)
    )
    campaign = _campaign(store)

    drafts = service.generate_drafts(
        store, repository, _settings(), campaign.id, [business_id]
    )
    assert drafts[0].recipient_email == ""


def test_manual_recipient_wins_over_discovered() -> None:
    store, repository = _store()
    business_id = _seed(repository)
    repository.upsert_contact(_contact(business_id=business_id))
    campaign = _campaign(store)

    drafts = service.generate_drafts(
        store,
        repository,
        _settings(),
        campaign.id,
        [business_id],
        recipients={business_id: "operator@acme.example"},
    )
    assert drafts[0].recipient_email == "operator@acme.example"
    assert drafts[0].recipient_source == "manual"


def test_invalid_contact_address_is_refused_by_import_recipient() -> None:
    store, repository = _store()
    business_id = _seed(repository)
    repository.upsert_contact(
        _contact(
            business_id=business_id,
            email="dead@acme.example",
            email_status=EmailStatus.INVALID,
        )
    )
    campaign = _campaign(store)
    draft = service.generate_drafts(
        store, repository, _settings(), campaign.id, [business_id]
    )[0]
    assert draft.recipient_email == ""

    with pytest.raises(ValueError, match="INVALID"):
        service.import_recipient(
            store,
            draft.id,
            "dead@acme.example",
            repository=repository,
        )


def test_import_recipient_without_repository_still_validates_syntax() -> None:
    store, repository = _store()
    business_id = _seed(repository)
    campaign = _campaign(store)
    draft = service.generate_drafts(
        store, repository, _settings(), campaign.id, [business_id]
    )[0]
    with pytest.raises(ValueError):
        service.import_recipient(store, draft.id, "not-an-email")


def test_discovery_does_not_auto_approve_or_send() -> None:
    store, repository = _store()
    business_id = _seed(repository)
    repository.upsert_contact(_contact(business_id=business_id))
    campaign = _campaign(store)

    drafts = service.generate_drafts(
        store, repository, _settings(), campaign.id, [business_id]
    )
    # A pre-filled draft is still only a draft: approval + authorization
    # are separate, explicit steps.
    from app.outreach.models import DraftStatus

    assert drafts[0].status is DraftStatus.DRAFT
