"""Signed, expiring capability tokens for unsubscribe links.

A token is ``v1.<payload>.<signature>`` where ``payload`` is a compact,
URL-safe base64 JSON object and ``signature`` is the URL-safe base64 HMAC-SHA256
of the exact ``v1.<payload>`` string. Because the signature covers every field,
any tampering invalidates the token.

The payload deliberately carries **no recipient address and no other PII**: it
holds a keyed digest of the address (``h``) plus the draft it was issued for
(``d``), the message purpose (``p``) and an expiry epoch (``x``). The endpoint
resolves the address from the draft and re-derives the digest to bind the token
to that exact address, so the digest never travels as plaintext and the token
cannot be replayed for a different recipient.

Verification is constant-time, bounded in size and fails closed: a missing
secret, a malformed token, a bad signature or an expired timestamp all yield
``None``. There is no unsigned/trusted fallback mode.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
from dataclasses import dataclass

from app.outreach.models import MessagePurpose

_VERSION = "v1"
# Bound the input length so a hostile caller cannot force unbounded base64/JSON
# work on every request.
MAX_TOKEN_CHARS = 4096
# Domain separator so the digest cannot be confused with any other HMAC use.
_DIGEST_PREFIX = b"lead-agent:unsubscribe-email:"


@dataclass(frozen=True)
class UnsubscribeClaims:
    """The verified claims carried by an unsubscribe token (no address)."""

    draft_id: int
    email_digest: str
    purpose: MessagePurpose
    expires_at: int


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def unsubscribe_email_digest(secret: str, email: str) -> str:
    """A keyed, non-reversible pseudonym for an address.

    The same secret and normalized address always produce the same digest, so
    the endpoint can re-derive it from the resolved draft and compare in constant
    time. Without the secret the digest cannot be reversed.
    """
    message = _DIGEST_PREFIX + email.strip().lower().encode("utf-8")
    return _b64encode(hmac.new(secret.encode("utf-8"), message, hashlib.sha256).digest())


def _sign(secret: str, message: str) -> str:
    digest = hmac.new(secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256)
    return _b64encode(digest.digest())


def sign_unsubscribe_token(
    *,
    draft_id: int,
    email: str,
    purpose: MessagePurpose,
    secret: str,
    expires_at: int,
) -> str:
    """Sign a token that binds a draft + keyed address digest, purpose and expiry."""
    payload = json.dumps(
        {
            "d": int(draft_id),
            "h": unsubscribe_email_digest(secret, email),
            "p": str(purpose),
            "x": int(expires_at),
        },
        separators=(",", ":"),
        sort_keys=True,
    )
    message = f"{_VERSION}.{_b64encode(payload.encode('utf-8'))}"
    return f"{message}.{_sign(secret, message)}"


def parse_unsubscribe_token(
    token: str,
    secret: str,
    *,
    now: int,
) -> UnsubscribeClaims | None:
    """Return the claims for a valid, unexpired ``token`` or ``None``.

    Fails closed on a missing secret, malformed structure, bad signature,
    unparseable payload, wrong types, unknown purpose, or expiry.
    """
    if not secret or not token or len(token) > MAX_TOKEN_CHARS:
        return None
    parts = token.split(".")
    if len(parts) != 3:
        return None
    version, body, signature = parts
    if version != _VERSION or not body or not signature:
        return None
    expected = _sign(secret, f"{version}.{body}")
    if not hmac.compare_digest(expected, signature):
        return None
    try:
        payload = json.loads(_b64decode(body).decode("utf-8"))
    except (UnicodeDecodeError, binascii.Error, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    draft_id = payload.get("d")
    digest = payload.get("h")
    purpose = payload.get("p")
    expires_at = payload.get("x")
    if isinstance(draft_id, bool) or not isinstance(draft_id, int):
        return None
    if not isinstance(digest, str) or not digest:
        return None
    if not isinstance(purpose, str) or not isinstance(expires_at, int):
        return None
    if isinstance(expires_at, bool) or expires_at <= now:
        return None
    try:
        purpose_value = MessagePurpose(purpose)
    except ValueError:
        return None
    return UnsubscribeClaims(
        draft_id=draft_id,
        email_digest=digest,
        purpose=purpose_value,
        expires_at=expires_at,
    )


__all__ = [
    "MAX_TOKEN_CHARS",
    "UnsubscribeClaims",
    "parse_unsubscribe_token",
    "sign_unsubscribe_token",
    "unsubscribe_email_digest",
]
