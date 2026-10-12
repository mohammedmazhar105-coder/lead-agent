"""Browser (Playwright) E2E fixtures: a real dashboard server on loopback.

The server runs the actual ``DashboardApp`` + ``DashboardHTTPServer`` against a
throwaway SQLite database seeded with one scored business. Discovery uses the
offline ``fixture`` provider so no network access is required.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator

import pytest

from app.config.settings import Settings
from app.dashboard.app import DashboardApp
from app.dashboard.config import DashboardSettings
from app.dashboard.server import DashboardHTTPServer
from app.models import Business
from app.scoring.engine import score_business

_DISCOVERY_FIXTURE = {
    "businesses": [
        {
            "name": "E2E Discovered Spa",
            "country": "US",
            "city": "Denver",
            "category": "med spa",
            "website": "https://discovered.example",
        }
    ]
}


@pytest.fixture(scope="session")
def _server(tmp_path_factory) -> Iterator[str]:
    root = tmp_path_factory.mktemp("e2e")
    fixture_path = root / "fixture.json"
    fixture_path.write_text(json.dumps(_DISCOVERY_FIXTURE), encoding="utf-8")

    engine = Settings(
        db_path=str(root / "engine.db"),
        cache_dir=str(root / "cache"),
        export_dir=str(root / "exports"),
        fixture_file=str(fixture_path),
    )
    dashboard = DashboardSettings(
        jobs_db_path=str(root / "jobs.db"),
        session_ttl_seconds=3600,
        wal=True,
    )
    app = DashboardApp(engine, dashboard)
    with app.open_engine() as repository:
        business, _ = repository.upsert_business(
            Business(
                name="E2E Med Spa",
                website="https://e2e.example",
                domain="e2e.example",
                city="Austin",
                region="",
                country="US",
                category="med spa",
                source="e2e",
            )
        )
        assert business.id is not None
        score_business(repository, business.id, engine)

    server = DashboardHTTPServer(("127.0.0.1", 0), app)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield url
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        app.close()


@pytest.fixture
def app_url(_server: str) -> str:
    return _server
