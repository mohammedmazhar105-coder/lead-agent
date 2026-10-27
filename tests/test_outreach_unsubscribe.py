"""Tests for signed unsubscribe tokens and opt-out (permission withdrawal).

Covers the safety milestone: the unsubscribe link is a signed, expiring,
purpose-bound token; a missing or invalid opt-out path blocks marketing sends;
and opting out withdraws the recipient's permission, suppresses the address and
cancels pending drafts -- never to be restored by a later reply or bounce.
Everything runs against the offline fake provider; no real email is sent.
"""

from __future__ import annotations

import base64
import json

import pytest

from app.config.settings import Settings
from app.database.db import Database
from app.database.repository import Repository
from app.models import Business, Confidence, Signal, SignalCategory
from app.outreach import service
from app.outreach.compliance import (
    build_unsubscribe_url,
    check_compliance,
    validate_unsubscribe_url,
)
from app.outreach.models import (
    DraftStatus,
    MessagePurpose,
    PermissionBasis,
    SendStatus,
)
from app.outreach.providers import FakeEmailProvider
from app.outreach.store import OutreachStore
from app.outreach.tokens import (
    parse_unsubscribe_token,
    sign_unsubscribe_token,
    unsubscribe_email_digest,
)

_SECRET = "s3cret"
_EXPIRES = 2_000_000_000
_NOW = 1_900_000_000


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


def _grant(store: OutreachStore, email: str = "owner@acme.example"):
    return service.record_permission(
        store,
        email=email,
        basis=PermissionBasis.CONSENT,
        evidence="Signed marketing consent form dated 2026-05-01",
        evidence_source="consent_form",
        recorded_by="operator:alex",
    )


def _sign(**overrides: object) -> str:
    base: dict[str, object] = {
        "draft_id": 7,
        "email": "owner@acme.example",
        "purpose": MessagePurpose.MARKETING,
        "secret": _SECRET,
        "expires_at": _EXPIRES,
    }
    base.update(overrides)
    return sign_unsubscribe_token(**base)  # type: ignore[arg-type]


def _forge(token: str, field: str, value: object) -> str:
    """Re-encode the payload without re-signing (signature must then fail)."""
    version, body, signature = token.split(".")
    padding = "=" * (-len(body) % 4)
    payload = json.loads(base64.urlsafe_b64decode(body + padding))
    payload[field] = value
    new_body = (
        base64.urlsafe_b64encode(
            json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        )
        .rstrip(b"=")
        .decode("ascii")
    )
    return f"{version}.{new_body}.{signature}"


# --- token signing and verification -----------------------------------------


def test_signed_token_round_trips():
    claims = parse_unsubscribe_token(_sign(), _SECRET, now=_NOW)
    assert claims is not None
    assert claims.draft_id == 7
    assert claims.email_digest == unsubscribe_email_digest(_SECRET, "owner@acme.example")
    assert claims.purpose is MessagePurpose.MARKETING
    assert claims.expires_at == _EXPIRES


def test_token_carries_no_plaintext_address():
    token = _sign(email="secret-person@acme.example")
    assert "secret-person" not in token
    assert "acme.example" not in token


def test_token_binds_transactional_purpose():
    token = _sign(purpose=MessagePurpose.TRANSACTIONAL)
    claims = parse_unsubscribe_token(token, _SECRET, now=_NOW)
    assert claims is not None and claims.purpose is MessagePurpose.TRANSACTIONAL


def test_token_rejected_with_wrong_secret():
    assert parse_unsubscribe_token(_sign(), "other", now=_NOW) is None


def test_token_rejected_when_secret_missing():
    assert parse_unsubscribe_token(_sign(), "", now=_NOW) is None


def test_token_rejected_when_expired():
    token = _sign(expires_at=1_000)
    assert parse_unsubscribe_token(token, _SECRET, now=1_000) is None


