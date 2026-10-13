"""API tests for the outreach endpoints (offline provider only)."""

from __future__ import annotations

from tests.dashboard.conftest import Client, json_body, make_signal


def _create_campaign(client: Client, **overrides: object) -> int:
    payload = {"name": "Spring", "goal": "book more", "offer": "automation"}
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

