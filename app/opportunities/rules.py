"""Rule-based opportunity analysis grounded in observed signals."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.config.defaults import load_opportunities
from app.database.repository import utc_now
from app.models import (
    AnalysisType,
    Business,
    Confidence,
    LeadScore,
    Location,
    Opportunity,
    Signal,
    SignalCategory,
)
from app.opportunities.packages import select_package
from app.scoring.engine import build_facts

_RANK = {Confidence.UNKNOWN: 0, Confidence.INFERRED: 1, Confidence.VERIFIED: 2}


@dataclass(frozen=True)
class AnalysisContext:
    """Everything an analyzer needs, assembled once by the dispatcher."""

    business: Business
    score: LeadScore
    signals: tuple[Signal, ...]
    locations: tuple[Location, ...]
    packages_config: dict[str, Any]
    scoring_config: dict[str, Any]
    categories_config: dict[str, Any]
    label_by_key: dict[str, str]


def analyze_rules(context: AnalysisContext) -> Opportunity:
    """Deterministic analysis: every claim traces to config + recorded evidence."""
    facts = build_facts(
        context.business,
        list(context.locations),
        list(context.signals),
        categories_config=context.categories_config,
        scoring_config=context.scoring_config,
    )
    choice = select_package(context.score, len(context.locations), context.packages_config)

    pain_points: list[str] = []
    cited: list[Confidence] = []
    seen: set[str] = set()
    for signal in context.signals:
        if signal.category != SignalCategory.OPERATIONAL or signal.key in seen:
            continue
        seen.add(signal.key)
        label = context.label_by_key.get(signal.key, signal.key)
        pain_points.append(f"{label}: {signal.evidence}" if signal.evidence else label)
        cited.append(signal.confidence)

    # An "absent" claim asserts a negative, so it needs evidence that the
    # business website was actually inspected and yielded data. Discovery
    # metadata signals (source_type "discovery", e.g. multiple locations from
    # OSM) are recorded without any page fetch, so they do not qualify. With no
    # website-sourced evidence, absence is unknown rather than confirmed.
    researched = any(signal.source_type == "website" for signal in context.signals)

    opportunities: list[str] = []
    for rule in load_opportunities().get("rules", []):
        fact_name = str(rule["fact"])
        fact = facts.get(fact_name)
        present = fact is not None and fact.value
        when = str(rule.get("when", "present"))
        if when == "present" and present:
            opportunities.append(str(rule["opportunity"]))
            cited.append(fact.confidence)  # type: ignore[union-attr]
        elif when == "absent" and not present and researched:
            opportunities.append(str(rule["opportunity"]))
        elif when not in ("present", "absent"):
            raise ValueError(f"unknown opportunity condition: {when}")

    confidence = (
        min(cited, key=lambda c: _RANK[c]) if cited else Confidence.UNKNOWN
    )
    addressed = [p.split(":")[0] for p in pain_points][:3]
    solution = choice.name + (
        " addresses: " + "; ".join(addressed) if addressed else " automation package"
    )

    return Opportunity(
        business_id=context.business.id,
        analysis_type=AnalysisType.RULE,
        pain_points=tuple(pain_points),
        opportunities=tuple(opportunities),
        recommended_solution=solution,
        recommended_package=choice.name,
        package_price_usd=choice.price_usd,
        estimated_monthly_value_usd=choice.monthly_value_usd,
        confidence=confidence,
        reasoning=(
            f"Rule-based analysis: score {context.score.total} "
            f"({str(context.score.classification)}), {len(context.signals)} signals, "
            f"{len(pain_points)} pain points, {len(opportunities)} opportunities"
        ),
        ungrounded_claims=(),
        created_at=utc_now(),
    )


__all__ = ["AnalysisContext", "analyze_rules"]