def test_token_rejects_tampered_recipient_digest():
    assert parse_unsubscribe_token(
        _forge(_sign(), "h", unsubscribe_email_digest(_SECRET, "attacker@evil.example")),
        _SECRET,
        now=_NOW,
    ) is None


def test_token_rejects_tampered_draft():
    assert parse_unsubscribe_token(_forge(_sign(), "d", 999), _SECRET, now=_NOW) is None


def test_token_rejects_tampered_purpose():
    assert parse_unsubscribe_token(
        _forge(_sign(), "p", "TRANSACTIONAL"), _SECRET, now=_NOW
    ) is None


def test_token_rejects_tampered_expiry():
    assert parse_unsubscribe_token(
        _forge(_sign(), "x", _EXPIRES + 999_999), _SECRET, now=_NOW
    ) is None


def test_token_rejects_malformed_inputs():
    for token in ("", "not-a-token", "v1.only-two", "v1..sig", "v2.abc.def", "a.b.c.d"):
        assert parse_unsubscribe_token(token, _SECRET, now=_NOW) is None


def test_token_rejects_oversized_input():
    huge = "v1." + ("A" * 5000) + ".sig"
    assert parse_unsubscribe_token(huge, _SECRET, now=_NOW) is None


# --- public URL construction and validation ---------------------------------


def test_unsubscribe_url_requires_secret_public_base_and_draft():
    assert build_unsubscribe_url("https://oppleai.com/u", "a@b.example", draft_id=1) == ""
    assert build_unsubscribe_url("", "a@b.example", draft_id=1, secret=_SECRET) == ""
    assert (
        build_unsubscribe_url("http://localhost/u", "a@b.example", draft_id=1, secret=_SECRET)
        == ""
    )
    # No draft to bind to -> no link.
    assert build_unsubscribe_url("https://oppleai.com/u", "a@b.example", secret=_SECRET) == ""
    assert (
        build_unsubscribe_url(
            "mailto:unsubscribe@localhost", "a@b.example", draft_id=1, secret=_SECRET
        )
        == ""
    )


def test_unsubscribe_url_is_signed_and_round_trips():
    url = build_unsubscribe_url(
        "https://oppleai.com/u", "Owner@Acme.Example", draft_id=7, secret=_SECRET, now=_NOW
    )
    assert url.startswith("https://oppleai.com/u/")
    assert "mailto:" not in url
    assert "owner" not in url.lower() and "acme.example" not in url
    token = url.rsplit("/", 1)[1]
    claims = parse_unsubscribe_token(token, _SECRET, now=_NOW)
    assert claims is not None and claims.draft_id == 7
    assert claims.email_digest == unsubscribe_email_digest(_SECRET, "owner@acme.example")


def test_validate_unsubscribe_url_rejects_placeholders():
    assert validate_unsubscribe_url("") is not None
    assert validate_unsubscribe_url("mailto:unsubscribe@localhost") is not None
    assert validate_unsubscribe_url("http://localhost/u") is not None
    assert validate_unsubscribe_url("http://127.0.0.1:8765/u") is not None
    assert validate_unsubscribe_url("ftp://oppleai.com/u") is not None
    assert validate_unsubscribe_url("https://oppleai.com/u") is None


def test_validate_unsubscribe_url_requires_https():
    # The token is a bearer capability; a plaintext HTTP base is rejected even on
    # an otherwise valid public host so the opt-out link is never sent in clear.
    assert validate_unsubscribe_url("http://oppleai.com/u") is not None
    assert validate_unsubscribe_url("http://127.0.0.1:8765/u") is not None
    assert validate_unsubscribe_url("https://oppleai.com/u") is None


def test_validate_unsubscribe_url_rejects_malformed_and_loopback():
    assert validate_unsubscribe_url("https://") is not None  # no host
    assert validate_unsubscribe_url("https://localhost/u") is not None
    assert validate_unsubscribe_url("https://127.0.0.1/u") is not None
    assert validate_unsubscribe_url("https://sub.localhost/u") is not None
    assert validate_unsubscribe_url("mailto:unsubscribe@oppleai.com") is not None


