"""API tests for the sales-drafting endpoint and its analysis payload.

Offline only: the sales endpoint uses the deterministic template path (AI is
disabled by default), and nothing here approves a send or touches the network.
"""

from __future__ import annotations

from typing import Any

from app.models import Confidence, Contact, EmailStatus
from tests.dashboard.conftest import Client, json_body, make_signal


def _create_campaign(client: Client) -> int:
    response = client.post(
        "/api/outreach/campaigns",
        {"name": "Sales", "goal": "win clients", "offer": "booking automation"},
    )
    assert response.status == 201
    return int(json_body(response)["id"])


def _add_contact(app, business_id: int, **overrides: Any) -> None:
    base: dict[str, Any] = {
        "business_id": business_id,
        "full_name": "Jane Roe",
        "title": "Owner",
        "role_tier": 1,
        "email": "jane@acme.example",
        "email_status": EmailStatus.VERIFIED,
        "confidence": Confidence.VERIFIED,
        "provider": "website",
        "source_url": "https://acme.example/team",
        "evidence": "Jane Roe, Owner | email observed: jane@acme.example",
    }
    base.update(overrides)
    with app.open_engine() as repository:
        repository.upsert_contact(Contact(**base))


def test_sales_drafts_endpoint_returns_analysis(client: Client, app, seed) -> None:
    business_id = seed(signals=[make_signal("call_to_book")])
    _add_contact(app, business_id)
    campaign_id = _create_campaign(client)

    response = client.post(
        f"/api/outreach/campaigns/{campaign_id}/sales-drafts",
        {"business_ids": [business_id]},
    )
    assert response.status == 200
    drafts = json_body(response)["drafts"]
    assert len(drafts) == 1
    draft = drafts[0]

    assert draft["status"] == "DRAFT"
    assert draft["recipient_email"] == "jane@acme.example"
    assert draft["recipient_source"] == "contact_discovery"

    analysis = draft["analysis"]
    assert analysis["evidence_keys"] == ["call_to_book"]
    assert "call_to_book" in analysis["evidence_text"]
    assert analysis["states"]["observation"] == "OBSERVED"
    assert analysis["recipient"]["name"] == "Jane Roe"
    assert analysis["recipient"]["email_status"] == "VERIFIED"
    assert analysis["principles"]  # each carries a rationale
    for principle in analysis["principles"]:
        assert principle["rationale"]
    # No scarcity without a documented limitation.
    assert "scarcity" not in [p["key"] for p in analysis["principles"]]
    assert analysis["analysis_confidence"]
    assert analysis["contact_confidence"]


def test_sales_drafts_endpoint_requires_csrf(client: Client, seed) -> None:
    business_id = seed(signals=[make_signal("call_to_book")])
    campaign_id = _create_campaign(client)
    response = client.post(
        f"/api/outreach/campaigns/{campaign_id}/sales-drafts",
        {"business_ids": [business_id]},
        use_csrf=False,
    )
    assert response.status == 403


def test_sales_drafts_endpoint_rejects_empty_list(client: Client) -> None:
    campaign_id = _create_campaign(client)
    response = client.post(
        f"/api/outreach/campaigns/{campaign_id}/sales-drafts",
        {"business_ids": []},
    )
    assert response.status == 400


def test_sales_drafts_endpoint_unknown_campaign(client: Client) -> None:
    response = client.post(
        "/api/outreach/campaigns/99999/sales-drafts", {"business_ids": [1]}
    )
    assert response.status == 404


def test_recipient_change_via_api_invalidates_approval(
    client: Client, app, seed
) -> None:
    business_id = seed(signals=[make_signal("call_to_book")])
    _add_contact(app, business_id)
    campaign_id = _create_campaign(client)
    draft = json_body(
        client.post(
            f"/api/outreach/campaigns/{campaign_id}/sales-drafts",
            {"business_ids": [business_id]},
        )
    )["drafts"][0]
    draft_id = draft["id"]

    approved = client.post(f"/api/outreach/drafts/{draft_id}/approve", {})
    assert approved.status == 200
    assert json_body(approved)["status"] == "APPROVED"

    # Changing the recipient invalidates the approval: bound to the recipient.
    changed = client.post(
        f"/api/outreach/drafts/{draft_id}/recipient",
        {"email": "different@acme.example", "source": "manual"},
    )
    assert changed.status == 200
    assert json_body(changed)["status"] == "DRAFT"
