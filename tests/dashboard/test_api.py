from __future__ import annotations

import json
import time

from app.config.settings import Settings
from app.dashboard.app import DashboardApp
from app.dashboard.config import DashboardSettings
from app.dashboard.jobs.model import JobStatus

from .conftest import Client, json_body


def _wait(app: DashboardApp, job_id: str, timeout: float = 10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = app.job_store.get(job_id)
        if job is not None and job.status.terminal:
            return job
        time.sleep(0.02)
    raise AssertionError(f"job {job_id} did not finish: {app.job_store.get(job_id)}")


class _StubProvider:
    """Stand-in discovery provider that never touches the network."""

    def __init__(self, name: str) -> None:
        self.name = name

    def discover(self, request):
        return []


def _recording_get_provider(calls: list[str]):
    """Patch target for ``app.dashboard.jobs.handlers.get_provider``."""

    def _get(name, settings):
        calls.append(str(name))
        return _StubProvider(str(name))

    return _get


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
    assert ok["profile"]["business_id"] == business_id
    assert ok["profile"]["total"] == 17
    assert isinstance(ok["profile"]["completeness_pct"], int)
    assert any(field["key"] == "name" for field in ok["profile"]["fields"])
    assert all("observed_at" in field for field in ok["profile"]["fields"])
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


def test_discovery_fixture_forwards_path_to_job(client, tmp_path):
    fixture = tmp_path / "demo.json"
    fixture.write_text(json.dumps({"businesses": []}), encoding="utf-8")
    response = client.post(
        "/api/discovery",
        {"country": "US", "provider": "fixture", "fixture": str(fixture), "limit": 5},
    )
    assert response.status == 202
    job = json_body(response)["job"]
    assert job["type"] == "discover"
    assert job["params"]["provider"] == "fixture"
    assert job["params"]["fixture"] == str(fixture)


def test_discovery_fixture_without_path_is_rejected(client):
    before = len(client.app.job_store.list(limit=100))
    response = client.post("/api/discovery", {"country": "US", "provider": "fixture"})
    assert response.status == 400
    assert "fixture" in json_body(response)["error"]["message"].lower()
    # Nothing is queued: the request fails before the job is submitted.
    assert len(client.app.job_store.list(limit=100)) == before


def test_discovery_fixture_missing_file_is_rejected(client):
    response = client.post(
        "/api/discovery",
        {"country": "US", "provider": "fixture", "fixture": "does/not/exist.json"},
    )
    assert response.status == 400
    assert "not found" in json_body(response)["error"]["message"].lower()


def test_discovery_fixture_is_case_insensitive(client):
    before = len(client.app.job_store.list(limit=100))
    response = client.post("/api/discovery", {"country": "US", "provider": "FiXtUrE"})
    assert response.status == 400
    assert "fixture" in json_body(response)["error"]["message"].lower()
    assert len(client.app.job_store.list(limit=100)) == before


def test_discovery_unknown_provider_is_rejected(client):
    before = len(client.app.job_store.list(limit=100))
    response = client.post("/api/discovery", {"country": "US", "provider": "bogus"})
    assert response.status == 400
    assert "unknown discovery provider" in json_body(response)["error"]["message"].lower()
    assert len(client.app.job_store.list(limit=100)) == before


def test_discovery_canonicalises_provider_name(client, tmp_path):
    fixture = tmp_path / "f.json"
    fixture.write_text(json.dumps({"businesses": []}), encoding="utf-8")
    # "FIXTURE" is canonicalised to "fixture", so this stays an offline job.
    response = client.post(
        "/api/discovery",
        {"country": "US", "provider": "FIXTURE", "fixture": str(fixture)},
    )
    assert response.status == 202
    job = json_body(response)["job"]
    assert job["params"]["provider"] == "fixture"
    assert job["params"]["fixture"] == str(fixture)


def test_discovery_fixture_accepts_configured_default(tmp_path):
    engine = Settings(
        db_path=str(tmp_path / "engine.db"),
        cache_dir=str(tmp_path / "cache"),
        export_dir=str(tmp_path / "export"),
        fixture_file="examples/demo_fixture.json",
    )
    dashboard = DashboardSettings(
        jobs_db_path=str(tmp_path / "jobs.db"),
        session_ttl_seconds=3600,
    )
    app = DashboardApp(engine, dashboard)
    try:
        client = Client(app).session()
        response = client.post(
            "/api/discovery",
            {"country": "US", "provider": "fixture"},
        )
        assert response.status == 202
        job = json_body(response)["job"]
        assert job["params"]["provider"] == "fixture"
        # The configured default is used server-side; no explicit path is sent.
        assert "fixture" not in job["params"]
    finally:
        app.close()


def test_discovery_fixture_path_without_provider_stays_offline(
    client, tmp_path, monkeypatch
):
    """A fixture path with no provider must not fall back to a live provider.

    Regression: the handler used to copy the configured default (``overpass``)
    into the job params, turning a fixture request into a network discovery.
    """
    fixture = tmp_path / "demo.json"
    fixture.write_text(
        json.dumps({"businesses": [{"name": "A", "country": "US"}]}),
        encoding="utf-8",
    )
    calls: list[str] = []
    monkeypatch.setattr(
        "app.dashboard.jobs.handlers.get_provider",
        _recording_get_provider(calls),
    )

    response = client.post("/api/discovery", {"country": "US", "fixture": str(fixture)})

    assert response.status == 202
    job = json_body(response)["job"]
    assert job["params"]["provider"] == "fixture"
    assert job["params"]["fixture"] == str(fixture)
    assert _wait(client.app, job["id"]).status is JobStatus.SUCCEEDED
    # The default (live) provider was never selected.
    assert calls == ["fixture"]


def test_discovery_explicit_fixture_selects_fixture(client, tmp_path, monkeypatch):
    fixture = tmp_path / "demo.json"
    fixture.write_text(
        json.dumps({"businesses": [{"name": "A", "country": "US"}]}),
        encoding="utf-8",
    )
    calls: list[str] = []
    monkeypatch.setattr(
        "app.dashboard.jobs.handlers.get_provider",
        _recording_get_provider(calls),
    )

    response = client.post(
        "/api/discovery",
        {"country": "US", "provider": "FiXtUrE", "fixture": str(fixture)},
    )

    assert response.status == 202
    job = json_body(response)["job"]
    assert job["params"]["provider"] == "fixture"
    assert job["params"]["fixture"] == str(fixture)
    assert _wait(client.app, job["id"]).status is JobStatus.SUCCEEDED
    assert calls == ["fixture"]


def test_discovery_omitted_provider_without_fixture_uses_default(client, monkeypatch):
    """With neither supplied, the background job resolves the configured default."""
    calls: list[str] = []
    monkeypatch.setattr(
        "app.dashboard.jobs.handlers.get_provider",
        _recording_get_provider(calls),
    )

    response = client.post("/api/discovery", {"country": "US"})

    assert response.status == 202
    job = json_body(response)["job"]
    # Not forced by the API: the job resolves the default provider itself.
    assert "provider" not in job["params"]
    assert _wait(client.app, job["id"]).status is JobStatus.SUCCEEDED
    assert calls == ["overpass"]


def test_discovery_explicit_overpass_selects_overpass(client, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(
        "app.dashboard.jobs.handlers.get_provider",
        _recording_get_provider(calls),
    )

    response = client.post(
        "/api/discovery", {"country": "US", "provider": "Overpass"}
    )

    assert response.status == 202
    job = json_body(response)["job"]
    assert job["params"]["provider"] == "overpass"
    assert _wait(client.app, job["id"]).status is JobStatus.SUCCEEDED
    assert calls == ["overpass"]


def test_discovery_bad_fixture_or_provider_queues_nothing(client, monkeypatch):
    """Validation failures select no provider and queue no job."""
    calls: list[str] = []
    monkeypatch.setattr(
        "app.dashboard.jobs.handlers.get_provider",
        _recording_get_provider(calls),
    )
    before = len(client.app.job_store.list(limit=100))

    missing = client.post(
        "/api/discovery", {"country": "US", "fixture": "does/not/exist.json"}
    )
    unknown = client.post("/api/discovery", {"country": "US", "provider": "bogus"})

    assert missing.status == 400
    assert unknown.status == 400
    assert len(client.app.job_store.list(limit=100)) == before
    assert calls == []


def test_discovery_live_provider_with_fixture_is_rejected(
    client, tmp_path, monkeypatch
):
    """An explicit live provider plus a fixture path is conflicting input."""
    fixture = tmp_path / "demo.json"
    fixture.write_text(json.dumps({"businesses": []}), encoding="utf-8")
    calls: list[str] = []
    monkeypatch.setattr(
        "app.dashboard.jobs.handlers.get_provider",
        _recording_get_provider(calls),
    )
    before = len(client.app.job_store.list(limit=100))

    response = client.post(
        "/api/discovery",
        {"country": "US", "provider": "overpass", "fixture": str(fixture)},
    )

    assert response.status == 400
    assert "fixture" in json_body(response)["error"]["message"].lower()
    assert len(client.app.job_store.list(limit=100)) == before
    assert calls == []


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