def test_build_unsubscribe_url_rejects_plaintext_http_public_base():
    assert (
        build_unsubscribe_url(
            "http://oppleai.com/u", "a@b.example", draft_id=1, secret=_SECRET
        )
        == ""
    )


def test_compliance_blocks_non_functional_opt_out():
    # The old mailto:localhost fallback must never satisfy the gate.
    problems = check_compliance(
        subject="Hi",
        body="Body with an opt-out: mailto:unsubscribe@localhost",
        sender_email="founder@oppleai.com",
        physical_address="1 Test St, Austin, TX",
        unsubscribe_url="mailto:unsubscribe@localhost",
    )
    assert any("https" in p for p in problems)


def test_compliance_blocks_plaintext_http_opt_out():
    problems = check_compliance(
        subject="Hi",
        body="Body with an opt-out: http://oppleai.com/u/token",
        sender_email="founder@oppleai.com",
        physical_address="1 Test St, Austin, TX",
        unsubscribe_url="http://oppleai.com/u/token",
    )
    assert any("https" in p for p in problems)


# --- opt-out behaviour ------------------------------------------------------


def test_process_unsubscribe_withdraws_permission_and_suppresses():
    store, repository = _store()
    _approved_marketing_draft(store, repository)
    _grant(store)
    assert service.has_marketing_permission(store, "owner@acme.example") is True

    result = service.process_unsubscribe(store, email="owner@acme.example")

    assert result.permission_withdrawn is True
    assert result.already_suppressed is False
    assert service.has_marketing_permission(store, "owner@acme.example") is False
    assert store.is_suppressed("owner@acme.example") is True


def test_process_unsubscribe_without_permission_still_suppresses():
    store, _ = _store()
    result = service.process_unsubscribe(store, email="owner@acme.example")
    assert result.permission_withdrawn is False
    assert store.is_suppressed("owner@acme.example") is True


def test_process_unsubscribe_cancels_approved_draft():
    store, repository = _store()
    draft, campaign = _approved_marketing_draft(store, repository)
    _grant(store)

    service.process_unsubscribe(store, email="owner@acme.example")

    refreshed = store.get_draft(draft.id)
    assert refreshed is not None and refreshed.status is not DraftStatus.APPROVED
    attempts = service.send_campaign(
        store, _settings(), campaign.id, provider=FakeEmailProvider()
    )
    assert all(a.status is not SendStatus.SENT for a in attempts)


def test_suppression_is_enforced_at_send_time():
    store, repository = _store()
    _approved_marketing_draft(store, repository)
    _grant(store)
    # Suppress directly (without cancelling) to prove the send-time gate itself,
    # even if an already-approved draft were still present.
    store.add_suppression("owner@acme.example", reason="unsubscribe")

    provider = FakeEmailProvider()
    attempts = service.send_campaign(store, _settings(), _campaign_id(store), provider=provider)

    assert attempts[0].status is SendStatus.BLOCKED
    assert "suppress" in attempts[0].error.lower()
    assert provider.sent == []


def test_suppressed_recipient_cannot_be_approved():
    store, repository = _store()
    _approved_marketing_draft(store, repository)
    service.process_unsubscribe(store, email="owner@acme.example")

    business_id = _seed(repository, slug="bloom")
    campaign = service.create_campaign(store, name="D")
    draft = service.generate_drafts(
        store, repository, _settings(), campaign.id, [business_id]
    )[0]
    assert draft.id is not None
    service.import_recipient(store, draft.id, "owner@acme.example")

    with pytest.raises(ValueError):
        service.approve_draft(store, _settings(), draft.id)


def test_process_unsubscribe_is_idempotent():
    store, repository = _store()
    _approved_marketing_draft(store, repository)
    _grant(store)

    first = service.process_unsubscribe(store, email="owner@acme.example")
    second = service.process_unsubscribe(store, email="owner@acme.example")

    assert first.already_suppressed is False
    assert second.already_suppressed is True
    assert store.is_suppressed("owner@acme.example") is True
    assert service.has_marketing_permission(store, "owner@acme.example") is False


