"""Lead scoring engine: evidence → facts → points → classification.

All scoring parameters (component weights, bands, confidence multipliers)
come from ``app/config/defaults/scoring.json``; this module only applies them.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.config.defaults import load_categories, load_scoring, normalize_category
from app.config.settings import Settings
from app.database.repository import Repository, utc_now
from app.models import (
    Business,
    Classification,
    Confidence,
    LeadScore,
    Location,
    ScoreContribution,
    Signal,
)

_CONFIDENCE_RANK = {
    Confidence.UNKNOWN: 0,
    Confidence.INFERRED: 1,
    Confidence.VERIFIED: 2,
}


@dataclass(frozen=True)
class Fact:
    """A boolean fact with its confidence and evidence."""

    value: bool = True
    confidence: Confidence = Confidence.VERIFIED
    evidence: str = ""


def _round_half_up(value: float) -> int:
    import math

    return int(math.floor(value + 0.5))


def build_facts(
    business: Business,
    locations: list[Location],
    signals: list[Signal],
    *,
    categories_config: dict[str, Any],
    scoring_config: dict[str, Any] | None = None,
) -> dict[str, Fact]:
    """Derive every scoring fact from verifiable evidence only."""
    scoring = scoring_config if scoring_config is not None else load_scoring()
    facts: dict[str, Fact] = {}

    category = normalize_category(business.category or "", categories_config)
    targets = categories_config.get("target_categories", {})
    exact = {str(c).strip().lower() for c in targets.get("exact", [])}
    related = {str(c).strip().lower() for c in targets.get("related", [])}
    supported = {str(c).strip().upper() for c in categories_config.get("supported_countries", [])}

    if category and category in exact:
        facts["target_category_exact"] = Fact(
            True,
            Confidence.VERIFIED,
            f"Category '{business.category}' is a target category",
        )
    elif category and category in related:
        facts["target_category_related"] = Fact(
            True,
            Confidence.VERIFIED,
            f"Category '{business.category}' is an adjacent target category",
        )

    if business.country and business.country.strip().upper() in supported:
        facts["country_supported"] = Fact(
            True, Confidence.VERIFIED, f"Country {business.country.strip().upper()} is supported"
        )

    if business.website:
        facts["has_website"] = Fact(True, Confidence.VERIFIED, f"Website {business.website}")

    if business.phone or business.address:
        facts["has_contact"] = Fact(
            True, Confidence.VERIFIED, "Phone or address on record"
        )

    if len(locations) >= 2:
        facts["multiple_locations"] = Fact(
            True, Confidence.VERIFIED, f"{len(locations)} locations on record"
        )

    # Signal-derived facts (strongest confidence wins per fact).
    signal_to_fact: dict[str, str] = {}
    for fact_name, signal_keys in scoring.get("signal_to_fact", {}).items():
        for signal_key in signal_keys:
            signal_to_fact[signal_key] = fact_name

    best: dict[str, Signal] = {}
    for signal in signals:
        fact_name = signal_to_fact.get(signal.key, signal.key)
        current = best.get(fact_name)
        if current is None or _CONFIDENCE_RANK[signal.confidence] > (
            _CONFIDENCE_RANK[current.confidence]
        ):
            best[fact_name] = signal

    for fact_name, signal in best.items():
        if fact_name in facts:
            continue
        facts[fact_name] = Fact(
            True,
            signal.confidence,
            signal.evidence or f"Signal '{signal.key}' observed",
        )
    return facts


def classify(total: int, scoring_config: dict[str, Any]) -> Classification:
    """Map a total score (0-100) to its configured classification band."""
    clamped = max(0, min(100, total))
    for band in scoring_config.get("bands", []):
        if int(band["min"]) <= clamped <= int(band["max"]):
            return Classification(str(band["classification"]))
    raise ValueError(f"no scoring band covers total {total}")


def compute_score(
    facts: dict[str, Fact],
    scoring_config: dict[str, Any],
    *,
    business_id: int,
    scored_at: str = "",
) -> LeadScore:
    """Apply component rules to facts, capped and confidence-weighted."""
    component_max = int(scoring_config.get("component_max", 25))
    multipliers = scoring_config.get("confidence_multipliers", {})
    component_rules = scoring_config.get("components_rules", {})

    contributions: list[ScoreContribution] = []
    totals: dict[str, int] = {}

    for component in scoring_config.get("components", []):
        raw = 0.0
        for rule in component_rules.get(component, []):
            fact = facts.get(str(rule["fact"]))
            if fact is None or not fact.value:
                continue
            multiplier = float(multipliers.get(str(fact.confidence), 0.0))
            points = float(rule["points"]) * multiplier
            raw += points
            contributions.append(
                ScoreContribution(
                    component=component,
                    key=str(rule["fact"]),
                    label=str(rule["label"]),
                    points=points,
                    confidence=fact.confidence,
                    evidence=fact.evidence,
                )
            )
        totals[component] = min(component_max, _round_half_up(raw))

    total = sum(totals.values())
    return LeadScore(
        business_id=business_id,
        total=total,
        classification=classify(total, scoring_config),
        fit=totals.get("fit", 0),
        complexity=totals.get("complexity", 0),
        automation=totals.get("automation", 0),
        buying=totals.get("buying", 0),
        contributions=tuple(contributions),
        scored_at=scored_at,
    )


def score_business(
    repository: Repository,
    business_id: int,
    settings: Settings,
) -> LeadScore:
    """Score a stored business from its evidence and persist the result."""
    business = repository.get_business(business_id)
    if business is None:
        raise LookupError(f"business {business_id} not found")

    categories = load_categories(settings.categories_file or None)
    scoring = load_scoring(settings.scoring_file or None)
    facts = build_facts(
        business,
        repository.locations_for(business_id),
        repository.signals_for(business_id),
        categories_config=categories,
        scoring_config=scoring,
    )
    score = compute_score(facts, scoring, business_id=business_id, scored_at=utc_now())
    return repository.save_score(score)


__all__ = ["Fact", "build_facts", "classify", "compute_score", "score_business"]
