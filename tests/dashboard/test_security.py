from __future__ import annotations

import time

from app.dashboard.http import Request
from app.dashboard.security import (
    RateLimiter,
    SessionStore,
    build_session_cookie,
    check_bind,
    clear_session_cookie,
    constant_time_eq,
    hash_password,
    same_origin,
    verify_password,
)


def _request(headers: dict[str, str]) -> Request:
    return Request.build(method="POST", target="/x", headers=headers)


def test_hash_and_verify_roundtrip():
    encoded = hash_password("correct horse", iterations=1000)
    assert encoded.startswith("pbkdf2_sha256$1000$")
    assert verify_password("correct horse", encoded) is True
    assert verify_password("wrong", encoded) is False


def test_hash_password_rejects_empty():
    import pytest

    with pytest.raises(ValueError):
        hash_password("")


def test_verify_password_malformed_returns_false():
    assert verify_password("x", "") is False
    assert verify_password("x", "garbage") is False
    assert verify_password("x", "pbkdf2_sha256$notint$aa$bb") is False


def test_constant_time_eq():
    assert constant_time_eq("abc", "abc") is True
    assert constant_time_eq("abc", "abd") is False


def test_session_store_lifecycle():
    store = SessionStore(3600)
    session = store.create()
    assert store.count() == 1
    assert store.get(session.token) is session
    store.destroy(session.token)
    assert store.get(session.token) is None
    assert store.count() == 0


def test_session_store_expiry():
    store = SessionStore(3600)
    session = store.create()
    session.expires_at = time.time() - 1
    assert store.get(session.token) is None


def test_session_store_sliding_ttl():
    store = SessionStore(3600)
    session = store.create()
    original = session.expires_at
    time.sleep(0.01)
    store.get(session.token)
    assert session.expires_at >= original


def test_rate_limiter_blocks_after_limit():
    limiter = RateLimiter(2, 60)
    assert limiter.allow("ip") is True
    assert limiter.allow("ip") is True
    assert limiter.allow("ip") is False
    limiter.reset("ip")
    assert limiter.allow("ip") is True


def test_rate_limiter_window_expiry():
    limiter = RateLimiter(1, 0.01)
    assert limiter.allow("ip") is True
    assert limiter.allow("ip") is False
    time.sleep(0.02)
    assert limiter.allow("ip") is True


def test_same_origin_no_header_is_true():
    assert same_origin(_request({})) is True


def test_same_origin_match_and_mismatch():
    ok = _request({"Origin": "http://127.0.0.1:8765", "Host": "127.0.0.1:8765"})
    assert same_origin(ok) is True
    bad = _request({"Origin": "http://evil.example", "Host": "127.0.0.1:8765"})
    assert same_origin(bad) is False


def test_same_origin_uses_referer():
    request = _request({"Referer": "http://127.0.0.1:8765/", "Host": "127.0.0.1:8765"})
    assert same_origin(request) is True


def test_cookies(monkeypatch):
    cookie = build_session_cookie("tok", secure=False, max_age=3600)
    assert "la_session=tok" in cookie
    assert "HttpOnly" in cookie
    assert "SameSite=Strict" in cookie
    assert "Max-Age=3600" in cookie
    assert "Secure" not in cookie
    secure = build_session_cookie("tok", secure=True, max_age=10)
    assert "Secure" in secure
    cleared = clear_session_cookie(secure=False)
    assert "Max-Age=0" in cleared
    assert "Secure" not in cleared


def test_check_bind_re_exported():
    # sanity: imported symbol is usable
    check_bind("127.0.0.1", "", False)
