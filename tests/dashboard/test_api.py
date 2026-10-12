from __future__ import annotations

import json

from app.dashboard.app import DashboardApp
from app.dashboard.config import DashboardSettings

from .conftest import Client, json_body

# --- session / auth (no password, loopback) --------------------------------


def test_session_grants_csrf(client):
    response = client.get("/api/auth/session")
    payload = json_body(response)
    assert payload["authenticated"] is True
    assert payload["csrf_token"]
    assert client.cookie


def test_health_endpoint(client):
    payload = json_body(client.get("/api/health"))
    assert payload["status"] == "ok"
    assert "counts" in payload["engine"]
    assert payload["fetch_policy"]["respect_robots"] is True


def test_overview_endpoint(client, seed):
    seed(score=True)
    payload = json_body(client.get("/api/overview"))
    assert payload["counts"]["businesses"] == 1
    assert "classification" in payload


def test_businesses_endpoint(client, seed):
    seed(name="Acme", category="med spa")
    payload = json_body(client.get("/api/businesses?page=1&page_size=10"))
    assert payload["total"] == 1
    assert payload["items"][0]["name"] == "Acme"


def test_business_detail_endpoint_and_errors(client, seed):
    business_id = seed(score=True)
    ok = json_body(client.get(f"/api/businesses/{business_id}"))
    assert ok["business"]["name"] == "Acme Spa"
    assert client.get("/api/businesses/999999").status == 404
    assert client.get("/api/businesses/not-an-int").status == 400


def test_config_endpoint(client):
    payload = json_body(client.get("/api/config"))
    assert any(b["classification"] == "HOT" for b in payload["scoring"]["bands"])
    assert isinstance(payload["packages"]["packages"], list)


def test_ai_status_endpoint(client):
    payload = json_body(client.get("/api/ai/status"))
    assert payload["enabled"] is False


def test_providers_endpoint(client):
    payload = json_body(client.get("/api/providers"))
    assert payload["providers"] == ["overpass", "fixture"]


def test_method_not_allowed(client):
    response = client.request("DELETE", "/api/health")
    assert response.status == 405
    assert "GET" in response.headers["Allow"]


def test_static_shell_and_unknown_api(client):
    shell = client.get("/")
    assert shell.status == 200
    assert b"Lead Agent" in shell.body
    assert client.get("/api/does-not-exist").status == 404


# --- CSRF ------------------------------------------------------------------


def test_csrf_required_for_writes(client, seed):
    business_id = seed()
    missing = client.request(
        "POST", f"/api/businesses/{business_id}/score", use_csrf=False
    )
    assert missing.status == 403


def test_csrf_wrong_origin_rejected(client, seed):
    business_id = seed()
    response = client.request(
        "POST",
        f"/api/businesses/{business_id}/score",
        headers={"Origin": "http://evil.example"},
    )
    assert response.status == 403


def test_csrf_same_origin_accepted(client, seed):
    business_id = seed()
    response = client.request(
        "POST",
        f"/api/businesses/{business_id}/score",
        headers={"Origin": "http://127.0.0.1:8765", "Host": "127.0.0.1:8765"},
    )
    assert response.status == 200


# --- actions ---------------------------------------------------------------


def test_score_one_synchronous(client, seed):
    business_id = seed()
    response = client.post(f"/api/businesses/{business_id}/score", {})
    assert response.status == 200
    assert "total" in json_body(response)


def test_score_one_missing_business(client):
    assert client.post("/api/businesses/999999/score", {}).status == 404


def test_analyze_one_rule_synchronous(client, seed):
    business_id = seed(score=True)
    response = client.post(f"/api/businesses/{business_id}/analyze", {"use_ai": False})
    assert response.status == 200
    assert "recommended_package" in json_body(response)


def test_analyze_one_ai_submits_job(client, seed):
    business_id = seed(score=True)
    response = client.post(f"/api/businesses/{business_id}/analyze", {"use_ai": True})
    assert response.status == 202
    assert json_body(response)["job"]["type"] == "analyze"


def test_bulk_score_submits_job(client, seed):
    seed()
    response = client.post("/api/score", {"scope": "all"})
    assert response.status == 202


def test_bulk_research_submits_job(client, seed):
    seed()
    assert client.post("/api/research", {"scope": "all"}).status == 202


