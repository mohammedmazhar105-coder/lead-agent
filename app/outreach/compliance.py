"""Email compliance helpers (CAN-SPAM / UK GDPR-PECR style).

These are deliberately conservative: they normalize addresses for suppression,
build an unsubscribe footer, and refuse to send when required sender identity
or an opt-out path is missing. They make no legal guarantee; operators remain
responsible for their own jurisdiction's rules.
"""

from __future__ import annotations

import base64
import re
from collections.abc import Mapping, Sequence
from typing import Any

from app.config.defaults import load_outreach

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def normalize_email(email: str) -> str:
    """Lower-case and trim an address for consistent suppression matching."""
    return email.strip().lower()


def is_valid_email(email: str) -> bool:
    return bool(_EMAIL_RE.match(email.strip()))


def build_unsubscribe_url(base_url: str, email: str) -> str:
    """A per-recipient unsubscribe URL (opaque token, no secret required)."""
    token = base64.urlsafe_b64encode(normalize_email(email).encode("utf-8")).decode("ascii")
    base = base_url.strip().rstrip("/")
    if not base:
        return f"mailto:unsubscribe@localhost?subject=unsubscribe&body={token}"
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
    if not unsubscribe_url.strip():
        problems.append("An unsubscribe link is required")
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
    "append_footer",
    "build_unsubscribe_url",
    "check_compliance",
    "footer_signature_text",
    "is_valid_email",
    "normalize_email",
    "render_footer",
]
