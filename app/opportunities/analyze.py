"""Analysis dispatcher: builds shared context, runs rule or AI analyzer."""

from __future__ import annotations

from app.config.defaults import (
    load_categories,
    load_packages,
    load_scoring,
    load_signal_rules,
)
from app.config.settings import Settings
from app.database.repository import Repository
from app.logging_utils import get_logger
from app.models import Opportunity
from app.opportunities.ai import AIAnalyzer, AiCallBudget
from app.opportunities.rules import AnalysisContext, analyze_rules
from app.scoring.engine import score_business

logger = get_logger(__name__)


def build_context(
    repository: Repository, business_id: int, settings: Settings
) -> AnalysisContext:
    business = repository.get_business(business_id)
    if business is None:
        raise LookupError(f"business {business_id} not found")
    score = repository.latest_score(business_id)
    if score is None or repository.is_score_stale(business_id):
        score = score_business(repository, business_id, settings)
    rules = load_signal_rules(settings.signal_rules_file or None)
    return AnalysisContext(
        business=business,
        score=score,
        signals=tuple(repository.signals_for(business_id)),
        locations=tuple(repository.locations_for(business_id)),
        packages_config=load_packages(settings.packages_file or None),
        scoring_config=load_scoring(settings.scoring_file or None),
        categories_config=load_categories(settings.categories_file or None),
        label_by_key={str(r["key"]): str(r.get("label", r["key"])) for r in rules},
    )


def analyze_business(
    repository: Repository,
    business_id: int,
    settings: Settings,
    *,
    use_ai: bool = False,
    budget: AiCallBudget | None = None,
) -> Opportunity:
    """Analyze a business and persist the result (rule analysis by default)."""
    context = build_context(repository, business_id, settings)
    if use_ai:
        if not settings.ai_enabled:
            raise ValueError(
                "AI analysis is not enabled (set LEAD_AGENT_AI_ENABLED=true)"
            )
        opportunity = AIAnalyzer(settings).analyze(context, budget=budget)
    else:
        opportunity = analyze_rules(context)
    saved = repository.save_opportunity(opportunity)
    logger.info(
        "analysis.complete business_id=%s type=%s package=%s confidence=%s",
        business_id,
        str(saved.analysis_type),
        saved.recommended_package,
        str(saved.confidence),
    )
    return saved


__all__ = ["analyze_business", "build_context"]
