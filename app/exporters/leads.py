"""Build flat lead rows (business + score + analysis) for export."""

from __future__ import annotations

from app.database.repository import Repository
from app.profile import build_business_profile

ROW_COLUMNS = [
    "id",
    "name",
    "category",
    "city",
    "region",
    "country",
    "website",
    "phone",
    "address",
    "source",
    "score",
    "classification",
    "fit",
    "complexity",
    "automation",
    "buying",
    "signals",
    "locations",
    "sources",
    "package",
    "package_price_usd",
    "monthly_value_usd",
    "analysis_type",
    "analysis_confidence",
    "pain_points",
    "opportunities",
    "score_stale",
    "profile_completeness_pct",
    "profile_verified",
    "profile_inferred",
    "profile_unknown",
    "profile_gaps",
]


def build_lead_rows(repository: Repository, limit: int | None = None) -> list[dict]:
    """One uniform row per business; unscored fields stay empty strings."""
    rows: list[dict] = []
    for business in repository.list_businesses(limit=limit):
        assert business.id is not None
        score = repository.latest_score(business.id)
        opportunity = repository.opportunity_for(business.id)
        signals = repository.signals_for(business.id)
        profile = build_business_profile(repository, business.id)
        assert profile is not None
        rows.append(
            {
                "id": business.id,
                "name": business.name,
                "category": business.category,
                "city": business.city,
                "region": business.region,
                "country": business.country,
                "website": business.website,
                "phone": business.phone,
                "address": business.address,
                "source": business.source,
                "score": score.total if score else "",
                "classification": str(score.classification) if score else "",
                "fit": score.fit if score else "",
                "complexity": score.complexity if score else "",
                "automation": score.automation if score else "",
                "buying": score.buying if score else "",
                "signals": len({signal.key for signal in signals}),
                "locations": len(repository.locations_for(business.id)),
                "sources": len(repository.sources_for(business.id)),
                "package": opportunity.recommended_package if opportunity else "",
                "package_price_usd": opportunity.package_price_usd if opportunity else "",
                "monthly_value_usd": (
                    opportunity.estimated_monthly_value_usd if opportunity else ""
                ),
                "analysis_type": str(opportunity.analysis_type) if opportunity else "",
                "analysis_confidence": (
                    str(opportunity.confidence) if opportunity else ""
                ),
                "pain_points": len(opportunity.pain_points) if opportunity else 0,
                "opportunities": len(opportunity.opportunities) if opportunity else 0,
                "score_stale": (
                    repository.is_score_stale(business.id) if score else None
                ),
                "profile_completeness_pct": profile.completeness_pct,
                "profile_verified": profile.verified,
                "profile_inferred": profile.inferred,
                "profile_unknown": profile.unknown,
                "profile_gaps": ";".join(profile.gaps),
            }
        )
    return rows


__all__ = ["ROW_COLUMNS", "build_lead_rows"]
