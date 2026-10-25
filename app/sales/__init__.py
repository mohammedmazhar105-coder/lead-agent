"""Evidence-grounded, psychology-aware sales intelligence for Lead Agent.

Built entirely on the existing architecture instead of a parallel system:

* signals/score/locations come from :mod:`app.opportunities` (``build_context``);
* contacts come from the existing contact-discovery records;
* AI transport, tolerant JSON parsing and local-endpoint detection are reused
  from :mod:`app.opportunities.ai` (local Ollama only; no cloud fallback);
* drafts are persisted and reviewed through the existing
  :class:`app.outreach.store.OutreachStore` and approval gates.

Nothing here invents facts, upgrades an inference to a fact, or sends email.
"""

from __future__ import annotations

from app.sales.analysis import (
    SalesAnalysis,
    analysis_evidence_text,
    states_for_analysis,
    validate_analysis,
)
from app.sales.drafter import (
    SalesDraft,
    SalesDrafter,
    choose_drafter,
    generate_sales_draft,
    render_sales_template,
    validate_sales_draft,
)
from app.sales.principles import (
    PRINCIPLES,
    Principle,
    PrincipleInputs,
    Selection,
    select_principles,
)
from app.sales.service import (
    SalesDraftResult,
    brief_confidence,
    build_brief_for_business,
    generate_sales_drafts,
)
from app.sales.strategy import (
    Claim,
    ClaimState,
    EvidenceRef,
    RecipientIdentity,
    SalesBrief,
    build_sales_brief,
    summarize_brief,
)

__all__ = [
    "PRINCIPLES",
    "Claim",
    "ClaimState",
    "EvidenceRef",
    "Principle",
    "PrincipleInputs",
    "RecipientIdentity",
    "SalesAnalysis",
    "SalesBrief",
    "SalesDraft",
    "SalesDraftResult",
    "SalesDrafter",
    "Selection",
    "analysis_evidence_text",
    "brief_confidence",
    "build_brief_for_business",
    "build_sales_brief",
    "choose_drafter",
    "generate_sales_draft",
    "generate_sales_drafts",
    "render_sales_template",
    "select_principles",
    "states_for_analysis",
    "summarize_brief",
    "validate_analysis",
    "validate_sales_draft",
]
