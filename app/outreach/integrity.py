"""Exact-version approval fingerprint for outreach drafts.

Approval is bound to the precise message that will be sent: recipient address,
subject, body and purpose. The fingerprint is stored at approval time and
recomputed at send time, so any change made outside the review flow (a manual
edit, a regenerated body, a swapped recipient) fails closed instead of sending
an unreviewed message.

The fingerprint is not a secret and contains no message content; it is a
SHA-256 digest of a canonical JSON document.
"""

from __future__ import annotations

import hashlib
import json

from app.outreach.compliance import normalize_email
from app.outreach.models import MessagePurpose


def draft_content_fingerprint(
    *,
    recipient_email: str,
    subject: str,
    body: str,
    purpose: MessagePurpose | str,
) -> str:
    """Return the stable fingerprint of a draft's exact sendable content."""
    purpose_value = (
        purpose.value if isinstance(purpose, MessagePurpose) else str(purpose)
    )
    canonical = json.dumps(
        {
            "recipient": normalize_email(recipient_email),
            "subject": subject,
            "body": body,
            "purpose": purpose_value,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


__all__ = ["draft_content_fingerprint"]
