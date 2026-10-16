"""Tests for the public unsubscribe endpoint (token-authenticated, no session).

The endpoint is the one deliberately unguarded route: the signed, expiring token
*is* the capability, so no cookie or CSRF token is involved. These tests pin the
safety properties -- a GET only confirms (so a link scanner cannot opt anyone
out), the token carries no address and only affects the recipient it was issued
to, and malformed/expired/forged/unknown tokens change nothing.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Iterator

import pytest

from app.config.settings import Settings
from app.dashboard.app import DashboardApp
from app.dashboard.config import DashboardSettings
from app.models import Business, Confidence, Signal, SignalCategory
from app.outreach import service
from app.outreach.models import MessagePurpose
from app.outreach.store import OutreachStore
from app.outreach.tokens import sign_unsubscribe_token
from tests.dashboard.conftest import Client

SECRET = "dashboard-unsubscribe-secret"
EMAIL = "owner@acme.example"
OTHER = "other@acme.example"


def _build_app(engine_settings, tmp_path) -> DashboardApp:
    dashboard = DashboardSettings(
        jobs_db_path=str(tmp_path / "jobs.db"),
        session_ttl_seconds=3600,
    )
    return DashboardApp(engine_settings, dashboard)


def _configured_engine(tmp_path) -> Settings:
    return Settings(
        db_path=str(tmp_path / "engine.db"),
        cache_dir=str(tmp_path / "cache"),
        export_dir=str(tmp_path / "exports"),
        outreach_unsubscribe_secret=SECRET,
    )


def _unconfigured_engine(tmp_path) -> Settings:
    return Settings(
        db_path=str(tmp_path / "engine.db"),
        cache_dir=str(tmp_path / "cache"),
        export_dir=str(tmp_path / "exports"),
    )


@pytest.fixture
def unsub_app(tmp_path) -> Iterator[DashboardApp]:
    app = _build_app(_configured_engine(tmp_path), tmp_path)
    yield app
    app.close()


@pytest.fixture
def unconfigured_app(tmp_path) -> Iterator[DashboardApp]:
    app = _build_app(_unconfigured_engine(tmp_path), tmp_path)
    yield app
    app.close()


def _seed_draft(app: DashboardApp, email: str) -> int:
    """Create a persisted draft with ``email`` as its recipient; return its id."""
    with app.open_engine() as repository:
        store = OutreachStore(repository.db)
        slug = f"t{uuid.uuid4().hex[:8]}"
        business, _ = repository.upsert_business(
            Business(
                name="Acme Spa",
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
        campaign = service.create_campaign(store, name="C")
        draft = service.generate_drafts(
            store, repository, app.engine_settings, campaign.id, [business.id]
        )[0]
        assert draft.id is not None
        service.import_recipient(store, draft.id, email)
        return draft.id


def _grant(app: DashboardApp, email: str) -> None:
    with app.open_engine() as repository:
        store = OutreachStore(repository.db)
        service.record_permission(
            store,
            email=email,
            basis="CONSENT",
            evidence="Signed marketing consent form dated 2026-05-01",
            evidence_source="consent_form",
            recorded_by="operator:alex",
        )


def _token(app: DashboardApp, email: str, *, expires_at: int | None = None) -> str:
    draft_id = _seed_draft(app, email)
    return sign_unsubscribe_token(
        draft_id=draft_id,
        email=email,
        purpose=MessagePurpose.MARKETING,
        secret=SECRET,
        expires_at=expires_at if expires_at is not None else int(time.time()) + 3600,
    )


def _state(app: DashboardApp, email: str) -> tuple[bool, bool]:
    with app.open_engine() as repository:
        store = OutreachStore(repository.db)
        return store.is_suppressed(email), service.has_marketing_permission(store, email)


# --- configuration gate -----------------------------------------------------


def test_unconfigured_endpoint_is_unavailable(unconfigured_app: DashboardApp) -> None:
    client = Client(unconfigured_app)
    assert client.get("/unsubscribe/anything").status == 503
    assert client.post("/unsubscribe/anything").status == 503


# --- confirmation step ------------------------------------------------------


def test_get_only_confirms_and_changes_nothing(unsub_app: DashboardApp) -> None:
    _grant(unsub_app, "owner@acme.example")
    token = _token(unsub_app, "owner@acme.example")
    response = Client(unsub_app).get(f"/unsubscribe/{token}")
    assert response.status == 200
    assert b"unsubscribe" in response.body.lower()
    assert _state(unsub_app, "owner@acme.example") == (False, True)


def test_get_rejects_expired_token(unsub_app: DashboardApp) -> None:
    token = _token(unsub_app, "owner@acme.example", expires_at=int(time.time()) - 10)
    assert Client(unsub_app).get(f"/unsubscribe/{token}").status == 400


def test_get_rejects_malformed_token(unsub_app: DashboardApp) -> None:
    assert Client(unsub_app).get("/unsubscribe/not-a-token").status == 400


# --- applying the opt-out ---------------------------------------------------


def test_post_applies_opt_out(unsub_app: DashboardApp) -> None:
    _grant(unsub_app, "owner@acme.example")
    token = _token(unsub_app, "owner@acme.example")
    response = Client(unsub_app).post(f"/unsubscribe/{token}")
    assert response.status == 200
    assert _state(unsub_app, "owner@acme.example") == (True, False)


def test_post_is_idempotent(unsub_app: DashboardApp) -> None:
    _grant(unsub_app, "owner@acme.example")
    token = _token(unsub_app, "owner@acme.example")
    client = Client(unsub_app)
    assert client.post(f"/unsubscribe/{token}").status == 200
    assert client.post(f"/unsubscribe/{token}").status == 200
    assert _state(unsub_app, "owner@acme.example") == (True, False)


def test_post_without_permission_still_suppresses(unsub_app: DashboardApp) -> None:
    token = _token(unsub_app, "owner@acme.example")
    assert Client(unsub_app).post(f"/unsubscribe/{token}").status == 200
    assert _state(unsub_app, "owner@acme.example") == (True, False)


def test_opt_out_only_affects_the_token_recipient(unsub_app: DashboardApp) -> None:
    _grant(unsub_app, "owner@acme.example")
    _grant(unsub_app, "other@acme.example")
    token = _token(unsub_app, "other@acme.example")
    assert Client(unsub_app).post(f"/unsubscribe/{token}").status == 200
    assert _state(unsub_app, "other@acme.example") == (True, False)
    assert _state(unsub_app, "owner@acme.example") == (False, True)


def test_post_rejects_forged_signature(unsub_app: DashboardApp) -> None:
    _grant(unsub_app, "owner@acme.example")
    forged = sign_unsubscribe_token(
        draft_id=1,
        email="owner@acme.example",
        purpose=MessagePurpose.MARKETING,
        secret="the-wrong-secret",
        expires_at=int(time.time()) + 3600,
    )
    assert Client(unsub_app).post(f"/unsubscribe/{forged}").status == 400
    assert _state(unsub_app, "owner@acme.example") == (False, True)


def test_post_rejects_expired_token(unsub_app: DashboardApp) -> None:
    _grant(unsub_app, "owner@acme.example")
    token = _token(unsub_app, "owner@acme.example", expires_at=int(time.time()) - 10)
    assert Client(unsub_app).post(f"/unsubscribe/{token}").status == 400
    assert _state(unsub_app, "owner@acme.example") == (False, True)


def test_post_rejects_unknown_draft(unsub_app: DashboardApp) -> None:
    _grant(unsub_app, "owner@acme.example")
    token = sign_unsubscribe_token(
        draft_id=999_999,
        email="owner@acme.example",
        purpose=MessagePurpose.MARKETING,
        secret=SECRET,
        expires_at=int(time.time()) + 3600,
    )
    assert Client(unsub_app).post(f"/unsubscribe/{token}").status == 400
    assert _state(unsub_app, "owner@acme.example") == (False, True)


def test_post_rejects_digest_mismatch(unsub_app: DashboardApp) -> None:
    # A well-signed token for one address must not opt out a different draft.
    _grant(unsub_app, "owner@acme.example")
    draft_id = _seed_draft(unsub_app, "other@acme.example")
    token = sign_unsubscribe_token(
        draft_id=draft_id,
        email="someone-else@acme.example",
        purpose=MessagePurpose.MARKETING,
        secret=SECRET,
        expires_at=int(time.time()) + 3600,
    )
    assert Client(unsub_app).post(f"/unsubscribe/{token}").status == 400
    assert _state(unsub_app, "owner@acme.example") == (False, True)
    assert _state(unsub_app, "other@acme.example") == (False, False)


def test_post_rejects_malformed_token(unsub_app: DashboardApp) -> None:
    assert Client(unsub_app).post("/unsubscribe/not-a-token").status == 400


# --- request shape ----------------------------------------------------------


def test_token_carries_no_address(unsub_app: DashboardApp) -> None:
    token = _token(unsub_app, "owner@acme.example")
    assert "owner" not in token
    assert "acme.example" not in token


def test_unknown_method_is_not_allowed(unsub_app: DashboardApp) -> None:
    response = Client(unsub_app).request("PUT", "/unsubscribe/anything")
    assert response.status == 405


def test_endpoint_never_redirects(unsub_app: DashboardApp) -> None:
    client = Client(unsub_app)
    for method in ("GET", "POST"):
        response = client.request(method, "/unsubscribe/not-a-token")
        assert not (300 <= response.status < 400)


def test_confirmation_page_is_not_cacheable(unsub_app: DashboardApp) -> None:
    token = _token(unsub_app, "owner@acme.example")
    response = Client(unsub_app).get(f"/unsubscribe/{token}")
    assert response.headers.get("Cache-Control") == "no-store"
