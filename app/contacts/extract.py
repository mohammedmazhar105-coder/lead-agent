"""Deterministic extraction of decision-makers and public emails from pages.

Everything here works on already-fetched public pages (SSRF/robots/rate
limits are enforced upstream by :class:`app.research.fetcher.WebsiteFetcher`
before any of this runs). Rules, never guesses that invent facts:

* An address is VERIFIED only when it is *observed published* on the
  business's own page (evidence quotes the surrounding text / mailto link).
  That verifies publication, not deliverability or mailbox ownership, and
  the evidence string records exactly that.
* A person is stored when a recognised decision-making title is found next
  to their name (evidence quotes the window), or when an address is
  attributed to their name.
* Pattern-derived addresses are never produced here. They live behind an
  explicit opt-in (:func:`apply_pattern_inference`) and always come back
  INFERRED with the observed sample recorded as evidence.
* Website content is treated as untrusted text: it is only matched against
  these regexes, never executed or interpreted.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from urllib.parse import unquote

from app.contacts.roles import iter_role_matches, match_role_tier
from app.database.dedup import normalize_address, normalize_domain, normalize_name
from app.models import Business, Confidence, EmailStatus
from app.outreach.compliance import is_valid_email, normalize_email

# Context window radius for evidence and for attributing an email to a
# nearby person.
EVIDENCE_CHARS = 90
# Radius used when looking for a person's name near a mailto: link.
HTML_ATTRIBUTION_CHARS = 300
# Radius used when attaching a plain-text email to a nearby person; an
# address further away than this is only ever a generic mailbox, not
# evidence that a specific person owns it.
ATTRIBUTION_CHARS = 60
# Radius around a role occurrence when searching for a person's name on
# the same (possibly enormous) physical line. Flattened pages can put the
# whole document on one line, so an unbounded "same line" search would
# attribute a role to whatever name-shaped phrase appears first in the
# page header — e.g. a marketing slogan thousands of characters away.
NAME_NEAR_ROLE_CHARS = 80
# Stored evidence is normalized and truncated (same spirit as signals).
EVIDENCE_LIMIT = 240
TITLE_LIMIT = 80

_EMAIL_RE = re.compile(r"\b([A-Za-z0-9._%+-]+)@([A-Za-z0-9.-]+\.[A-Za-z]{2,24})\b")
_MAILTO_RE = re.compile(r"mailto:([^\"'?\s>]+)", re.I)
# Two or three capitalized words: "Jane Roe", "Jane Roe-Roe". A surname
# may also be a single-capital particle form ("O'Neil", "Conor O'Sullivan").
# The name must not span a line break ("Our Team\nJane" is not a person).
_WORD = r"(?:[A-Z][a-z]+(?:[-][A-Za-z]+|['’][A-Z][a-z]+)?|[A-Z]['’][A-Za-z]+)"
_NAME_RE = re.compile(rf"\b({_WORD}(?:[ \t]+{_WORD}){{1,2}})\b")
# Shouting headers: "JANE DOE".
_ALLCAPS_NAME_RE = re.compile(r"\b([A-Z]{2,}(?:[ \t]+[A-Z]{2,}){1,2})\b")
# Possessive brand/tagline phrases ("Austin's Favorite Aveda", "AVA's Best"): a
# lowercase-lead token ending in the possessive clitic marks marketing copy,
# not a person. Internal apostrophe surnames ("O'Neil", "Conor O'Sullivan")
# start with an uppercase letter after the apostrophe and are unaffected.
_POSSESSIVE_TOKEN_RE = re.compile(r"\b[a-z]+['\u2019]s\b", re.I)

# Reserved/placeholder domains (RFC 2606) can never be real mail targets.
_PLACEHOLDER_DOMAIN_SUFFIXES = (".test", ".example", ".invalid", ".localhost")
# Local parts that are template placeholders, not addresses.
_PLACEHOLDER_LOCALS = frozenset(
    {
        "yourname",
        "your-email",
        "your_email",
        "email",
        "name",
        "firstname",
        "lastname",
        "username",
        "domain",
        "first.last",
        "insert",
    }
)
# Navigation/marketing labels that a naive "Capitalized Words" regex picks
# up but that are never person names.
_LABEL_STOPWORDS = frozenset(
    {
        "contact us",
        "about us",
        "our team",
        "meet the team",
        "get in touch",
        "book now",
        "learn more",
        "read more",
        "send message",
        "view all",
        "see more",
        "our story",
        "the team",
        "quick links",
        "follow us",
        "privacy policy",
        "terms of service",
        "contact info",
        "contact information",
        "front desk",
        "guest services",
        "customer service",
        "site map",
        "home page",
        "our services",
        "book online",
        "gift cards",
        "special offers",
        "walk ins welcome",
        "now hiring",
        "join us",
    }
)

# Preference order for choosing between duplicate observations of the same
# person (better evidence wins; INVALID sinks).
_STATUS_PREFERENCE = {
    EmailStatus.VERIFIED: 0,
    EmailStatus.INFERRED: 1,
    EmailStatus.UNKNOWN: 2,
    EmailStatus.INVALID: 3,
}


# Rejection reasons reported for accounting only. Rejected values never
# become contacts and are never logged; only counts leave this module.
REASON_INVALID = "invalid_or_placeholder"
REASON_INSUFFICIENT_ATTRIBUTION = "insufficient_attribution"

_REJECTION_LABELS = {
    REASON_INVALID: "invalid/placeholder",
    REASON_INSUFFICIENT_ATTRIBUTION: "insufficient attribution",
}


@dataclass(frozen=True)
class Candidate:
    """One extracted decision-maker/contact candidate (pre-persistence)."""

    full_name: str = ""
    title: str = ""
    role_tier: int = 6
    email: str = ""
    email_status: EmailStatus = EmailStatus.UNKNOWN
    confidence: Confidence = Confidence.UNKNOWN
    source_url: str = ""
    evidence: str = ""


@dataclass(frozen=True)
class ExtractionReport:
    """Extraction result plus evidence-accounting counters.

    ``rejected`` counts distinct ``(page_url, email)`` observations that
    were dropped before persistence: placeholder/invalid addresses and
    addresses with insufficient attribution evidence. Counts are safe to
    display or log; the rejected addresses themselves are not.
    """

    candidates: tuple[Candidate, ...] = ()
    rejected: int = 0
    rejected_by_reason: Mapping[str, int] = field(default_factory=dict)


def rejection_note(counts: Mapping[str, int]) -> str:
    """Privacy-safe operator note describing rejected observations."""
    total = sum(counts.values())
    if not total:
        return ""
    parts = ", ".join(
        f"{count} {_REJECTION_LABELS.get(reason, reason)}"
        for reason, count in sorted(counts.items())
    )
    return f"{total} published address(es) rejected ({parts})"


def _valid_email(raw: str) -> bool:
    """Placeholder-safe validity check for a discovered address."""
    email = normalize_email(unquote(raw))
    if not is_valid_email(email):
        return False
    local, _, domain = email.partition("@")
    if local in _PLACEHOLDER_LOCALS:
        return False
    if domain.endswith(_PLACEHOLDER_DOMAIN_SUFFIXES):
        return False
    return True


def _same_or_subdomain(host: str, base: str) -> bool:
    """True when ``host`` is ``base`` or a subdomain of it."""
    return bool(host and base) and (host == base or host.endswith("." + base))


def _domain_anchor(business: Business) -> str:
    """The recorded domain is the trust anchor (never the landing host)."""
    return normalize_domain(business.domain) or normalize_domain(business.website)


def _locality_tokens(business: Business) -> tuple[str, ...]:
    """Location evidence that may corroborate an off-domain address.

    A normalized city (3+ chars) and, when the street address carries a
    house number, ``"<number> <first street word>"`` (e.g. ``"208 colorado"``).
    """
    tokens: list[str] = []
    city = normalize_name(business.city)
    if len(city) >= 3:
        tokens.append(city)
    parts = normalize_address(business.address).split()
    for index, part in enumerate(parts[:-1]):
        if part.isdigit() and parts[index + 1].isalpha():
            tokens.append(f"{part} {parts[index + 1]}")
            break
    return tuple(tokens)


def _locality_matches(evidence: str, business: Business) -> bool:
    tokens = _locality_tokens(business)
    if not tokens:
        return False
    haystack = f" {normalize_name(evidence)} "
    return any(f" {token} " in haystack for token in tokens)


def _is_attributable(
    email: str,
    *,
    evidence: str,
    business: Business,
    page_url: str,
) -> bool:
    """Decide whether an observed address belongs to this business.

    Accepted when, in order:

    1. the mailbox domain equals/is a subdomain of the recorded business
       domain (canonical ownership);
    2. the page host equals/is a subdomain of the recorded business domain
       (the business's own site published an alternate brand domain);
    3. the observation's evidence window names the business's city or its
       house-number + street (the redirected/alternate page is genuinely
       about this location).

    Everything else - including a sibling chain's locations index that
    merely happens to publish real addresses - is rejected.
    """
    anchor = _domain_anchor(business)
    email_domain = email.rpartition("@")[2]
    if _same_or_subdomain(email_domain, anchor):
        return True
    page_host = normalize_domain(page_url)
    if _same_or_subdomain(page_host, anchor):
        return True
    return _locality_matches(evidence, business)


def _excerpt(text: str, *, limit: int = EVIDENCE_LIMIT) -> str:
    return " ".join(text.split())[:limit]


def _window(text: str, start: int, end: int, radius: int) -> tuple[str, int]:
    lo = max(0, start - radius)
    hi = min(len(text), end + radius)
    return text[lo:hi], lo


def _is_person_name(candidate: str, *, business_names: set[str]) -> bool:
    norm = normalize_name(candidate)
    if not norm or norm in business_names:
        return False
    if norm in _LABEL_STOPWORDS:
        return False
    # A recognized role title ("Spa Owner") is not a person name.
    if match_role_tier(candidate) is not None:
        return False
    # Possessive brand/tagline phrases are never person names.
    if _POSSESSIVE_TOKEN_RE.search(candidate):
        return False
    return True


def _line_span(text: str, pos: int) -> tuple[int, int]:
    """Byte range of the line containing ``pos`` (newline-delimited)."""
    lo = text.rfind("\n", 0, pos) + 1
    hi = text.find("\n", pos)
    if hi == -1:
        hi = len(text)
    return lo, hi


def _find_name(window: str, *, business_names: set[str]) -> tuple[str, int] | None:
    """Return ``(name, offset-in-window)`` for the first plausible name."""
    for pattern in (_NAME_RE, _ALLCAPS_NAME_RE):
        for match in pattern.finditer(window):
            name = match.group(1)
            if _is_person_name(name, business_names=business_names):
                return name, match.start(1)
    return None


def _title_tier_line(
    text: str,
    role_match: re.Match[str],
    *,
    business_names: set[str],
) -> tuple[str, str, int | None]:
    """Resolve a role occurrence to a person using same-line evidence first.

    Returns ``(name, title, name_position)``. A name is only accepted when
    it sits on the same line as the role, or when a generic role label
    ("Owner", "CEO") is immediately followed by the person's name line -
    the common "label then person" block. This prevents attributing a role
    to whichever name happens to appear first in a window.
    """
    line_lo, line_hi = _line_span(text, role_match.start())
    line = text[line_lo:line_hi]

    # 1. Name and role on the same line ("Jane Roe, Owner"). Flattened
    # pages can be one enormous physical line, so the search stays inside
    # a neighborhood of the role occurrence: a name thousands of
    # characters away in the page header is never attributed to the role.
    region_lo = max(line_lo, role_match.start() - NAME_NEAR_ROLE_CHARS)
    region_hi = min(line_hi, role_match.end() + NAME_NEAR_ROLE_CHARS)
    region = text[region_lo:region_hi]
    same_line = _find_name(region, business_names=business_names)
    if same_line is not None:
        name, offset = same_line
        return name, _excerpt(region, limit=TITLE_LIMIT), region_lo + offset

    # 2. Generic role label followed by a name line ("Owner\nJane Roe").
    label = line.strip().strip(":").strip()
    hit = _find_name(label, business_names=business_names)
    if hit is not None and normalize_name(label) == normalize_name(hit[0]):
        # The line is just a person's name: the role belongs elsewhere.
        return "", _excerpt(line, limit=TITLE_LIMIT), None
    if len(label.split()) > 4:
        return "", _excerpt(line, limit=TITLE_LIMIT), None
    offset = line_hi + 1
    for chunk in text[offset : offset + 200].split("\n"):
        candidate = chunk.strip()
        hit = _find_name(candidate, business_names=business_names)
        if hit is not None:
            return (
                hit[0],
                _excerpt(line, limit=TITLE_LIMIT),
                offset + hit[1],
            )
        offset += len(chunk) + 1
    return "", _excerpt(line, limit=TITLE_LIMIT), None


def _raw_emails(text: str) -> list[tuple[str, int]]:
    """All literal address-shaped observations with their match positions."""
    return [
        (normalize_email(f"{match.group(1)}@{match.group(2)}"), match.start())
        for match in _EMAIL_RE.finditer(text)
    ]


def _raw_mailtos(html: str) -> list[tuple[str, int]]:
    return [
        (
            normalize_email(
                unquote(match.group(1)).split("?")[0].strip().strip("<>")
            ),
            match.start(),
        )
        for match in _MAILTO_RE.finditer(html)
    ]


def _attributable_observations(
    observations: list[tuple[str, int]],
    body: str,
    *,
    business: Business,
    page_url: str,
    radius: int,
    rejected: dict[str, str],
) -> list[tuple[str, int]]:
    """Keep only valid, attributable observations; record the rest.

    Rejections are keyed by normalized email so repeated mentions on one
    page count once. The values never leave this module as data - only the
    reason counts are reported.
    """
    kept: list[tuple[str, int]] = []
    for email, pos in observations:
        if not _valid_email(email):
            rejected.setdefault(email, REASON_INVALID)
            continue
        window, _ = _window(body, pos, pos, radius)
        if not _is_attributable(
            email, evidence=window, business=business, page_url=page_url
        ):
            rejected.setdefault(email, REASON_INSUFFICIENT_ATTRIBUTION)
            continue
        kept.append((email, pos))
    return kept


def _title_at(text: str, match: re.Match[str]) -> str:
    """Best-effort title string: the source line containing the role match."""
    lo = text.rfind("\n", 0, match.start()) + 1
    hi = text.find("\n", match.end())
    if hi == -1:
        hi = len(text)
    line = _excerpt(text[lo:hi], limit=TITLE_LIMIT)
    if match.group(0) not in line:
        # Minified source: fall back to a window centred on the match.
        window, _ = _window(text, match.start(), match.end(), TITLE_LIMIT // 2)
        line = _excerpt(window, limit=TITLE_LIMIT)
    return line or _excerpt(match.group(0), limit=TITLE_LIMIT)


def _extract_page(
    page: object, business: Business
) -> tuple[list[Candidate], set[str], dict[str, str]]:
    """Extract candidates from one fetched page.

    Returns ``(candidates, attributed_emails, rejected)`` so callers can
    drop generic rows for addresses already tied to a person and account
    for addresses rejected for insufficient evidence.
    """
    url = str(getattr(page, "url", "") or "")
    text = str(getattr(page, "text", "") or "")
    html = str(getattr(page, "html", "") or "")
    business_names = {normalize_name(business.name)}

    rejected: dict[str, str] = {}
    text_emails = (
        _attributable_observations(
            _raw_emails(text),
            text,
            business=business,
            page_url=url,
            radius=EVIDENCE_CHARS,
            rejected=rejected,
        )
        if text
        else []
    )
    html_mailtos = (
        _attributable_observations(
            _raw_mailtos(html),
            html,
            business=business,
            page_url=url,
            radius=HTML_ATTRIBUTION_CHARS,
            rejected=rejected,
        )
        if html
        else []
    )
    # An address observed elsewhere on the same page with valid evidence is
    # not rejected, even if a weaker mention lacked it.
    accepted_emails = {email for email, _ in text_emails}
    accepted_emails.update(email for email, _ in html_mailtos)
    for email in accepted_emails:
        rejected.pop(email, None)
    candidates: list[Candidate] = []
    attributed: set[str] = set()

    # --- people: role title + name, then an address attributed to them ----
    claimed: list[tuple[int, int]] = []
    people: list[tuple[int, str, str, int]] = []  # tier, name, title, anchor
    for tier, role_match in iter_role_matches(text):
        start, end = role_match.start(), role_match.end()
        if any(lo <= start < hi for lo, hi in claimed):
            continue
        name, title, name_pos = _title_tier_line(
            text, role_match, business_names=business_names
        )
        # Claim only the region this occurrence actually describes: the
        # person's own name plus the role text. Claiming a fixed forward
        # span would swallow the *next* person's entry on a stacked team
        # page ("Sam Lee, Founder\nsam@...\nJane Roe, Owner").
        claim_lo = name_pos if name_pos is not None else start
        claimed.append((claim_lo, max(end, claim_lo) + 1))
        people.append((tier, name, title, claim_lo))

    anchors = [anchor for _, _, _, anchor in people]

    for tier, name, title, anchor in people:
        # Attribute an address: same-line proximity first, then a short
        # radius, then a mailto: link next to the person's name. An address
        # is only ever attributed to its *nearest* person so a neighbour's
        # mailbox is never inherited.
        email = ""
        same_line_email, same_line_distance = "", 0
        nearby_email, nearby_distance = "", 0
        for candidate_email, pos in text_emails:
            span_lo, span_hi = _line_span(text, pos)
            distance = abs(pos - anchor)
            if span_lo <= anchor < span_hi:
                if not same_line_email or distance < same_line_distance:
                    same_line_email, same_line_distance = candidate_email, distance
                continue
            if distance > ATTRIBUTION_CHARS:
                continue
            # Nearest person wins: only claim it when no other person is
            # closer to this address.
            nearest = min(anchors, key=lambda other: abs(pos - other))
            if nearest != anchor:
                continue
            lo = max(0, anchor - ATTRIBUTION_CHARS)
            hi = min(len(text), anchor + ATTRIBUTION_CHARS)
            if "\n\n" in text[lo:hi]:
                continue
            if not nearby_email or distance < nearby_distance:
                nearby_email, nearby_distance = candidate_email, distance
        email = same_line_email or nearby_email
        if not email and html and name:
            for candidate_email, pos in html_mailtos:
                lo = max(0, pos - HTML_ATTRIBUTION_CHARS)
                hi = pos + HTML_ATTRIBUTION_CHARS
                if name in html[lo:hi]:
                    email = candidate_email
                    break
        if email:
            attributed.add(email)

        window_text, _ = _window(text, anchor, anchor, EVIDENCE_CHARS)
        evidence = _excerpt(window_text)
        if email:
            # Always record exactly what was observed, even when the quote
            # already happens to contain the address.
            evidence = _excerpt(f"{evidence} | email observed: {email}")
        candidates.append(
            Candidate(
                full_name=name,
                title=title,
                role_tier=tier,
                email=email,
                email_status=(
                    EmailStatus.VERIFIED if email else EmailStatus.UNKNOWN
                ),
                confidence=Confidence.VERIFIED,
                source_url=url,
                evidence=evidence,
            )
        )

    # --- generic fallback: published addresses not tied to a person -------
    seen_emails: set[str] = set()
    for email, pos in text_emails:
        if email in attributed or email in seen_emails:
            continue
        seen_emails.add(email)
        lo, hi = max(0, pos - EVIDENCE_CHARS), pos + EVIDENCE_CHARS
        candidates.append(
            Candidate(
                full_name="",
                title="General business contact",
                role_tier=6,
                email=email,
                email_status=EmailStatus.VERIFIED,
                confidence=Confidence.VERIFIED,
                source_url=url,
                evidence=_excerpt(text[lo:hi]),
            )
        )
    for email, pos in html_mailtos:
        if email in attributed or email in seen_emails:
            continue
        seen_emails.add(email)
        lo = max(0, pos - HTML_ATTRIBUTION_CHARS)
        hi = pos + HTML_ATTRIBUTION_CHARS
        candidates.append(
            Candidate(
                full_name="",
                title="General business contact",
                role_tier=6,
                email=email,
                email_status=EmailStatus.VERIFIED,
                confidence=Confidence.VERIFIED,
                source_url=url,
                evidence=_excerpt(html[lo:hi]),
            )
        )
    return candidates, attributed, rejected


def _better(a: Candidate, b: Candidate) -> Candidate:
    """Pick the stronger of two observations of the same person."""
    if _STATUS_PREFERENCE[a.email_status] != _STATUS_PREFERENCE[b.email_status]:
        if _STATUS_PREFERENCE[a.email_status] < _STATUS_PREFERENCE[b.email_status]:
            return a
        return b
    # Same status: prefer the one carrying an address, then the better tier.
    if bool(a.email) != bool(b.email):
        return a if a.email else b
    return a if a.role_tier <= b.role_tier else b


def merge_candidates(candidates: list[Candidate]) -> list[Candidate]:
    """Deduplicate across pages.

    Named people merge by normalized name (best observation wins, tiers
    take the lowest value seen); generic mailboxes dedupe by normalized
    email; a generic row disappears when its address is attributed to a
    person elsewhere on the site.
    """
    named: dict[str, Candidate] = {}
    attributed_emails: set[str] = set()
    for candidate in candidates:
        if not candidate.full_name:
            continue
        if candidate.email:
            attributed_emails.add(candidate.email)
        key = normalize_name(candidate.full_name)
        if key in named:
            named[key] = _better(named[key], candidate)
        else:
            named[key] = candidate

    generics: dict[str, Candidate] = {}
    for candidate in candidates:
        if candidate.full_name or not candidate.email:
            continue
        if candidate.email in attributed_emails:
            continue
        if candidate.email in generics:
            generics[candidate.email] = _better(
                generics[candidate.email], candidate
            )
        else:
            generics[candidate.email] = candidate

    return list(named.values()) + list(generics.values())


def apply_pattern_inference(
    candidates: list[Candidate], *, domain: str
) -> list[Candidate]:
    """Opt-in: derive INFERRED addresses for named people from an observed
    site pattern.

    A derivation only happens when the site already publishes at least one
    ``first.last@domain`` style address (the observed sample is recorded as
    evidence). Derived addresses are always INFERRED and are kept separate
    from observed (VERIFIED) results. Disabled by default via
    ``contacts_pattern_inference``.
    """
    domain = normalize_domain(domain)
    if not domain:
        return candidates

    sample = ""
    for candidate in candidates:
        local, _, mail_domain = candidate.email.partition("@")
        if mail_domain == domain and re.fullmatch(r"[a-z]{2,}\.[a-z]{2,}", local):
            sample = candidate.email
            break
    if not sample:
        return candidates

    known = {c.email for c in candidates if c.email}
    result: list[Candidate] = []
    for candidate in candidates:
        if not candidate.full_name or candidate.email:
            result.append(candidate)
            continue
        parts = candidate.full_name.replace("-", " ").split()
        if len(parts) < 2:
            result.append(candidate)
            continue
        derived = normalize_email(f"{parts[0]}.{parts[-1]}@{domain}")
        if derived in known or not is_valid_email(derived):
            result.append(candidate)
            continue
        known.add(derived)
        # Replace the addressless observation instead of creating a second
        # identity for the same person: the derived address stays INFERRED
        # and never inherits the VERIFIED label of an observed address.
        result.append(
            replace(
                candidate,
                email=derived,
                email_status=EmailStatus.INFERRED,
                confidence=Confidence.INFERRED,
                evidence=_excerpt(
                    f"{candidate.evidence} | address derived from observed "
                    f"pattern '{sample}' (first.last); not published — "
                    f"requires review"
                ),
            )
        )
    return result


def extract_contacts_with_report(
    pages: Sequence[object], business: Business
) -> ExtractionReport:
    """Extract contacts and reconcile rejected observations.

    Rejections are deduplicated by ``(page_url, email)``: a mailbox repeated
    on one page counts once, while the same mailbox on two pages counts
    twice. This keeps the totals reconcilable with per-page processing.
    """
    all_candidates: list[Candidate] = []
    seen: set[tuple[str, str]] = set()
    counts: dict[str, int] = {}
    for page in pages:
        page_candidates, _attributed, page_rejected = _extract_page(page, business)
        all_candidates.extend(page_candidates)
        page_url = str(getattr(page, "url", "") or "")
        for email, reason in page_rejected.items():
            key = (page_url, email)
            if key in seen:
                continue
            seen.add(key)
            counts[reason] = counts.get(reason, 0) + 1
    return ExtractionReport(
        candidates=tuple(merge_candidates(all_candidates)),
        rejected=len(seen),
        rejected_by_reason=counts,
    )


def extract_contacts(
    pages: Sequence[object], business: Business
) -> list[Candidate]:
    """Extract and merge contact candidates from fetched pages."""
    return list(extract_contacts_with_report(pages, business).candidates)


__all__ = [
    "Candidate",
    "ExtractionReport",
    "apply_pattern_inference",
    "extract_contacts",
    "extract_contacts_with_report",
    "merge_candidates",
    "rejection_note",
]
