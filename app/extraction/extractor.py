"""Rule-based signal extraction from page text and discovery metadata.

Every extracted signal carries evidence, a confidence level and a source URL
so downstream scoring can stay grounded in verifiable facts.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from app.config.defaults import load_categories, normalize_category
from app.database.repository import utc_now
from app.models import Business, Confidence, Location, Signal, SignalCategory

EVIDENCE_CONTEXT_CHARS = 60

_NEGATION_RE = re.compile(
    r"\b(?:no|not|never|without|cannot|can'?t|don'?t|doesn'?t|isn'?t|aren'?t|won'?t)\b",
    re.IGNORECASE,
)
_SENTENCE_RE = re.compile(r"[.!?:;\n]")


def _negation_active(prefix: str) -> bool:
    """True when the closest negation before a match has no sentence break.

    Only the trailing ``EVIDENCE_CONTEXT_CHARS`` characters are considered, so
    a negation in an earlier sentence never suppresses a later positive match.
    """
    last = list(_NEGATION_RE.finditer(prefix))
    if not last:
        return False
    return _SENTENCE_RE.search(prefix[last[-1].end() :]) is None


def extract_signals(
    rules: list[dict[str, Any]],
    text: str,
    *,
    source_url: str,
    source_type: str = "website",
    business_id: int = 0,
    observed_at: str = "",
) -> list[Signal]:
    """Apply deterministic regex rules to page text, first match per rule."""
    if not text or not rules:
        return []
    observed = observed_at or utc_now()
    signals: list[Signal] = []
    for rule in rules:
        pattern = re.compile(str(rule["pattern"]), re.IGNORECASE)
        match = None
        for candidate in pattern.finditer(text):
            prefix_start = max(0, candidate.start() - EVIDENCE_CONTEXT_CHARS)
            if _negation_active(text[prefix_start : candidate.start()]):
                continue
            match = candidate
            break
        if match is None:
            continue
        start = max(0, match.start() - EVIDENCE_CONTEXT_CHARS)
        end = min(len(text), match.end() + EVIDENCE_CONTEXT_CHARS)
        evidence = " ".join(text[start:end].split())
        signals.append(
            Signal(
                business_id=business_id,
                category=SignalCategory(str(rule["category"])),
                key=str(rule["key"]),
                value=match.group(0).strip(),
                evidence=evidence,
                confidence=Confidence(str(rule["confidence"])),
                source_url=source_url,
                source_type=source_type,
                observed_at=observed,
            )
        )
    return signals


def metadata_signals(
    business: Business,
    locations: Sequence[Location],
    *,
    categories_config: dict[str, Any] | None = None,
) -> list[Signal]:
    """Verifiable facts implied by the discovery record itself."""
    if categories_config is None:
        categories_config = load_categories()
    appointment_set = {
        str(c).strip().lower()
        for c in categories_config.get("target_categories", {}).get("exact", [])
    }
    observed = utc_now()
    signals: list[Signal] = []

    category = normalize_category(business.category or "", categories_config)
    if category and category in appointment_set:
        signals.append(
            Signal(
                business_id=business.id or 0,
                category=SignalCategory.SCALE,
                key="appointment_based",
                value=business.category,
                evidence=f"Category '{business.category}' is appointment-based",
                confidence=Confidence.VERIFIED,
                source_url=business.source_url,
                source_type="discovery",
                observed_at=observed,
            )
        )

    if len(locations) >= 2:
        signals.append(
            Signal(
                business_id=business.id or 0,
                category=SignalCategory.SCALE,
                key="multiple_locations",
                value=str(len(locations)),
                evidence=(
                    f"{len(locations)} locations recorded from "
                    f"{business.source or 'discovery'}"
                ),
                confidence=Confidence.VERIFIED,
                source_url=locations[0].source_url or business.source_url,
                source_type="discovery",
                observed_at=observed,
            )
        )
    return signals


__all__ = ["extract_signals", "metadata_signals"]
