"""API tests for the outreach permission (consent) endpoints.

Recording a permission is how an operator proves marketing consent before a
send is allowed. These endpoints are backend-only; no SPA changes are required.
Everything runs offline against the fake provider.
"""

from __future__ import annotations

from tests.dashboard.conftest import Client, json_body

_GOOD = {
    "email": "owner@acme.example",
    "purpose": "MARKETING",
    "basis": "CONSENT",
    "evidence": "Signed marketing consent form dated 2026-05-01",
    "evidence_source": "consent_form",
    "recorded_by": "operator:alex",
}


def _create(client: Client, **overrides: object):
    payload: dict[str, object] = dict(_GOOD)
    payload.update(overrides)
    return client.post("/api/outreach/permissions", payload)


def test_create_list_and_withdraw_permission(client: Client) -> None:
    created = _create(client)
    assert created.status == 201
    record = json_body(created)["permission"]
    assert record["email"] == "owner@acme.example"
    assert record["purpose"] == "MARKETING"
    assert record["status"] == "ACTIVE"

    listed = json_body(client.get("/api/outreach/permissions"))
    emails = [p["email"] for p in listed["permissions"]]
    assert "owner@acme.example" in emails

    withdrawn = client.request(
        "DELETE", "/api/outreach/permissions?email=owner@acme.example&purpose=MARKETING"
    )
    assert withdrawn.status == 200
    assert json_body(withdrawn)["permission"]["status"] == "WITHDRAWN"


def test_create_permission_rejects_weak_evidence(client: Client) -> None:
    response = _create(client, evidence="hi")
    assert response.status == 400


def test_create_permission_rejects_unknown_basis(client: Client) -> None:
    response = _create(client, basis="PUBLIC_EMAIL")
    assert response.status == 400


def test_create_permission_requires_csrf(client: Client) -> None:
    response = client.post("/api/outreach/permissions", dict(_GOOD), use_csrf=False)
    assert response.status == 403


def test_withdraw_unknown_permission_is_404(client: Client) -> None:
    response = client.request(
        "DELETE", "/api/outreach/permissions?email=nobody@acme.example"
    )
    assert response.status == 404


def test_withdraw_permission_requires_csrf(client: Client) -> None:
    created = _create(client)
    assert created.status == 201

    rejected = client.request(
        "DELETE", "/api/outreach/permissions?email=owner@acme.example", use_csrf=False
    )
    assert rejected.status == 403

    # The rejected request must not have withdrawn the permission.
    listed = json_body(client.get("/api/outreach/permissions"))
    record = next(
        p for p in listed["permissions"] if p["email"] == "owner@acme.example"
    )
    assert record["status"] == "ACTIVE"


def test_config_exposes_require_permission(client: Client) -> None:
    payload = json_body(client.get("/api/outreach/config"))
    assert payload["require_permission"] is True
