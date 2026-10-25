"""Dashboard contact-discovery API: endpoints, authz, CSRF, detail payload.

The job handler runs through the real (fake-provider) service where needed;
job submission itself is network-free.
"""

from __future__ import annotations

import time

from app.contacts.base import ContactDiscoveryResult
from app.models import Confidence, Contact, EmailStatus

from .conftest import json_body


def _wait_job(app, job_id, timeout: float = 5.0):  # noqa: ANN001
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = app.job_store.get(job_id)
        if job is not None and job.status.terminal:
            return job
        time.sleep(0.02)
    raise AssertionError(f"job {job_id} did not finish: {app.job_store.get(job_id)}")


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
        "evidence": "Jane Roe, Owner",
    }
    base.update(overrides)
    return Contact(**base)


# --- endpoints -------------------------------------------------------------


def test_bulk_contacts_submits_job(client, seed) -> None:
    seed()
    response = client.post("/api/contacts", {"scope": "all"})
    assert response.status == 202
    assert json_body(response)["job"]["type"] == "contacts"


def test_bulk_contacts_scope_ids_requires_ids(client) -> None:
    assert client.post("/api/contacts", {"scope": "ids"}).status == 400


def test_bulk_contacts_scope_invalid(client) -> None:
    assert client.post("/api/contacts", {"scope": "bogus"}).status == 400


def test_bulk_contacts_forwards_force_flag(client, seed) -> None:
    seed()
    response = client.post("/api/contacts", {"scope": "all", "force": True})
    assert json_body(response)["job"]["params"]["force"] is True


def test_single_recheck_submits_forced_job(client, seed) -> None:
    business_id = seed()
    response = client.post(f"/api/businesses/{business_id}/contacts", {})
    assert response.status == 202
    params = json_body(response)["job"]["params"]
    assert params["scope"] == "ids"
    assert params["business_ids"] == [business_id]
    # A manual recheck forces a fresh search by default.
    assert params["force"] is True


def test_single_recheck_can_opt_out_of_forcing(client, seed) -> None:
    business_id = seed()
    response = client.post(
        f"/api/businesses/{business_id}/contacts", {"force": False}
    )
    assert json_body(response)["job"]["params"]["force"] is False


def test_single_recheck_missing_business(client) -> None:
    assert client.post("/api/businesses/999999/contacts", {}).status == 404


def test_single_recheck_invalid_id(client) -> None:
    assert client.post("/api/businesses/not-an-int/contacts", {}).status == 400


# --- authz / CSRF ----------------------------------------------------------


def test_contacts_write_requires_csrf(client, seed) -> None:
    business_id = seed()
    missing = client.request(
        "POST", f"/api/businesses/{business_id}/contacts", use_csrf=False
    )
    assert missing.status == 403
    missing_bulk = client.request("POST", "/api/contacts", use_csrf=False)
    assert missing_bulk.status == 403


def test_contacts_write_rejects_cross_origin(client, seed) -> None:
    business_id = seed()
    response = client.request(
        "POST",
        f"/api/businesses/{business_id}/contacts",
        headers={"Origin": "https://evil.example"},
    )
    assert response.status == 403


def test_contacts_endpoints_require_a_session(app) -> None:
    from .conftest import Client

    anonymous = Client(app)
    assert anonymous.post("/api/contacts", {"scope": "all"}).status in (401, 403)


# --- detail payload --------------------------------------------------------


def test_business_detail_includes_contacts_and_summary(client, seed, app) -> None:
    business_id = seed()
    with app.open_engine() as repository:
        repository.upsert_contact(
            _contact(business_id=business_id, checked_at="2026-01-01T00:00:00+00:00")
        )
    payload = json_body(client.get(f"/api/businesses/{business_id}"))
    assert payload["contact_summary"]["status"] == "Found"
    assert payload["contact_summary"]["verified"] == 1
    assert len(payload["contacts"]) == 1
    row = payload["contacts"][0]
    assert row["full_name"] == "Jane Roe"
    assert row["email_status"] == "VERIFIED"
    assert row["provider"] == "website"
    assert row["source_url"] == "https://acme.example/team"


def test_business_detail_without_contacts_is_pending(client, seed) -> None:
    business_id = seed()
    payload = json_body(client.get(f"/api/businesses/{business_id}"))
    assert payload["contact_summary"]["status"] == "Pending"
    assert payload["contacts"] == []


# --- job handler -----------------------------------------------------------


def test_contacts_job_runs_and_tallies(app, client, seed, monkeypatch) -> None:
    business_id = seed()

    class FakeProvider:
        name = "website"

        def discover(self, business, *, force=False):  # noqa: ANN001, ARG002
            return ContactDiscoveryResult(
                provider="website",
                contacts=(_contact(business_id=business.id),),
                pages_fetched=1,
                reason="ok",
            )

    def fake_build(settings, notes):  # noqa: ANN001, ARG001
        return [FakeProvider()]

    monkeypatch.setattr("app.contacts.service._build_providers", fake_build)
    response = client.post("/api/contacts", {"scope": "ids", "business_ids": [business_id]})
    job_id = json_body(response)["job"]["id"]
    job = _wait_job(app, job_id)
    assert job.status.value == "succeeded"
    assert job.result["ok"] == 1
    assert job.result["contacts"] == 1
    assert job.result["emails"] == 1
