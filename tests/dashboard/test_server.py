from __future__ import annotations

import http.cookiejar
import json
import logging
import threading
import urllib.error
import urllib.request

import pytest

from app.dashboard.server import DashboardHTTPServer, redact_log_message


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


def _server_log_messages(caplog: pytest.LogCaptureFixture) -> str:
    """Only the messages emitted by the HTTP server adapter's own logger."""
    return "\n".join(
        record.getMessage()
        for record in caplog.records
        if record.name == "app.dashboard.server"
    )


def test_unsubscribe_token_is_redacted_in_request_logs(live_server, caplog):
    _server, base = live_server
    token = "v1." + ("A" * 40) + ".not-a-real-signature"
    with caplog.at_level(logging.DEBUG, logger="app.dashboard.server"):
        # The endpoint is unconfigured here, so it answers 503 (an error at the
        # urllib level); the request line is still logged and must be redacted.
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(base + f"/unsubscribe/{token}")

    messages = _server_log_messages(caplog)
    assert messages, "expected the server to log the request line"
    assert token not in messages
    assert "/unsubscribe/<redacted>" in messages


def test_unsubscribe_token_is_redacted_in_the_query_log(live_server, caplog):
    _server, base = live_server
    token = "v1." + ("B" * 40) + ".not-a-real-signature"
    with caplog.at_level(logging.DEBUG, logger="app.dashboard.server"):
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(base + f"/unsubscribe/{token}?ref=email")

    messages = _server_log_messages(caplog)
    assert token not in messages
    assert "/unsubscribe/<redacted>" in messages


def test_normal_request_paths_are_not_redacted(live_server, caplog):
    _server, base = live_server
    with caplog.at_level(logging.DEBUG, logger="app.dashboard.server"):
        with urllib.request.urlopen(base + "/api/health") as response:
            assert response.status == 200

    messages = _server_log_messages(caplog)
    assert "/api/health" in messages
    assert "<redacted>" not in messages


def test_redact_log_message_edge_cases():
    assert (
        redact_log_message('"GET /unsubscribe/v1.abc.def HTTP/1.1" 200')
        == '"GET /unsubscribe/<redacted> HTTP/1.1" 200'
    )
    # A query string must not hide the token that precedes it.
    with_query = redact_log_message("GET /unsubscribe/v1.abc.def?ref=mail")
    assert "v1.abc.def" not in with_query
    assert "/unsubscribe/<redacted>" in with_query
    # Ordinary paths -- even ones that mention the feature -- are untouched.
    assert redact_log_message('"GET /api/health HTTP/1.1" 200') == (
        '"GET /api/health HTTP/1.1" 200'
    )
    # Every occurrence on a line is redacted, not just the first.
    both = redact_log_message("a /unsubscribe/tok-one b /unsubscribe/tok-two")
    assert "tok-one" not in both and "tok-two" not in both
