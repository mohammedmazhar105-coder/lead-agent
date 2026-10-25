"""API tests for the outreach endpoints (offline provider only)."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest

from app.config.settings import Settings
from app.dashboard.app import DashboardApp
from app.dashboard.config import DashboardSettings
from app.models import Business, Signal
from tests.dashboard.conftest import Client, json_body, make_signal


def _create_campaign(client: Client, **overrides: object) -> int:
    payload: dict[str, object] = {
        "name": "Spring",
        "goal": "book more",
        "offer": "automation",
    }
    payload.update(overrides)
    response = client.post("/api/outreach/campaigns", payload)
    assert response.status == 201
    return int(json_body(response)["id"])


def test_create_and_list_campaigns(client: Client) -> None:
    campaign_id = _create_campaign(client)
    listed = json_body(client.get("/api/outreach/campaigns"))
    ids = [c["id"] for c in listed["campaigns"]]
    assert campaign_id in ids
    assert listed["campaigns"][0]["status"] == "DRAFT"


def test_create_campaign_requires_name(client: Client) -> None:
    response = client.post("/api/outreach/campaigns", {"goal": "x"})
    assert response.status == 400


def test_create_campaign_requires_csrf(client: Client) -> None:
    response = client.post(
        "/api/outreach/campaigns", {"name": "x"}, use_csrf=False
    )
    assert response.status == 403


def test_generate_drafts_and_review(client: Client, seed) -> None:
    business_id = seed(signals=[make_signal("call_to_book")])
    campaign_id = _create_campaign(client)

    generated = client.post(
        f"/api/outreach/campaigns/{campaign_id}/drafts",
        {"business_ids": [business_id]},
    )
    assert generated.status == 200
    drafts = json_body(generated)["drafts"]
    assert len(drafts) == 1
    draft = drafts[0]
    assert draft["status"] == "DRAFT"
    assert draft["validation"] == []
    assert "Acme Spa" in draft["subject"]

    detail = json_body(client.get(f"/api/outreach/campaigns/{campaign_id}"))
    assert len(detail["drafts"]) == 1

    draft_id = draft["id"]
    preview = None
    fetched = json_body(client.get(f"/api/outreach/drafts/{draft_id}"))
    assert fetched["preview"] is None  # no recipient yet

    with_recipient = client.post(
        f"/api/outreach/drafts/{draft_id}/recipient",
        {"email": "owner@acme.example", "source": "manual"},
    )
    assert with_recipient.status == 200
    preview = json_body(client.get(f"/api/outreach/drafts/{draft_id}"))["preview"]
    assert preview is not None
    assert "unsubscribe" in preview["body"].lower()

    approved = client.post(f"/api/outreach/drafts/{draft_id}/approve", {})
    assert approved.status == 200
    assert json_body(approved)["status"] == "APPROVED"


def test_generate_drafts_rejects_empty_list(client: Client) -> None:
    campaign_id = _create_campaign(client)
    response = client.post(
        f"/api/outreach/campaigns/{campaign_id}/drafts", {"business_ids": []}
    )
    assert response.status == 400


def test_set_recipient_rejects_invalid_email(client: Client, seed) -> None:
    business_id = seed(signals=[make_signal("call_to_book")])
    campaign_id = _create_campaign(client)
    draft = json_body(
        client.post(
            f"/api/outreach/campaigns/{campaign_id}/drafts",
            {"business_ids": [business_id]},
        )
    )["drafts"][0]
    response = client.post(
        f"/api/outreach/drafts/{draft['id']}/recipient", {"email": "nope"}
    )
    assert response.status == 400


def test_send_requires_approval_then_blocks_when_disabled(
    client: Client, seed
) -> None:
    business_id = seed(signals=[make_signal("call_to_book")])
    campaign_id = _create_campaign(client)
    draft = json_body(
        client.post(
            f"/api/outreach/campaigns/{campaign_id}/drafts",
            {"business_ids": [business_id]},
        )
    )["drafts"][0]
    client.post(
        f"/api/outreach/drafts/{draft['id']}/recipient",
        {"email": "owner@acme.example"},
    )
    client.post(f"/api/outreach/drafts/{draft['id']}/approve", {})

    unapproved = client.post(f"/api/outreach/campaigns/{campaign_id}/send", {})
    assert unapproved.status == 409

    client.post(f"/api/outreach/campaigns/{campaign_id}/approve", {})
    blocked = client.post(f"/api/outreach/campaigns/{campaign_id}/send", {})
    assert blocked.status == 200
    attempts = json_body(blocked)["attempts"]
    assert attempts[0]["status"] == "BLOCKED"
    assert "disabled" in attempts[0]["error"]


def test_reject_draft(client: Client, seed) -> None:
    business_id = seed(signals=[make_signal("call_to_book")])
    campaign_id = _create_campaign(client)
    draft = json_body(
        client.post(
            f"/api/outreach/campaigns/{campaign_id}/drafts",
            {"business_ids": [business_id]},
        )
    )["drafts"][0]
    rejected = client.post(
        f"/api/outreach/drafts/{draft['id']}/reject", {"reason": "tone"}
    )
    assert rejected.status == 200
    assert json_body(rejected)["status"] == "REJECTED"


def test_suppression_lifecycle(client: Client) -> None:
    added = client.post(
        "/api/outreach/suppression",
        {"email": "Owner@Acme.Example", "reason": "opt_out"},
    )
    assert added.status == 201
    listed = json_body(client.get("/api/outreach/suppression"))
    assert any(entry["email"] == "owner@acme.example" for entry in listed["suppression"])

    removed = client.request(
        "DELETE", "/api/outreach/suppression?email=owner@acme.example"
    )
    assert removed.status == 204
    assert json_body(client.get("/api/outreach/suppression"))["suppression"] == []


def test_unknown_draft_returns_404(client: Client) -> None:
    assert client.get("/api/outreach/drafts/999").status == 404


def test_config_endpoint_reports_sending_disabled(client: Client) -> None:
    payload = json_body(client.get("/api/outreach/config"))
    assert payload["sending_enabled"] is False
    assert payload["provider"] == "fake"
    assert "physical_address_configured" in payload
    assert "smtp_password" not in payload


def test_draft_payload_includes_business_name(client: Client, seed) -> None:
    business_id = seed(signals=[make_signal("call_to_book")], name="Bright Smile Dental")
    campaign_id = _create_campaign(client)
    draft = json_body(
        client.post(
            f"/api/outreach/campaigns/{campaign_id}/drafts",
            {"business_ids": [business_id]},
        )
    )["drafts"][0]
    assert draft["business_name"] == "Bright Smile Dental"
    fetched = json_body(client.get(f"/api/outreach/drafts/{draft['id']}"))
    assert fetched["business_name"] == "Bright Smile Dental"


def _generate_draft(client: Client, seed, *, signals=None, name="Acme Spa") -> tuple[int, dict]:
    business_id = seed(signals=signals or [make_signal("call_to_book")], name=name)
    campaign_id = _create_campaign(client)
    draft = json_body(
        client.post(
            f"/api/outreach/campaigns/{campaign_id}/drafts",
            {"business_ids": [business_id]},
        )
    )["drafts"][0]
    return campaign_id, draft


def test_edit_draft_endpoint(client: Client, seed) -> None:
    campaign_id, draft = _generate_draft(client, seed)
    client.post(
        f"/api/outreach/drafts/{draft['id']}/recipient", {"email": "owner@acme.example"}
    )
    client.post(f"/api/outreach/drafts/{draft['id']}/approve", {})

    edited = client.post(
        f"/api/outreach/drafts/{draft['id']}/edit",
        {"subject": "A sharper subject", "body": "Hello, " + "x" * 200},
    )
    assert edited.status == 200
    payload = json_body(edited)
    assert payload["subject"] == "A sharper subject"
    assert payload["status"] == "DRAFT"


def test_regenerate_draft_endpoint(client: Client, seed) -> None:
    campaign_id, draft = _generate_draft(client, seed)
    regenerated = client.post(f"/api/outreach/drafts/{draft['id']}/regenerate", {})
    assert regenerated.status == 200
    assert json_body(regenerated)["id"] == draft["id"]


def test_bulk_review_endpoint(client: Client, seed) -> None:
    campaign_id, first = _generate_draft(client, seed, name="Acme Spa")
    second_business = seed(signals=[make_signal("manual_booking_language")], name="Bloom Spa")
    second = json_body(
        client.post(
            f"/api/outreach/campaigns/{campaign_id}/drafts",
            {"business_ids": [second_business]},
        )
    )["drafts"][0]
    for d in (first, second):
        client.post(
            f"/api/outreach/drafts/{d['id']}/recipient",
            {"email": f"owner{d['id']}@acme.example"},
        )

    response = client.post(
        "/api/outreach/drafts/bulk",
        {"action": "approve", "draft_ids": [first["id"], 999]},
    )
    assert response.status == 200
    results = {r["id"]: r for r in json_body(response)["results"]}
    assert results[first["id"]]["ok"] is True
    assert results[999]["ok"] is False

    bad_action = client.post(
        "/api/outreach/drafts/bulk", {"action": "send", "draft_ids": [first["id"]]}
    )
    assert bad_action.status == 400


def test_campaign_status_and_queue_endpoints(client: Client, seed) -> None:
    campaign_id, draft = _generate_draft(client, seed)
    client.post(f"/api/outreach/campaigns/{campaign_id}/approve", {})

    invalid = client.post(
        f"/api/outreach/campaigns/{campaign_id}/status", {"status": "NOPE"}
    )
    assert invalid.status == 400

    paused = client.post(
        f"/api/outreach/campaigns/{campaign_id}/status", {"status": "PAUSED"}
    )
    assert paused.status == 200
    assert json_body(paused)["status"] == "PAUSED"

    resumed = client.post(
        f"/api/outreach/campaigns/{campaign_id}/status", {"status": "ACTIVE"}
    )
    assert json_body(resumed)["status"] == "ACTIVE"

    queued = client.post(f"/api/outreach/campaigns/{campaign_id}/queue", {})
    assert queued.status == 200
    assert json_body(queued)["queued"] >= 0


def test_mark_replied_and_bounced_endpoints(client: Client, seed) -> None:
    campaign_id, draft = _generate_draft(client, seed)
    client.post(
        f"/api/outreach/drafts/{draft['id']}/recipient", {"email": "owner@acme.example"}
    )
    client.post(f"/api/outreach/drafts/{draft['id']}/approve", {})

    replied = client.post(
        f"/api/outreach/drafts/{draft['id']}/reply", {"note": "asked for pricing"}
    )
    assert replied.status == 200
    assert json_body(replied)["status"] == "REPLIED"

    suppressed = json_body(client.get("/api/outreach/suppression"))
    assert any(e["email"] == "owner@acme.example" for e in suppressed["suppression"])

    again = client.post(f"/api/outreach/drafts/{draft['id']}/bounce", {})
    assert again.status == 409


def test_config_reports_new_safety_settings(client: Client) -> None:
    payload = json_body(client.get("/api/outreach/config"))
    assert "hourly_limit" in payload
    assert "quiet_hours" in payload and "timezone" in payload["quiet_hours"]
    assert "min_send_interval_seconds" in payload


@pytest.fixture
def sending_env(tmp_path) -> Iterator[tuple[DashboardApp, Client]]:
    """A dashboard whose outreach sending is enabled against the fake provider."""
    engine = Settings(
        db_path=str(tmp_path / "engine.db"),
        cache_dir=str(tmp_path / "cache"),
        export_dir=str(tmp_path / "exports"),
        outreach_sending_enabled=True,
        outreach_provider="fake",
        outreach_sender_name="Alex",
        outreach_sender_email="founder@oppleai.com",
        outreach_physical_address="1 Test St, Austin, TX",
        outreach_unsubscribe_base_url="https://oppleai.com/u",
        outreach_unsubscribe_secret="test-unsubscribe-secret",
        outreach_daily_limit=50,
        outreach_send_max_retries=0,
    )
    dashboard = DashboardSettings(
        jobs_db_path=str(tmp_path / "jobs.db"),
        session_ttl_seconds=3600,
        wal=True,
    )
    instance = DashboardApp(engine, dashboard)
    try:
        yield instance, Client(instance).session()
    finally:
        instance.close()


def _seed_sending(app: DashboardApp, signals: list[Signal] | None = None) -> int:
    with app.open_engine() as repository:
        business, _ = repository.upsert_business(
            Business(
                name="Acme Spa",
                website="https://acme.example",
                domain="acme.example",
                city="Austin",
                region="",
                country="US",
                category="med spa",
                source="test",
            )
        )
        assert business.id is not None
        for signal in signals or []:
            repository.add_signal(replace(signal, business_id=business.id))
        return business.id


def _sent_draft(app: DashboardApp, client: Client) -> tuple[int, dict[str, Any]]:
    business_id = _seed_sending(app, [make_signal("call_to_book")])
    campaign_id = _create_campaign(client)
    draft = json_body(
        client.post(
            f"/api/outreach/campaigns/{campaign_id}/drafts",
            {"business_ids": [business_id]},
        )
    )["drafts"][0]
    client.post(
        f"/api/outreach/drafts/{draft['id']}/recipient",
        {"email": "owner@acme.example"},
    )
    client.post(f"/api/outreach/drafts/{draft['id']}/approve", {})
    client.post(f"/api/outreach/campaigns/{campaign_id}/approve", {})
    client.post(
        "/api/outreach/permissions",
        {
            "email": "owner@acme.example",
            "purpose": "MARKETING",
            "basis": "CONSENT",
            "evidence": "Signed marketing consent form dated 2026-05-01",
            "evidence_source": "consent_form",
            "recorded_by": "operator:alex",
        },
    )
    sent = client.post(f"/api/outreach/campaigns/{campaign_id}/send", {})
    assert json_body(sent)["attempts"][0]["status"] == "SENT"
    return campaign_id, draft


def test_followup_requires_sent_parent(sending_env) -> None:
    app, client = sending_env
    business_id = _seed_sending(app, [make_signal("call_to_book")])
    campaign_id = _create_campaign(client)
    draft = json_body(
        client.post(
            f"/api/outreach/campaigns/{campaign_id}/drafts",
            {"business_ids": [business_id]},
        )
    )["drafts"][0]
    response = client.post(f"/api/outreach/drafts/{draft['id']}/followups", {})
    assert response.status == 409
    assert "sent" in json_body(response)["error"]["message"].lower()


def test_schedule_and_cancel_followup_endpoints(sending_env) -> None:
    app, client = sending_env
    campaign_id, parent = _sent_draft(app, client)

    scheduled = client.post(f"/api/outreach/drafts/{parent['id']}/followups", {})
    assert scheduled.status == 201
    payload = json_body(scheduled)
    assert payload["scheduled"] is True
    followup = payload["draft"]
    assert followup["step"] == 1
    assert followup["status"] == "DRAFT"
    assert followup["follow_up_of"] == parent["id"]
    assert followup["due_at"]
    assert followup["subject"].startswith("Re: ")

    # Idempotent: scheduling again returns the same draft, not a new one.
    again = json_body(
        client.post(f"/api/outreach/drafts/{parent['id']}/followups", {})
    )["draft"]
    assert again["id"] == followup["id"]

    by_campaign = json_body(
        client.post(f"/api/outreach/campaigns/{campaign_id}/followups", {})
    )
    assert [d["id"] for d in by_campaign["drafts"]] == [followup["id"]]

    cancelled = json_body(
        client.post(f"/api/outreach/drafts/{parent['id']}/followups/cancel", {})
    )
    assert [d["id"] for d in cancelled["cancelled"]] == [followup["id"]]
    assert cancelled["cancelled"][0]["status"] == "REJECTED"


def test_followup_endpoints_404_on_unknown_ids(sending_env) -> None:
    _, client = sending_env
    assert client.post("/api/outreach/drafts/999/followups", {}).status == 404
    assert client.post("/api/outreach/campaigns/999/followups", {}).status == 404
    assert client.post("/api/outreach/drafts/999/followups/cancel", {}).status == 404


def test_config_endpoint_reports_followups(client: Client) -> None:
    payload = json_body(client.get("/api/outreach/config"))
    assert "followups" in payload
    assert payload["followups"]["enabled"] is True
    assert payload["followups"]["delay_days"] >= 1
    assert payload["followups"]["max_steps"] >= 1


def test_sending_does_not_create_an_outcome(sending_env) -> None:
    app, client = sending_env
    _, draft = _sent_draft(app, client)
    fetched = json_body(client.get(f"/api/outreach/drafts/{draft['id']}"))
    assert fetched["status"] == "SENT"
    assert fetched["outcome"] is None


def test_outcome_endpoints_require_evidence_and_enforce_order(sending_env) -> None:
    app, client = sending_env
    campaign_id, draft = _sent_draft(app, client)
    url = f"/api/outreach/drafts/{draft['id']}/outcome"

    missing_evidence = client.post(url, {"stage": "BOOKED"})
    assert missing_evidence.status == 409
    assert "evidence" in json_body(missing_evidence)["error"]["message"].lower()

    booked = client.post(
        url,
        {
            "stage": "BOOKED",
            "evidence": "Calendly confirmation 2026-10-25",
            "evidence_source": "manual:calendly",
            "notes": "Demo booked for 2026-10-30",
            "recorded_by": "operator:alex",
        },
    )
    assert booked.status == 201
    booked_payload = json_body(booked)
    assert booked_payload["stage"] == "BOOKED"
    assert booked_payload["booked"] is True
    assert booked_payload["attendance"] == "UNKNOWN"
    assert booked_payload["conversion"] == "UNKNOWN"

    conversion_too_early = client.post(url, {"stage": "CONVERTED"})
    assert conversion_too_early.status == 409
    assert "attended" in json_body(conversion_too_early)["error"]["message"].lower()

    attended = client.post(url, {"stage": "ATTENDED", "notes": "Joined the demo"})
    assert attended.status == 201
    assert json_body(attended)["stage"] == "ATTENDED"

    converted = client.post(
        url,
        {"stage": "CONVERTED", "notes": "Signed the starter plan"},
    )
    assert converted.status == 201
    assert json_body(converted)["stage"] == "CONVERTED"
    assert json_body(converted)["conversion"] == "CONVERTED"

    detail = json_body(client.get(f"/api/outreach/drafts/{draft['id']}"))
    assert detail["outcome"]["stage"] == "CONVERTED"

    listed = json_body(client.get(f"/api/outreach/campaigns/{campaign_id}/outcomes"))
    assert [row["draft_id"] for row in listed["outcomes"]] == [draft["id"]]


def test_outcome_endpoint_validates_stage_and_unknown_draft(sending_env) -> None:
    app, client = sending_env
    _, draft = _sent_draft(app, client)
    url = f"/api/outreach/drafts/{draft['id']}/outcome"

    unknown_stage = client.post(url, {"stage": "MAYBE"})
    assert unknown_stage.status == 400

    missing_draft = client.post(
        "/api/outreach/drafts/9999/outcome",
        {"stage": "BOOKED", "evidence": "x"},
    )
    assert missing_draft.status == 404

