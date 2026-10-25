from __future__ import annotations

from dataclasses import replace

from app.dashboard import services

from .conftest import make_signal


def _repo(app):
    return app.open_engine()


def test_overview_counts_and_distributions(app, seed):
    seed(name="Acme", category="med spa", country="US", signals=[make_signal("booking")])
    seed(name="Beta", website="https://beta.example", category="dentist", country="UK")
    with _repo(app) as repo:
        data = services.overview(repo, app.job_store, app.engine_settings)
    assert data["counts"]["businesses"] == 2
    assert data["counts"]["with_website"] == 2
    assert data["counts"]["signals"] == 1
    names = {row["classification"] for row in data["classification"]}
    assert names == {"HOT", "WARM", "POSSIBLE", "LOW PRIORITY"}


def test_business_list_pagination_and_filters(app, seed):
    for i in range(5):
        seed(name=f"Biz {i}", website=f"https://b{i}.example", country="US")
    with _repo(app) as repo:
        page = services.business_list(repo, {"page": 1, "page_size": 2})
    assert page["total"] == 5
    assert page["pages"] == 3
    assert len(page["items"]) == 2


def test_business_list_sort_by_name(app, seed):
    seed(name="Zeta", website="https://z.example")
    seed(name="Alpha", website="https://a.example")
    with _repo(app) as repo:
        page = services.business_list(repo, {"sort": "name"})
    assert page["items"][0]["name"] == "Alpha"


def test_business_list_has_website_filter(app, seed):
    seed(name="With", website="https://w.example")
    seed(name="Without", website="")
    with _repo(app) as repo:
        only_web = services.business_list(repo, {"has_website": "true"})
        no_web = services.business_list(repo, {"has_website": "false"})
    assert only_web["total"] == 1
    assert no_web["total"] == 1


def test_business_detail(app, seed):
    business_id = seed(signals=[make_signal("online_booking")], score=True)
    with _repo(app) as repo:
        detail = services.business_detail(repo, business_id)
    assert detail is not None
    assert detail["business"].name == "Acme Spa"
    assert len(detail["signals"]) == 1
    assert detail["signals"][0].key == "online_booking"
    assert detail["score"] is not None


def test_business_detail_includes_evidence_profile(app, seed):
    business_id = seed(signals=[make_signal("online_booking")], score=True)
    with _repo(app) as repo:
        detail = services.business_detail(repo, business_id)
    assert detail is not None
    profile = detail["profile"]
    assert profile.business_id == business_id
    fields = {field.key: field for field in profile.fields}
    assert fields["name"].value == "Acme Spa"
    assert fields["booking_channel"].value == "online booking"
    assert fields["booking_channel"].confidence.value == "VERIFIED"


def test_business_detail_missing_returns_none(app):
    with _repo(app) as repo:
        assert services.business_detail(repo, 9999) is None


def test_health_shape(app, engine_settings, dash_settings):
    with _repo(app) as repo:
        data = services.health(repo, engine_settings, dash_settings, app.job_store)
    assert data["status"] == "ok"
    assert data["version"]
    assert "counts" in data["engine"]
    assert data["fetch_policy"]["respect_robots"] is True
    assert "jobs" in data
    assert data["discovery"]["providers"] == ["overpass", "fixture"]


def test_probe_ai_disabled(engine_settings):
    info = services.probe_ai(engine_settings)
    assert info["enabled"] is False
    assert info["reachable"] is False
    assert "disabled" in info["detail"]


def test_probe_ai_reports_endpoint_locality(engine_settings):
    local = services.probe_ai(replace(engine_settings, ai_enabled=True))
    assert local["local_endpoint"] is True
    remote = services.probe_ai(
        replace(
            engine_settings,
            ai_enabled=True,
            ai_base_url="https://api.example.com/v1",
        )
    )
    assert remote["local_endpoint"] is False


def test_probe_ai_enabled_reachable(engine_settings, monkeypatch):
    import requests

    class FakeResponse:
        status_code = 200

        def json(self):
            return {"data": [{"id": "granite"}, {"id": "llama"}]}

    monkeypatch.setattr(requests, "get", lambda *a, **k: FakeResponse())
    settings = replace(engine_settings, ai_enabled=True)
    info = services.probe_ai(settings)
    assert info["reachable"] is True
    assert info["models"] == ["granite", "llama"]


def test_probe_ai_enabled_http_error(engine_settings, monkeypatch):
    import requests

    class FakeResponse:
        status_code = 503

        def json(self):
            return {}

    monkeypatch.setattr(requests, "get", lambda *a, **k: FakeResponse())
    settings = replace(engine_settings, ai_enabled=True)
    info = services.probe_ai(settings)
    assert info["reachable"] is False
    assert "503" in info["detail"]


def test_probe_ai_enabled_connection_error(engine_settings, monkeypatch):
    import requests

    def boom(*a, **k):
        raise ConnectionError("refused")

    monkeypatch.setattr(requests, "get", boom)
    settings = replace(engine_settings, ai_enabled=True)
    info = services.probe_ai(settings)
    assert info["reachable"] is False
    assert "refused" in info["detail"]
