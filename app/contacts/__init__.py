"""Decision-maker identification and public-source email discovery.

Built on the existing architecture: :mod:`app.contacts.website` reuses the
research fetcher (SSRF/robots/rate limits), providers follow the registry
pattern, persistence goes through :class:`app.database.repository.Repository`,
and runs go through the existing CLI/job system. Contact confidence is kept
separate from the lead score; sending is never triggered from here.
"""

from __future__ import annotations

from app.contacts.service import (
    ContactDiscoveryOutcome,
    ContactSummary,
    discover_contacts,
    summarize_contacts,
)

__all__ = [
    "ContactDiscoveryOutcome",
    "ContactSummary",
    "discover_contacts",
    "summarize_contacts",
]