def test_bulk_analyze_submits_job(client, seed):
    seed()
    assert client.post("/api/analyze", {"scope": "all"}).status == 202


def test_bulk_scope_ids_requires_ids(client):
    assert client.post("/api/score", {"scope": "ids"}).status == 400


def test_bulk_scope_invalid(client):
    assert client.post("/api/score", {"scope": "bogus"}).status == 400


def test_discovery_requires_country(client):
    assert client.post("/api/discovery", {"region": "CA"}).status == 400


def test_discovery_submits_job(client, tmp_path):
    fixture = tmp_path / "f.json"
    fixture.write_text(
        json.dumps({"businesses": [{"name": "A", "country": "US"}]}), encoding="utf-8"
    )
    response = client.post(
        "/api/discovery",
        {"country": "US", "provider": "fixture", "fixture": str(fixture), "limit": 5},
    )
    assert response.status == 202
    assert json_body(response)["job"]["type"] == "discover"


def test_discovery_bad_limit(client):
    response = client.post("/api/discovery", {"country": "US", "limit": "abc"})
    assert response.status == 400


def test_invalid_json_body_rejected(client):
    response = client.request(
        "POST",
        "/api/score",
        body=b"{not json",
        headers={"Content-Type": "application/json"},
    )
    assert response.status == 400


# --- jobs ------------------------------------------------------------------


def test_jobs_list_and_get(client, seed):
    seed()
    submitted = json_body(client.post("/api/score", {"scope": "all"}))["job"]
    listing = json_body(client.get("/api/jobs?limit=10"))
    assert any(job["id"] == submitted["id"] for job in listing["items"])
    detail = client.get(f"/api/jobs/{submitted['id']}")
    assert detail.status == 200


def test_job_get_missing(client):
    assert client.get("/api/jobs/nope").status == 404


def test_job_cancel(client, seed):
    seed()
    submitted = json_body(client.post("/api/score", {"scope": "all"}))["job"]
    assert client.post(f"/api/jobs/{submitted['id']}/cancel", {}).status == 200
    assert client.post("/api/jobs/nope/cancel", {}).status == 404


# --- export ----------------------------------------------------------------


def test_export_csv(client, seed):
    seed(score=True)
    response = client.get("/api/export?format=csv")
    assert response.status == 200
    assert response.headers["Content-Type"].startswith("text/csv")
    assert "attachment" in response.headers["Content-Disposition"]
    assert b"name" in response.body.lower()


def test_export_json(client, seed):
    seed(score=True)
    response = client.get("/api/export?format=json")
    assert response.status == 200
    assert response.headers["Content-Type"].startswith("application/json")


def test_export_bad_format(client):
    assert client.get("/api/export?format=xml").status == 400


# --- rate limiting ---------------------------------------------------------


def test_api_rate_limit(engine_settings, tmp_path):
    dashboard = DashboardSettings(
        jobs_db_path=str(tmp_path / "jobs.db"),
        api_rate_limit=1,
        api_rate_window_seconds=60,
    )
    limited = DashboardApp(engine_settings, dashboard)
    limited_client = Client(limited)
    try:
        first = limited_client.get("/api/health")
        second = limited_client.get("/api/health")
        assert first.status == 200
        assert second.status == 429
        assert "Retry-After" in second.headers
    finally:
        limited.close()


# --- password mode ---------------------------------------------------------


def test_secure_requires_auth(secure_app):
    anon = Client(secure_app)
    assert anon.get("/api/health").status == 401
    assert json_body(anon.get("/api/auth/session"))["authenticated"] is False


def test_secure_login_flow(secure_app):
    anon = Client(secure_app)
    assert anon.login("wrong").status == 401
    ok = anon.login("hunter2")
    assert ok.status == 200
    assert anon.csrf
    assert anon.get("/api/health").status == 200


def test_secure_login_rate_limited(secure_app):
    anon = Client(secure_app)
    statuses = [anon.login("wrong").status for _ in range(6)]
    assert statuses[-1] == 429


def test_secure_logout(secure_app):
    anon = Client(secure_app)
    anon.login("hunter2")
    assert anon.post("/api/auth/logout", {}).status == 200
    assert anon.get("/api/health").status == 401
