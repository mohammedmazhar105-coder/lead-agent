"""Follow-up management tests for the outreach subsystem (offline provider only).

Covers scheduled follow-up drafts, due-date gating, idempotency, step caps,
suppression on reply/bounce/opt-out and the schema migration that adds the
follow-up columns.
"""

from __future__ import annotations

import json
from pathlib import Path

from app.config.defaults import load_outreach
from app.config.settings import Settings
from app.database.db import Database
from app.database.repository import Repository
from app.models import Business, Confidence, Signal, SignalCategory
from app.outreach import service
from app.outreach.models import DraftStatus, SendStatus
from app.outreach.providers import FakeEmailProvider
from app.outreach.store import OutreachStore

_NOW = "2026-10-14T12:00:00+00:00"
_AFTER_DUE = "2026-10-25T12:00:00+00:00"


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


def _config_file(tmp_path: Path, **followups: object) -> str:
    config = load_outreach()
    block: dict[str, object] = {
        "enabled": True,
        "max_steps": 2,
        "delay_days": 3,
        "subject_prefix": "Re: ",
    }
    block.update(followups)
    config["followups"] = block
    path = tmp_path / "outreach.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    return str(path)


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


def _sent(
    store: OutreachStore,
    repository: Repository,
    settings: Settings,
    **seed_kw: object,
) -> tuple[object, object]:
    business_id = _seed(repository, **seed_kw)  # type: ignore[arg-type]
    campaign = service.create_campaign(store, name="C", offer="booking automation")
    draft = service.generate_drafts(
        store, repository, settings, campaign.id, [business_id]
    )[0]
    assert draft.id is not None
    recipient = f"owner{draft.id}@acme.example"
    service.import_recipient(store, draft.id, recipient)
    service.approve_draft(store, settings, draft.id)
    service.approve_campaign(store, campaign.id)
    service.record_permission(
        store,
        email=recipient,
        basis="CONSENT",
        evidence="Signed marketing consent form dated 2026-05-01",
        evidence_source="consent_form",
        recorded_by="operator:alex",
    )
    service.send_campaign(store, settings, campaign.id, provider=FakeEmailProvider())
    return campaign, store.get_draft(draft.id)


def test_followup_requires_sent_parent():
    store, repository = _store()
    campaign = service.create_campaign(store, name="C")
    draft = service.generate_drafts(
        store, repository, _settings(), campaign.id, [_seed(repository)]
    )[0]
    assert draft.id is not None
    try:
        service.schedule_followup(store, repository, _settings(), draft.id)
    except ValueError as exc:
        assert "sent" in str(exc).lower()
    else:  # pragma: no cover
        raise AssertionError("expected ValueError for an unsent parent draft")


def test_followup_created_after_send_with_due_and_link():
    store, repository = _store()
    _, parent = _sent(store, repository, _settings())
    assert parent.id is not None
    followup = service.schedule_followup(
        store, repository, _settings(), parent.id, now=_NOW
    )
    assert followup is not None
    assert followup.step == 1
    assert followup.follow_up_of == parent.id
    assert followup.status is DraftStatus.DRAFT
    assert followup.due_at == "2026-10-17T12:00:00+00:00"
    assert followup.validation == ()
    assert followup.subject.startswith("Re: ")
    assert followup.recipient_email == parent.recipient_email
    # Evidence is carried over from the sent parent, so it stays grounded.
    assert followup.evidence == parent.evidence


def test_followup_is_idempotent():
    store, repository = _store()
    _, parent = _sent(store, repository, _settings())
    assert parent.id is not None
    first = service.schedule_followup(store, repository, _settings(), parent.id, now=_NOW)
    again = service.schedule_followup(store, repository, _settings(), parent.id, now=_NOW)
    assert first is not None and again is not None
    assert first.id == again.id


def test_followup_respects_max_steps(tmp_path):
    store, repository = _store()
    settings = _settings(outreach_file=_config_file(tmp_path, max_steps=1))
    campaign, parent = _sent(store, repository, settings)
    followup = service.schedule_followup(store, repository, settings, parent.id, now=_NOW)
    assert followup is not None and followup.step == 1
    # A step beyond max_steps yields nothing.
    exhausted = service.schedule_followup(
        store, repository, settings, followup.id, now=_NOW
    )
    assert exhausted is None


def test_schedule_followups_for_campaign_covers_all_sent():
    store, repository = _store()
    settings = _settings()
    first = _seed(repository, slug="acme")
    second = _seed(repository, key="manual_booking_language", slug="bloom")
    campaign = service.create_campaign(store, name="C", offer="booking automation")
    drafts = service.generate_drafts(
        store, repository, settings, campaign.id, [first, second]
    )
    for draft in drafts:
        assert draft.id is not None
        service.import_recipient(store, draft.id, f"owner{draft.id}@acme.example")
        service.approve_draft(store, settings, draft.id)
    service.approve_campaign(store, campaign.id)
    for draft in drafts:
        service.record_permission(
            store,
            email=f"owner{draft.id}@acme.example",
            basis="CONSENT",
            evidence="Signed marketing consent form dated 2026-05-01",
            evidence_source="consent_form",
            recorded_by="operator:alex",
        )
    service.send_campaign(store, settings, campaign.id, provider=FakeEmailProvider())

    produced = service.schedule_followups_for_campaign(
        store, repository, settings, campaign.id, now=_NOW
    )
    assert len(produced) == 2
    assert all(d.step == 1 for d in produced)


