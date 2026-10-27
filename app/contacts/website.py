"""Public-source contact discovery from the business's own website.

This is the primary, approved source: it reuses
:class:`app.research.fetcher.WebsiteFetcher`, so SSRF validation, robots
handling, same-host crawling, request delays, response caps and timeouts
all apply unchanged. Nothing here makes network calls on its own.
"""

from __future__ import annotations

import logging
from typing import Any

from app.config.settings import Settings
from app.contacts.base import ContactDiscoveryResult
from app.contacts.extract import (
    apply_pattern_inference,
    extract_contacts_with_report,
    rejection_note,
)
from app.database.dedup import normalize_domain
from app.models import Business, Contact

logger = logging.getLogger(__name__)


class WebsiteContactProvider:
    """Extract decision-makers/emails from fetched public pages."""

    name = "website"

    def __init__(
        self, settings: Settings, *, fetcher: Any | None = None
    ) -> None:
        self.settings = settings
        self._fetcher = fetcher

    def discover(
        self, business: Business, *, force: bool = False
    ) -> ContactDiscoveryResult:
        del force  # freshness is enforced by the service, not the provider
        if not business.website:
            return ContactDiscoveryResult(
                provider=self.name,
                reason="no_website",
                detail="business has no website to research",
            )

        from app.research.fetcher import WebsiteFetcher

        fetcher = self._fetcher or WebsiteFetcher(self.settings)
        try:
            outcome = fetcher.fetch_site_outcome(business.website)
        except Exception as exc:  # defensive: one bad target never aborts
            logger.info("contact fetch failed business=%s reason=%s", business.id, exc)
            return ContactDiscoveryResult(
                provider=self.name,
                reason="failure",
                detail=f"fetch failed: {exc}",
            )

        pages = outcome.pages
        if not pages:
            unique = sorted({detail for _, detail in outcome.failures if detail})
            detail = "; ".join(unique)[:500] or "no pages fetched"
            return ContactDiscoveryResult(
                provider=self.name,
                reason="failure",
                detail=detail,
            )

        report = extract_contacts_with_report(pages, business)
        candidates = list(report.candidates)
        if self.settings.contacts_pattern_inference:
            candidates = apply_pattern_inference(
                candidates, domain=normalize_domain(business.website)
            )

        contacts = tuple(
            Contact(
                business_id=business.id or 0,
                full_name=candidate.full_name,
                title=candidate.title,
                role_tier=candidate.role_tier,
                company_affiliation=business.name,
                email=candidate.email,
                email_status=candidate.email_status,
                confidence=candidate.confidence,
                provider=self.name,
                source_url=candidate.source_url,
                evidence=candidate.evidence,
            )
            for candidate in candidates
        )

        notes: list[str] = []
        if report.rejected:
            # Counts only: rejected addresses never reach logs or contacts.
            notes.append(rejection_note(report.rejected_by_reason))
            logger.info(
                "contact extraction rejected business=%s count=%s reasons=%s",
                business.id,
                report.rejected,
                dict(report.rejected_by_reason),
            )
        if outcome.failures:
            first = sorted({detail for _, detail in outcome.failures if detail})
            notes.append(
                f"{len(outcome.failures)} page(s) not fetched: {first[0][:200]}"
                if first
                else f"{len(outcome.failures)} page(s) not fetched"
            )
        return ContactDiscoveryResult(
            provider=self.name,
            contacts=contacts,
            pages_fetched=len(pages),
            reason="ok",
            notes=tuple(notes),
            rejected=report.rejected,
            rejected_by_reason=dict(report.rejected_by_reason),
        )


__all__ = ["WebsiteContactProvider"]
