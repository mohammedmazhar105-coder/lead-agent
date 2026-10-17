"""Email compliance helpers (CAN-SPAM / UK GDPR-PECR style).

These are deliberately conservative: they normalize addresses for suppression,
build an unsubscribe footer, and refuse to send when required sender identity
or an opt-out path is missing. They make no legal guarantee; operators remain
responsible for their own jurisdiction's rules.
"""

from __future__ import annotations

import re
import time
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlsplit

from app.config.defaults import load_outreach
from app.outreach.models import MessagePurpose
from app.outreach.tokens import sign_unsubscribe_token

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# How long a signed unsubscribe link stays valid by default. Generous, because an
# opt-out must keep working for old messages; operators may tune it.
DEFAULT_UNSUBSCRIBE_TTL_DAYS = 180

# Hosts that are not reachable by a recipient and so cannot host a public
# unsubscribe endpoint.
_NON_PUBLIC_HOSTS = frozenset({"", "localhost", "127.0.0.1", "0.0.0.0", "::1"})


def normalize_email(email: str) -> str:
    """Lower-case and trim an address for consistent suppression matching."""
    return email.strip().lower()


def is_valid_email(email: str) -> bool:
    return bool(_EMAIL_RE.match(email.strip()))


def validate_unsubscribe_url(url: str) -> str | None:
    """Return a problem string when ``url`` is not a usable public opt-out link.

    A functional unsubscribe link must be an absolute **HTTPS** URL on a
    reachable public host. HTTPS is required in production because the link
    carries a bearer token that both proves the recipient's identity and acts as
    the opt-out capability; sending it over plaintext HTTP would let a network
    observer replay the token. Plain HTTP is therefore rejected outright rather
    than only being discouraged. Placeholders such as
    ``mailto:unsubscribe@localhost`` (the old non-functional fallback) and
    loopback hosts are rejected too, so they can never satisfy the compliance
    gate. Failing closed here means a misconfigured base URL blocks the send
    instead of emitting an insecure or broken opt-out link.
    """
    candidate = url.strip()
    if not candidate:
        return "An unsubscribe link is required"
    parts = urlsplit(candidate)
    if parts.scheme != "https":
        return "The unsubscribe link must be an https URL"
    host = (parts.hostname or "").lower()
    if not host:
        return "The unsubscribe link must include a host"
    if host in _NON_PUBLIC_HOSTS or host.endswith(".localhost"):
        return "The unsubscribe link host must be a public address"
    return None


def build_unsubscribe_url(
    base_url: str,
    email: str,
    *,
    draft_id: int | None = None,
    purpose: MessagePurpose = MessagePurpose.MARKETING,
    secret: str = "",
    ttl_days: int = DEFAULT_UNSUBSCRIBE_TTL_DAYS,
    now: int | None = None,
) -> str:
    """A signed, expiring unsubscribe URL that leaks no recipient address.

    The token payload carries a keyed digest of the address and the originating
    ``draft_id`` (never the plaintext address), so the URL is free of PII. The
    endpoint resolves the address from that draft and re-derives the digest.

    Returns an empty string when no base URL, no signing secret or no draft is
    configured, or when the base URL is not a usable public **HTTPS** address. An
    empty result makes :func:`check_compliance` block the send, so a missing,
    insecure or invalid opt-out path can never produce a non-functional
    (``mailto:``) or plaintext-HTTP link.
    """
    base = (base_url or "").strip().rstrip("/")
    if not base or not secret or draft_id is None:
        return ""
    if validate_unsubscribe_url(base) is not None:
        return ""
    moment = int(time.time()) if now is None else int(now)
    expires_at = moment + max(1, int(ttl_days)) * 86400
    token = sign_unsubscribe_token(
        draft_id=draft_id,
        email=normalize_email(email),
        purpose=purpose,
        secret=secret,
        expires_at=expires_at,
    )
    return f"{base}/{token}"


def render_footer(
    *,
    config: Mapping[str, Any] | None = None,
    sender_name: str,
    sender_email: str,
    physical_address: str,
    unsubscribe_url: str,
) -> str:
    cfg = config if config is not None else load_outreach()
    compliance = cfg.get("compliance", {})
    placeholder = str(compliance.get("unsubscribe_placeholder", "{{unsubscribe_url}}"))
    lines = [str(line) for line in compliance.get("footer_lines", [])]
    if not lines:
        lines = [
            "If you would prefer not to hear from us, unsubscribe here: "
            f"{placeholder}"
        ]
    identity = sender_name.strip()
    if sender_email.strip():
        identity = f"{identity} ({sender_email.strip()})" if identity else sender_email.strip()
    rendered = [
        line.replace(placeholder, unsubscribe_url).replace("{{sender}}", identity)
        for line in lines
    ]
    if physical_address.strip():
        rendered.append(physical_address.strip())
    return "\n".join(rendered)


def append_footer(body: str, footer: str) -> str:
    """Append the footer once, separated by a blank line."""
    trimmed = body.rstrip()
    if footer.strip() in trimmed:
        return trimmed
    return f"{trimmed}\n\n{footer}"


def check_compliance(
    *,
    subject: str,
    body: str,
    sender_email: str,
    physical_address: str,
    unsubscribe_url: str,
    config: Mapping[str, Any] | None = None,
) -> list[str]:
    """Return a list of blocking compliance problems (empty when compliant)."""
    cfg = config if config is not None else load_outreach()
    compliance = cfg.get("compliance", {})
    problems: list[str] = []
    if not sender_email.strip():
        problems.append("Sender email is not configured")
    elif not is_valid_email(sender_email):
        problems.append("Sender email is not a valid address")
    if not subject.strip():
        problems.append("Email subject is empty")
    max_subject = int(compliance.get("max_subject_chars", 150))
    if len(subject) > max_subject:
        problems.append(f"Subject exceeds {max_subject} characters")
    if not body.strip():
        problems.append("Email body is empty")
    if not physical_address.strip():
        problems.append("A physical postal address is required in the footer")
    url_problem = validate_unsubscribe_url(unsubscribe_url)
    if url_problem is not None:
        problems.append(url_problem)
    elif unsubscribe_url not in body:
        problems.append("The unsubscribe link is missing from the body")
    return problems


def footer_signature_text(
    config: Mapping[str, Any] | None = None,
) -> Sequence[str]:
    """The literal footer lines, for tests and previews."""
    cfg = config if config is not None else load_outreach()
    return [str(line) for line in cfg.get("compliance", {}).get("footer_lines", [])]


__all__ = [
    "DEFAULT_UNSUBSCRIBE_TTL_DAYS",
    "append_footer",
    "build_unsubscribe_url",
    "check_compliance",
    "footer_signature_text",
    "is_valid_email",
    "normalize_email",
    "render_footer",
    "validate_unsubscribe_url",
]