def test_followup_defaults_when_config_block_absent(tmp_path):
    store, repository = _store()
    config = load_outreach()
    config.pop("followups", None)
    path = tmp_path / "outreach.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    settings = _settings(outreach_file=str(path))
    _, parent = _sent(store, repository, settings)
    followup = service.schedule_followup(store, repository, settings, parent.id, now=_NOW)
    assert followup is not None
    assert followup.step == 1
    assert followup.due_at == "2026-10-17T12:00:00+00:00"


def test_followup_blocked_for_suppressed_recipient():
    store, repository = _store()
    _, parent = _sent(store, repository, _settings())
    assert parent.id is not None
    store.add_suppression(parent.recipient_email, reason="opt_out")
    result = service.schedule_followup(store, repository, _settings(), parent.id, now=_NOW)
    assert result is None
    assert store.draft_for(parent.campaign_id, parent.business_id, 1) is None


def test_due_gate_blocks_send_until_due(tmp_path):
    store, repository = _store()
    settings = _settings(outreach_file=_config_file(tmp_path, delay_days=3))
    campaign, parent = _sent(store, repository, settings)
    followup = service.schedule_followup(
        store, repository, settings, parent.id, now=_NOW
    )
    assert followup is not None and followup.id is not None
    service.approve_draft(store, settings, followup.id)

    # Before the due date the follow-up is skipped, not sent.
    early = service.send_campaign(
        store, settings, campaign.id, provider=FakeEmailProvider(), now=_NOW
    )
    assert early == []
    assert store.get_draft(followup.id).status is DraftStatus.APPROVED  # type: ignore[union-attr]

    # Once due, the same approved follow-up is sent.
    due = service.send_campaign(
        store, settings, campaign.id, provider=FakeEmailProvider(), now=_AFTER_DUE
    )
    assert [a.status for a in due] == [SendStatus.SENT]
    assert store.get_draft(followup.id).status is DraftStatus.SENT  # type: ignore[union-attr]


def test_reply_cancels_pending_followups():
    store, repository = _store()
    campaign, parent = _sent(store, repository, _settings())
    followup = service.schedule_followup(
        store, repository, _settings(), parent.id, now=_NOW
    )
    assert followup is not None and followup.id is not None
    service.mark_replied(store, parent.id, note="not interested")
    assert store.get_draft(followup.id).status is DraftStatus.REJECTED  # type: ignore[union-attr]
    events = {event.event_type for event in store.list_audit()}
    assert "followup_cancelled" in events


def test_bounce_cancels_pending_followups():
    store, repository = _store()
    campaign, parent = _sent(store, repository, _settings())
    followup = service.schedule_followup(
        store, repository, _settings(), parent.id, now=_NOW
    )
    assert followup is not None and followup.id is not None
    service.mark_bounced(store, parent.id)
    assert store.get_draft(followup.id).status is DraftStatus.REJECTED  # type: ignore[union-attr]


def test_suppress_recipient_cancels_followups():
    store, repository = _store()
    _, parent = _sent(store, repository, _settings())
    followup = service.schedule_followup(
        store, repository, _settings(), parent.id, now=_NOW
    )
    assert followup is not None and followup.id is not None
    service.suppress_recipient(
        store, parent.recipient_email, reason="opt_out", note="unsubscribe"
    )
    assert store.get_draft(followup.id).status is DraftStatus.REJECTED  # type: ignore[union-attr]
    assert store.is_suppressed(parent.recipient_email)


def test_cancel_followups_skips_already_sent():
    store, repository = _store()
    campaign, parent = _sent(store, repository, _settings())
    first = service.schedule_followup(store, repository, _settings(), parent.id, now=_NOW)
    assert first is not None and first.id is not None
    service.approve_draft(store, _settings(), first.id)
    service.send_campaign(
        store, _settings(), campaign.id, provider=FakeEmailProvider(), now=_AFTER_DUE
    )
    second = service.schedule_followup(
        store, repository, _settings(), first.id, now=_NOW
    )
    assert second is not None and second.id is not None

    cancelled = service.cancel_followups(store, parent.id, reason="cleanup")
    # The already-sent first follow-up is untouched; the pending second is not
    # a child of parent, so it is left alone too.
    assert cancelled == []
    assert store.get_draft(first.id).status is DraftStatus.SENT  # type: ignore[union-attr]
    assert store.get_draft(second.id).status is DraftStatus.DRAFT  # type: ignore[union-attr]


def test_followup_disabled_in_config(tmp_path):
    store, repository = _store()
    settings = _settings(outreach_file=_config_file(tmp_path, enabled=False))
    _, parent = _sent(store, repository, settings)
    try:
        service.schedule_followup(store, repository, settings, parent.id)
    except ValueError as exc:
        assert "disabled" in str(exc).lower()
    else:  # pragma: no cover
        raise AssertionError("expected ValueError when follow-ups are disabled")


def test_followup_draft_exposes_due_and_step_via_store():
    store, repository = _store()
    _, parent = _sent(store, repository, _settings())
    followup = service.schedule_followup(
        store, repository, _settings(), parent.id, now=_NOW
    )
    assert followup is not None and followup.id is not None
    reloaded = store.get_draft(followup.id)
    assert reloaded is not None
    assert reloaded.step == 1
    assert reloaded.due_at == followup.due_at
    assert reloaded.follow_up_of == parent.id
