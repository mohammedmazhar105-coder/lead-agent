"""Deterministic validation of AI-proposed claims against recorded evidence.

An AI claim is only *grounded* when three independent checks pass:

1. **Citation** - the claim cites exactly one allowed signal key (either in
   parentheses, as instructed, or as a bare verbatim key). Claims with no
   citation, or citing an unknown / multiple keys, are unsupported.
2. **Non-contradiction** - the clause containing the citation must not negate
   the cited capability ("no online booking (online_booking)"). Presence of a
   citation alone is never taken as agreement.
3. **Support** - the claim must share a substantive word with the cited
   signal's key or recorded evidence after a narrow English inflection
   normalization (plural/verb endings only). Words that merely share a prefix
   ("contactless" vs "contact") never establish support.

Anything failing a check is reported as a flagged (ungrounded) claim; it is
never silently dropped.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from app.models import Signal

_MIN_TOKEN_LEN = 4

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_CITATION_RE = re.compile(r"\(([^()]*)\)")
_NEGATION_RE = re.compile(
    r"\b(?:no|not|never|without|lacks?|lacking|missing|absent|unavailable|"
    r"none|cannot|can'?t|don'?t|doesn'?t|isn'?t|aren'?t|won'?t|didn'?t|"
    r"nothing|nobody|nowhere)\b",
    re.IGNORECASE,
)
_CLAUSE_BREAK = ".,;!?\n"

# Generic words that carry no discriminating signal; excluded from support
# matching so any single claim cannot match any single evidence line.
_STOPWORDS = frozenset(
    {
        "that", "this", "these", "those", "they", "them", "their", "there",
        "have", "has", "had", "your", "yours", "with", "will", "would",
        "should", "could", "need", "needs", "must", "also", "more", "most",
        "than", "then", "when", "what", "which", "while", "about", "across",
        "because", "being", "been", "were", "was", "are", "and", "but", "for",
        "the", "into", "over", "only", "from", "such", "very", "much", "many",
        "some", "each", "other", "others", "make", "makes", "making", "add",
        "adds", "adding", "reduce", "reduces", "improve", "improves",
        "support", "supports", "help", "helps", "provide", "provides",
    }
)


def _tokens(text: str) -> set[str]:
    return {
        token
        for token in _TOKEN_RE.findall(text.lower())
        if len(token) >= _MIN_TOKEN_LEN and token not in _STOPWORDS
    }


def _norm(key: str) -> str:
    return " ".join(_TOKEN_RE.findall(key.lower()))


# A small, closed set of English inflection suffixes. Only these are removed,
# and never down to fewer than ``_MIN_TOKEN_LEN`` characters, so distinct words
# that merely share a prefix ("contactless" / "contact", "bookkeeping" / "book")
# are never conflated.
_STEM_SUFFIXES = ("ing", "ed", "s")


def _stem(token: str) -> str:
    """Fold common inflections so 'services' matches 'service'.

    Stems are derived by repeatedly removing only the suffixes in
    ``_STEM_SUFFIXES`` while the remainder stays at least ``_MIN_TOKEN_LEN``
    long. This is deliberately narrow: it unifies plurals and simple verb forms
    but leaves unrelated prefix-sharing words distinct.
    """
    changed = True
    while changed:
        changed = False
        for suffix in _STEM_SUFFIXES:
            if token.endswith(suffix) and len(token) - len(suffix) >= _MIN_TOKEN_LEN:
                token = token[: -len(suffix)]
                changed = True
                break
    return token


def _overlaps(claim_tokens: set[str], target_tokens: set[str]) -> bool:
    """True only when a claim word and a target word share the same stem."""
    claim_stems = {_stem(token) for token in claim_tokens}
    target_stems = {_stem(token) for token in target_tokens}
    return bool(claim_stems & target_stems)


def _key_pattern(normalized_key: str) -> str:
    parts = [re.escape(part) for part in normalized_key.split()]
    body = r"[ _]+".join(parts)
    return rf"(?<![a-z0-9_]){body}(?![a-z0-9_])"


def _find_citations(
    claim: str, allowed: dict[str, str]
) -> list[tuple[str, str]]:
    """Return ``(key, matched_text)`` for each distinct cited key, in order."""
    found: list[tuple[str, str]] = []
    seen: set[str] = set()

    for match in _CITATION_RE.finditer(claim):
        inner = _norm(match.group(1))
        for key, normalized in allowed.items():
            if normalized and inner == normalized and key not in seen:
                found.append((key, match.group(0)))
                seen.add(key)

    for key, normalized in allowed.items():
        if not normalized or key in seen:
            continue
        found_match = re.search(_key_pattern(normalized), claim, re.IGNORECASE)
        if found_match:
            found.append((key, found_match.group(0)))
            seen.add(key)

    return found


def _clause_containing(text: str, needle: str) -> str:
    index = text.lower().find(needle.lower())
    if index == -1:
        return text
    start = max(text.rfind(boundary, 0, index) for boundary in _CLAUSE_BREAK)
    candidates = [
        position
        for boundary in _CLAUSE_BREAK
        if (position := text.find(boundary, index + len(needle))) != -1
    ]
    end = min(candidates) if candidates else len(text)
    return text[start + 1 : end]


def validate_claims(
    claims: Sequence[str],
    *,
    signals: Sequence[Signal],
) -> tuple[list[str], list[str]]:
    """Split claims into ``(grounded, flagged)`` against recorded signals.

    ``grounded`` keeps the original claim strings that passed all checks.
    ``flagged`` keeps the original strings that did not (uncited, ambiguous,
    contradictory, or unsupported), preserving order.
    """
    by_key: dict[str, Signal] = {}
    for signal in signals:
        by_key.setdefault(signal.key, signal)
    allowed = {key: _norm(key) for key in by_key}

    grounded: list[str] = []
    flagged: list[str] = []

    for claim in claims:
        text = str(claim)
        citations = _find_citations(text, allowed)
        if len(citations) != 1:
            flagged.append(text)
            continue
        key, matched = citations[0]
        signal = by_key[key]
        if _NEGATION_RE.search(_clause_containing(text, matched)):
            flagged.append(text)
            continue
        target = _tokens(signal.evidence) | _tokens(key)
        if target:
            stripped = _CITATION_RE.sub(" ", text)
            if not _overlaps(_tokens(stripped), target):
                flagged.append(text)
                continue
        grounded.append(text)

    return grounded, flagged


__all__ = ["validate_claims"]
