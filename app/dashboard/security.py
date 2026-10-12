"""Authentication, sessions, CSRF, rate limiting and the bind guard.

Standard-library only. Designed for a single trusted operator on a private
LAN: a shared password gates access, sessions are opaque random tokens, and
state-changing requests need a per-session CSRF token.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass

from app.dashboard.config import ANY_BIND_HOSTS
from app.dashboard.http import Request

_PBKDF2_ITERATIONS = 200_000
_PBKDF2_DLEN = 32
_ALGO = "pbkdf2_sha256"

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})


# --- password hashing -----------------------------------------------------


def hash_password(
    password: str, *, salt: bytes | None = None, iterations: int = _PBKDF2_ITERATIONS
) -> str:
    """Return a ``pbkdf2_sha256$iterations$salt$digest`` encoded hash."""
    if not password:
        raise ValueError("password must not be empty")
    salt = salt if salt is not None else secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, iterations, dklen=_PBKDF2_DLEN
    )
    return f"{_ALGO}${iterations}${salt.hex()}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    """Constant-time verification of ``password`` against an encoded hash."""
    if not password or not encoded:
        return False
    try:
        algo, iter_text, salt_hex, digest_hex = encoded.split("$")
        iterations = int(iter_text)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
    except (ValueError, AttributeError):
        return False
    if algo != _ALGO or iterations < 1 or not expected:
        return False
    actual = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, iterations, dklen=len(expected)
    )
    return hmac.compare_digest(actual, expected)


def constant_time_eq(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


# --- sessions -------------------------------------------------------------


@dataclass
class Session:
    token: str
    csrf_token: str
    created_at: float
    expires_at: float


class SessionStore:
    """In-memory session store with an idle timeout."""

    def __init__(self, ttl_seconds: int) -> None:
        self._ttl = max(60, int(ttl_seconds))
        self._sessions: dict[str, Session] = {}
        self._lock = threading.Lock()

    def create(self) -> Session:
        now = time.time()
        session = Session(
            token=secrets.token_urlsafe(32),
            csrf_token=secrets.token_urlsafe(32),
            created_at=now,
            expires_at=now + self._ttl,
        )
        with self._lock:
            self._sessions[session.token] = session
        return session

    def get(self, token: str) -> Session | None:
        if not token:
            return None
        now = time.time()
        with self._lock:
            session = self._sessions.get(token)
            if session is None:
                return None
            if session.expires_at <= now:
                del self._sessions[token]
                return None
            session.expires_at = now + self._ttl  # sliding idle timeout
            return session

    def destroy(self, token: str) -> None:
        with self._lock:
            self._sessions.pop(token, None)

    def clear(self) -> None:
        with self._lock:
            self._sessions.clear()

    def count(self) -> int:
        with self._lock:
            return len(self._sessions)


# --- rate limiting --------------------------------------------------------


class RateLimiter:
    """A sliding-window limiter keyed by an arbitrary string (e.g. client IP)."""

    def __init__(self, limit: int, window_seconds: float) -> None:
        self._limit = max(1, int(limit))
        self._window = float(window_seconds)
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            hits = self._hits[key]
            cutoff = now - self._window
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if len(hits) >= self._limit:
                return False
            hits.append(now)
            return True

    def reset(self, key: str) -> None:
        with self._lock:
            self._hits.pop(key, None)


# --- bind guard -----------------------------------------------------------


class BindGuardError(RuntimeError):
    """Raised when the requested bind is unsafe without more configuration."""


def check_bind(host: str, password: str, allow_any_bind: bool) -> None:
    """Refuse unsafe binds: non-loopback needs a password; any-bind needs a flag."""
    normalized = (host or "").strip().lower()
    if normalized in ANY_BIND_HOSTS:
        if not allow_any_bind:
            raise BindGuardError(
                "refusing to bind to all interfaces "
                "(set LEAD_AGENT_DASHBOARD_ALLOW_ANY_BIND=true to override)"
            )
        if not password:
            raise BindGuardError(
                "a dashboard password is required when binding to all interfaces"
            )
        return
    if normalized not in _LOOPBACK_HOSTS and not password:
        raise BindGuardError(
            f"refusing to bind {host!r} without a dashboard password "
            "(set LEAD_AGENT_DASHBOARD_PASSWORD)"
        )


# --- cookies / same-origin ------------------------------------------------


def build_session_cookie(token: str, *, secure: bool, max_age: int) -> str:
    parts = [
        f"la_session={token}",
        "Path=/",
        "HttpOnly",
        "SameSite=Strict",
        f"Max-Age={int(max_age)}",
    ]
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


def clear_session_cookie(*, secure: bool) -> str:
    parts = ["la_session=", "Path=/", "HttpOnly", "SameSite=Strict", "Max-Age=0"]
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


def same_origin(request: Request) -> bool:
    """True when Origin/Referer (if present) matches the request Host."""
    source = request.header("origin") or request.header("referer")
    if not source:
        return True  # non-browser clients (curl/tests) send no Origin
    from urllib.parse import urlsplit

    source_host = urlsplit(source).netloc.lower()
    host = request.header("host").lower()
    return bool(source_host) and source_host == host


__all__ = [
    "BindGuardError",
    "RateLimiter",
    "Session",
    "SessionStore",
    "build_session_cookie",
    "check_bind",
    "clear_session_cookie",
    "constant_time_eq",
    "hash_password",
    "same_origin",
    "verify_password",
]
