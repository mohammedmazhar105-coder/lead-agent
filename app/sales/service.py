"""Orchestration for the sales intelligence layer.

Ties the pieces together without duplicating any existing machinery:

* builds the evidence-grounded :class:`~app.sales.strategy.SalesBrief` from the
  existing ``AnalysisContext`` (signals/score/locations) plus stored contacts;
* generates a draft via the existing AI transport or the deterministic
  template path;
* persists a draft through the existing :class:`~app.outreach.store.OutreachStore`
  (never a parallel store) with the strategy/analysis metadata attached.

Sending is never touched here: this module only produces reviewable drafts.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.config.defaults import load_outreach
from app.config.settings import Settings
from app.database.repository import Repository
from app.models import Business, Confidence
from app.opportunities.ai import AiCallBudget
from app.opportunities.analyze import build_context
from app.outreach.drafting import DraftContent, validate_draft
from app.outreach.eligibility import assess_prospect
from app.outreach.models import (
    Campaign,
    Draft,
    DraftStatus,
    EligibilityStatus,
    ProspectAssessment,
    Weakness,
)
from app.outreach.service import summarize
from app.outreach.store import OutreachStore
from app.sales.analysis import SalesAnalysis, analysis_evidence_text, analysis_payload
from app.sales.drafter import SalesDraft, SalesDrafter, generate_sales_draft
from app.sales.strategy import SalesBrief, build_sales_brief, summarize_brief


@dataclass(frozen=True)
class SalesDraftResult:
    """A persisted draft plus the analysis that explains it."""

    draft: Draft
    brief: SalesBrief
    analysis: SalesAnalysis
    warnings: tuple[str, ...] = ()
    evidence_text: str = ""


def build_brief_for_business(
    repository: Repository,
    business: Business,
    settings: Settings,
) -> SalesBrief:
    """Build the sales brief for one business from stored evidence + contacts."""
    assert business.id is not None
    context = build_context(repository, business.id, settings)
    contacts = repository.contacts_for(business.id)
    return build_sales_brief(
        context.business,
        context.signals,
        context.locations,
        contacts,
        lead_score=context.score.total,
        outreach_config=load_outreach(settings.outreach_file or None),
    )


def generate_sales_drafts(
    store: OutreachStore,
    repository: Repository,
    settings: Settings,
    campaign_id: int,
    business_ids: list[int],
    *,
    drafter: SalesDrafter | None = None,
    budget: AiCallBudget | None = None,
) -> list[SalesDraftResult]:
    """Generate (and persist) one sales draft per eligible business.

    Ineligible businesses are skipped exactly as the existing pipeline does,
    and a failed AI call propagates rather than being silently replaced.
    ``budget`` caps AI HTTP calls across the whole run (see ``AiCallBudget``).
    """
    campaign = store.get_campaign(campaign_id)
    if campaign is None:
        raise LookupError(f"campaign {campaign_id} not found")
    config = load_outreach(settings.outreach_file or None)
    engine = drafter
    if engine is None and settings.ai_enabled:
        engine = SalesDrafter(settings, budget=budget)
    produced: list[SalesDraftResult] = []

    for business_id in business_ids:
        context = build_context(repository, business_id, settings)
        assessment = assess_prospect(
            context.business, context.score, context.signals, config=config
        )
        if not assessment.eligible:
            store.record_audit(
                "sales_draft_skipped",
                entity_type="business",
                entity_id=business_id,
                detail={"campaign_id": campaign_id, "reasons": list(assessment.reasons)},
            )
            continue

        contacts = repository.contacts_for(business_id)
        brief = build_sales_brief(
            context.business,
            context.signals,
            context.locations,
            contacts,
            lead_score=context.score.total,
            outreach_config=config,
        )
        sales_draft = generate_sales_draft(brief, settings, drafter=engine)
        result = _persist(
            store,
            campaign,
            context.business,
            brief,
            sales_draft,
            assessment_weaknesses=tuple(assessment.weaknesses),
            config=config,
        )
        produced.append(result)
    return produced


def _persist(
    store: OutreachStore,
    campaign: Campaign,
    business: Business,
    brief: SalesBrief,
    sales_draft: SalesDraft,
    *,
    assessment_weaknesses: tuple[Weakness, ...],
    config: dict,
) -> SalesDraftResult:
    """Store the draft via the existing store, keeping approval semantics."""
    assessment = ProspectAssessment(
        business_id=business.id or 0,
        status=EligibilityStatus.ELIGIBLE,
        eligible=True,
        weaknesses=assessment_weaknesses,
        confidence=brief.analysis_confidence,
    )
    validation = validate_draft(
        DraftContent(
            subject=sales_draft.subject,
            body=sales_draft.body,
            model=sales_draft.model,
            confidence=sales_draft.confidence,
        ),
        business=business,
        assessment=assessment,
        campaign=campaign,
        config=config,
    )
    problems = tuple(dict.fromkeys((*validation.problems, *sales_draft.warnings)))

    recipient_email = ""
    recipient_source = ""
    if _send_ready(brief):
        assert brief.recipient is not None
        recipient_email = brief.recipient.email
        recipient_source = "contact_discovery"

    draft = Draft(
        campaign_id=campaign.id,
        business_id=business.id,
        recipient_email=recipient_email,
        recipient_source=recipient_source,
        subject=sales_draft.subject,
        body=sales_draft.body,
        status=DraftStatus.DRAFT,
        model=sales_draft.model,
        confidence=sales_draft.confidence,
        weakness_summary=summarize(assessment_weaknesses),
        evidence=assessment_weaknesses,
        validation=problems,
        ungrounded_claims=validation.ungrounded,
        analysis=analysis_payload(sales_draft.analysis, brief),
    )
    saved = store.upsert_draft(draft)
    assert saved.id is not None
    store.record_audit(
        "sales_draft_generated",
        entity_type="draft",
        entity_id=saved.id,
        detail={
            "campaign_id": campaign.id,
            "business_id": business.id,
            "model": saved.model,
            "brief": summarize_brief(brief),
            "valid": not problems,
        },
    )
    return SalesDraftResult(
        draft=saved,
        brief=brief,
        analysis=sales_draft.analysis,
        warnings=problems,
        evidence_text=analysis_evidence_text(sales_draft.analysis, brief),
    )


def _send_ready(brief: SalesBrief) -> bool:
    """Only a named, VERIFIED recipient is auto-filled; anything else is left
    for the operator to add explicitly (INFERRED requires review; UNKNOWN and
    INVALID are never send-ready)."""
    return brief.send_ready_recipient


def brief_confidence(brief: SalesBrief) -> Confidence:
    """Business-analysis confidence (never the contact/lead confidence)."""
    return brief.analysis_confidence


__all__ = [
    "SalesDraftResult",
    "brief_confidence",
    "build_brief_for_business",
    "generate_sales_drafts",
]
