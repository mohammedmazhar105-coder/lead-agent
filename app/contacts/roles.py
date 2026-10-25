"""Decision-maker role tiers and contact ranking.

Role tiers follow the project's decision-maker priority:

1. owner, founder, managing partner
2. CEO, president, managing director
3. COO, director of operations, regional operations manager (and the
   single-location analogue, general/operations manager)
4. franchise owner / franchise operator (locally operated franchises)
5. head of customer experience, marketing or technology
6. fallback: a general business contact (or an individual with no
   recognised decision-making title)

Ranking keeps contact confidence **separate** from the lead score: nothing
here touches scoring thresholds, weights or multipliers.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

from app.database.dedup import normalize_domain
from app.models import Confidence, Contact, EmailStatus

# Franchise patterns must be tested before generic "owner" so
# "Franchise Owner" resolves to tier 4, not tier 1.
_ROLE_PATTERNS: tuple[tuple[int, re.Pattern[str]], ...] = (
    (4, re.compile(r"\bfranchise\s+(?:owner|operator|developer)\b", re.I)),
    (1, re.compile(r"\b(?:co-?owners?|owners?|co-?founders?|founders?)\b", re.I)),
    (1, re.compile(r"\bmanaging\s+partner\b", re.I)),
    (2, re.compile(r"\bceo\b", re.I)),
    (2, re.compile(r"\bchief\s+executive(?:\s+officer)?\b", re.I)),
    (2, re.compile(r"\bpresident\b", re.I)),
    (2, re.compile(r"\bmanaging\s+director\b", re.I)),
    (3, re.compile(r"\bcoo\b", re.I)),
    (3, re.compile(r"\bchief\s+operating(?:\s+officer)?\b", re.I)),
    (3, re.compile(r"\bdirector\s+of\s+operations\b", re.I)),
    (3, re.compile(r"\boperations?\s+director\b", re.I)),
    (3, re.compile(r"\bregional\s+operations\s+(?:manager|director)\b", re.I)),
    (3, re.compile(r"\bgeneral\s+manager\b", re.I)),
    (3, re.compile(r"\boperations?\s+manager\b", re.I)),
    (5, re.compile(
        r"\bhead\s+of\s+(?:customer\s+experience|marketing|technology|tech|digital)\b",
        re.I,
    )),
    (5, re.compile(r"\bchief\s+(?:marketing|technology|digital)\s+officer\b", re.I)),
)

def match_role_tier(title: str) -> int | None:
    """Return the decision-maker tier for ``title``, or None if it matches
    no recognised role (the person is then not treated as a candidate)."""
    if not title or not title.strip():
        return None
    for tier, pattern in _ROLE_PATTERNS:
        if pattern.search(title):
            return tier
    return None


def iter_role_matches(text: str) -> Iterator[tuple[int, re.Match[str]]]:
    """Yield ``(tier, match)`` for every role-title occurrence in ``text``.

    Patterns are scanned in declaration order (franchise-specific before
    generic "owner") so extraction sees the most specific tier first.
    """
    for tier, pattern in _ROLE_PATTERNS:
        for match in pattern.finditer(text):
            yield tier, match


# Email status preference for *display ranking* (ascending = better). Note
# this is intentionally the opposite order of the persistence merge rank in
# the repository: for merging, INVALID is authoritative; for ranking a
# candidate to contact, a known-bad address sinks to the bottom.
_EMAIL_PREFERENCE = {
    EmailStatus.VERIFIED: 0,
    EmailStatus.INFERRED: 1,
    EmailStatus.UNKNOWN: 2,
    EmailStatus.INVALID: 3,
}

_CONFIDENCE_PREFERENCE = {
    Confidence.VERIFIED: 0,
    Confidence.INFERRED: 1,
    Confidence.UNKNOWN: 2,
}


def _source_domain(url: str) -> str:
    return normalize_domain(url) if url else ""


def effective_tier(contact: Contact, business_domain: str) -> int:
    """Tier adjusted for source/location match.

    A corporate executive title (tier 2/3) sourced from *outside* the
    business's own domain is demoted below local operators (tier 4): for an
    independently operated franchise location the corporate executive is
    not automatically the right contact. Without a business domain to
    compare against, the declared tier stands.
    """
    tier = contact.role_tier
    if (
        tier in (2, 3)
        and business_domain
        and contact.source_url
        and _source_domain(contact.source_url) != business_domain
    ):
        return 5
    return tier


def rank_contacts(
    contacts: list[Contact], *, business_domain: str = ""
) -> list[Contact]:
    """Order candidates best-first per the contact-ranking criteria.

    Sorts (recency first as a stable pre-pass) by: effective role tier,
    same-domain/local source match, email confidence and verification
    status, named person before generic mailbox, and contact confidence.
    Contact confidence is entirely separate from the business lead score.
    """
    domain = normalize_domain(business_domain) if business_domain else ""
    ordered = sorted(contacts, key=lambda c: c.checked_at, reverse=True)
    return sorted(
        ordered,
        key=lambda c: (
            effective_tier(c, domain),
            0 if (domain and _source_domain(c.source_url) == domain) else 1,
            _EMAIL_PREFERENCE[c.email_status],
            0 if c.full_name else 1,
            _CONFIDENCE_PREFERENCE[c.confidence],
            c.id or 0,
        ),
    )


__all__ = [
    "effective_tier",
    "iter_role_matches",
    "match_role_tier",
    "rank_contacts",
]
