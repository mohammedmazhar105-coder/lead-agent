from __future__ import annotations

import http.cookiejar
import json
import threading
import urllib.error
import urllib.request

import pytest

from app.dashboard.server import DashboardHTTPServer


@pytest.fixture
def live_server(app):
    server = DashboardHTTPServer(("127.0.0.1", 0), app)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield server, base
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _opener() -> urllib.request.OpenerDirector:
    jar = http.cookiejar.CookieJar()
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))


def test_server_serves_shell_with_security_headers(live_server):
    _server, base = live_server
    opener = _opener()
    with opener.open(base + "/") as response:
        body = response.read()
        assert response.status == 200
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["X-Frame-Options"] == "DENY"
        assert "default-src 'self'" in response.headers["Content-Security-Policy"]
    assert b"Lead Agent" in body


def test_server_session_and_health_over_socket(live_server):
    _server, base = live_server
    opener = _opener()
    with opener.open(base + "/api/auth/session") as response:
        session = json.load(response)
    assert session["authenticated"] is True
    with opener.open(base + "/api/health") as response:
        health = json.load(response)
    assert health["status"] == "ok"


def test_server_csrf_enforced_over_socket(live_server):
    _server, base = live_server
    opener = _opener()
    with opener.open(base + "/api/auth/session") as response:
        session = json.load(response)

    # Missing CSRF token → 403.
    request = urllib.request.Request(
        base + "/api/score", data=b"{}", method="POST"
    )
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        opener.open(request)
    assert excinfo.value.code == 403

    # With the token → 202.
    request = urllib.request.Request(
        base + "/api/score",
        data=b"{}",
        method="POST",
        headers={"X-CSRF-Token": session["csrf_token"], "Content-Type": "application/json"},
    )
    with opener.open(request) as response:
        assert response.status == 202


def test_server_head_has_no_body(live_server):
    _server, base = live_server
    request = urllib.request.Request(base + "/", method="HEAD")
    with urllib.request.urlopen(request) as response:
        assert response.status == 200
        assert response.read() == b""


def test_server_unknown_api_returns_404(live_server):
    _server, base = live_server
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        urllib.request.urlopen(base + "/api/does-not-exist")
    assert excinfo.value.code == 404