def test_process_unsubscribe_rejects_invalid_email():
    store, _ = _store()
    with pytest.raises(ValueError):
        service.process_unsubscribe(store, email="not-an-email")


def test_removing_suppression_does_not_restore_permission():
    store, repository = _store()
    _approved_marketing_draft(store, repository)
    _grant(store)
    service.process_unsubscribe(store, email="owner@acme.example")

    store.remove_suppression("owner@acme.example")

    assert store.is_suppressed("owner@acme.example") is False
    assert service.has_marketing_permission(store, "owner@acme.example") is False


def test_reply_does_not_restore_permission():
    store, repository = _store()
    draft, campaign = _approved_marketing_draft(store, repository)
    _grant(store)
    service.send_campaign(store, _settings(), campaign.id, provider=FakeEmailProvider())
    service.process_unsubscribe(store, email="owner@acme.example")

    service.mark_replied(store, draft.id)

    assert service.has_marketing_permission(store, "owner@acme.example") is False


def test_bounce_does_not_restore_permission():
    store, repository = _store()
    draft, campaign = _approved_marketing_draft(store, repository)
    _grant(store)
    service.send_campaign(store, _settings(), campaign.id, provider=FakeEmailProvider())
    service.process_unsubscribe(store, email="owner@acme.example")

    service.mark_bounced(store, draft.id)

    assert service.has_marketing_permission(store, "owner@acme.example") is False


# --- missing/invalid configuration blocks sending ---------------------------


def test_missing_unsubscribe_secret_blocks_marketing_send():
    store, repository = _store()
    _approved_marketing_draft(store, repository)
    _grant(store)
    settings = _settings(outreach_unsubscribe_secret="")
    provider = FakeEmailProvider()

    attempts = service.send_campaign(store, settings, _campaign_id(store), provider=provider)

    assert attempts[0].status is SendStatus.BLOCKED
    assert "unsubscribe" in attempts[0].error.lower()
    assert provider.sent == []


def test_localhost_unsubscribe_base_blocks_marketing_send():
    store, repository = _store()
    _approved_marketing_draft(store, repository)
    _grant(store)
    settings = _settings(outreach_unsubscribe_base_url="http://localhost/unsubscribe")
    provider = FakeEmailProvider()

    attempts = service.send_campaign(store, settings, _campaign_id(store), provider=provider)

    assert attempts[0].status is SendStatus.BLOCKED
    assert "unsubscribe" in attempts[0].error.lower()
    assert provider.sent == []


def test_plaintext_http_unsubscribe_base_blocks_marketing_send():
    # A reachable public host is still insufficient without TLS: an opt-out token
    # sent over HTTP could be observed and replayed, so the send must block.
    store, repository = _store()
    _approved_marketing_draft(store, repository)
    _grant(store)
    settings = _settings(outreach_unsubscribe_base_url="http://oppleai.com/u")
    provider = FakeEmailProvider()

    attempts = service.send_campaign(store, settings, _campaign_id(store), provider=provider)

    assert attempts[0].status is SendStatus.BLOCKED
    assert "unsubscribe" in attempts[0].error.lower()
    assert provider.sent == []


def _campaign_id(store: OutreachStore) -> int:
    campaigns = store.list_campaigns()
    assert campaigns
    assert campaigns[-1].id is not None
    return campaigns[-1].id


def test_compliance_accepts_signed_public_url():
    url = build_unsubscribe_url(
        "https://oppleai.com/u", "owner@acme.example", draft_id=7, secret=_SECRET, now=_NOW
    )
    problems = check_compliance(
        subject="Hi",
        body=f"Body with an opt-out: {url}",
        sender_email="founder@oppleai.com",
        physical_address="1 Test St, Austin, TX",
        unsubscribe_url=url,
    )
    assert problems == []
