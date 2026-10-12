"""Shared fixtures and a socket-free HTTP client for dashboard tests."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from http.cookies import SimpleCookie
from typing import Any

import pytest

from app.config.settings import Settings
from app.dashboard.app import SESSION_COOKIE, DashboardApp
from app.dashboard.config import DashboardSettings
from app.dashboard.http import Request, Response
from app.models import Business, Confidence, Signal, SignalCategory


def _cookie_token(set_cookie: str) -> str:
    jar = SimpleCookie()
    try:
        jar.load(set_cookie)
    except Exception:  # noqa: BLE001
        return ""
    morsel = jar.get(SESSION_COOKIE)
    return morsel.value if morsel else ""


@dataclass
class Client:
    """Drives a :class:`DashboardApp` directly, tracking the session cookie."""

    app: DashboardApp
    cookie: str = ""
    csrf: str = ""

    def request(
        self,
        method: str,
        target: str,
        *,
        json_body: Any = None,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        client_ip: str = "127.0.0.1",
        use_csrf: bool = True,
    ) -> Response:
        verb = method.upper()
        raw = b""
        request_headers = dict(headers or {})
        if json_body is not None:
            raw = json.dumps(json_body).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        elif body is not None:
            raw = body
        if self.cookie:
            request_headers["Cookie"] = f"{SESSION_COOKIE}={self.cookie}"
        if verb not in {"GET", "HEAD", "OPTIONS"} and self.csrf and use_csrf:
            request_headers["X-CSRF-Token"] = self.csrf
        request = Request.build(
            method=verb,
            target=target,
            headers=request_headers,
            body=raw,
            client_ip=client_ip,
        )
        response = self.app.handle(request)
        set_cookie = response.headers.get("Set-Cookie", "")
        if set_cookie:
            token = _cookie_token(set_cookie)
            if token:
                self.cookie = token
            elif "Max-Age=0" in set_cookie:
                self.cookie = ""
        try:
            payload = json.loads(response.body.decode("utf-8")) if response.body else None
        except (ValueError, UnicodeDecodeError):
            payload = None
        if isinstance(payload, dict) and payload.get("csrf_token"):
            self.csrf = payload["csrf_token"]
        return response

    def get(self, target: str, **kwargs: Any) -> Response:
        return self.request("GET", target, **kwargs)

    def post(self, target: str, json_body: Any = None, **kwargs: Any) -> Response:
        return self.request("POST", target, json_body=json_body, **kwargs)

    def session(self) -> Client:
        self.get("/api/auth/session")
        return self

    def login(self, password: str) -> Response:
        return self.post("/api/auth/login", {"password": password})


def json_body(response: Response) -> Any:
    return json.loads(response.body.decode("utf-8"))


@pytest.fixture
def engine_settings(tmp_path) -> Settings:
    return Settings(
        db_path=str(tmp_path / "engine.db"),
        cache_dir=str(tmp_path / "cache"),
        export_dir=str(tmp_path / "exports"),
    )


@pytest.fixture
def dash_settings(tmp_path) -> DashboardSettings:
    return DashboardSettings(
        jobs_db_path=str(tmp_path / "jobs.db"),
        session_ttl_seconds=3600,
        wal=True,
    )


@pytest.fixture
def app(engine_settings, dash_settings) -> DashboardApp:
    instance = DashboardApp(engine_settings, dash_settings)
    yield instance
    instance.close()


@pytest.fixture
def client(app: DashboardApp) -> Client:
    return Client(app).session()


@pytest.fixture
def secure_app(tmp_path) -> DashboardApp:
    engine = Settings(
        db_path=str(tmp_path / "engine.db"),
        cache_dir=str(tmp_path / "cache"),
        export_dir=str(tmp_path / "exports"),
    )
    dashboard = DashboardSettings(
        password="hunter2",
        jobs_db_path=str(tmp_path / "jobs.db"),
        session_ttl_seconds=3600,
    )
    instance = DashboardApp(engine, dashboard)
    yield instance
    instance.close()


@pytest.fixture
def seed(app: DashboardApp):
    """Insert a business (+ signals/score) and return its id."""

    def _seed(
        *,
        name: str = "Acme Spa",
        website: str = "https://acme.example",
        city: str = "Austin",
        country: str = "US",
        category: str = "med spa",
        score: bool = False,
        signals: list[Signal] | None = None,
    ) -> int:
        with app.open_engine() as repository:
            business, _ = repository.upsert_business(
                Business(
                    name=name,
                    website=website,
                    domain=website.replace("https://", "").split("/")[0],
                    city=city,
                    region="",
                    country=country,
                    category=category,
                    source="test",
                )
            )
            assert business.id is not None
            for signal in signals or []:
                repository.add_signal(
                    replace(signal, business_id=business.id)
                )
            if score:
                from app.scoring.engine import score_business

                score_business(repository, business.id, app.engine_settings)
            return business.id

    return _seed


def make_signal(key: str, value: str = "yes") -> Signal:
    return Signal(
        category=SignalCategory.OPERATIONAL,
        key=key,
        value=value,
        evidence=f"{key} observed on site",
        confidence=Confidence.VERIFIED,
        source_url="https://acme.example",
        source_type="website",
    )
