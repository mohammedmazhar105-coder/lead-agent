"""Research pipeline: fetch a business website and extract grounded signals."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.config.defaults import load_categories, load_signal_rules
from app.config.settings import Settings
from app.database.repository import Repository, utc_now
from app.extraction.extractor import extract_signals, metadata_signals
from app.logging_utils import get_logger
from app.models import SourceRecord

logger = get_logger(__name__)


@dataclass(frozen=True)
class ResearchResult:
    business_id: int
    pages_fetched: int
    signals_added: int
    skipped_reason: str = ""
    fetch_failures: int = 0


def research_business(
    repository: Repository,
    business_id: int,
    settings: Settings,
    *,
    fetcher: Any = None,
    rules: list[dict[str, Any]] | None = None,
) -> ResearchResult:
    """Fetch the business website (bounded/robots-aware) and store signals.

    Idempotent: duplicate (business, key, source_url) signals are ignored on
    re-runs, so research can be repeated safely.
    """
    business = repository.get_business(business_id)
    if business is None:
        raise LookupError(f"business {business_id} not found")
    if not business.website:
        logger.info("research.skipped business_id=%s reason=no_website", business_id)
        return ResearchResult(
            business_id=business_id,
            pages_fetched=0,
            signals_added=0,
            skipped_reason="no website",
        )

    if fetcher is None:
        from app.research.fetcher import WebsiteFetcher

        fetcher = WebsiteFetcher(settings)
    if rules is None:
        rules = load_signal_rules(settings.signal_rules_file or None)

    # Prefer the outcome API (pages + failure reasons) when available;
    # simple fetchers exposing only fetch_site remain supported.
    fetch_site_outcome = getattr(fetcher, "fetch_site_outcome", None)
    if callable(fetch_site_outcome):
        outcome = fetch_site_outcome(business.website)
        pages = outcome.pages
        fetch_failures = len(outcome.failures)
    else:
        pages = fetcher.fetch_site(business.website)
        fetch_failures = 0
    observed = utc_now()

    if pages:
        repository.add_source(
            SourceRecord(
                business_id=business_id,
                source_type="website",
                source_url=business.website,
                provider="website_fetcher",
                summary=f"fetched {len(pages)} page(s)",
                retrieved_at=observed,
            )
        )

    signals = []
    for page in pages:
        signals.extend(
            extract_signals(
                rules,
                page.text,
                source_url=page.url,
                source_type="website",
                business_id=business_id,
                observed_at=observed,
            )
        )
    signals.extend(
        metadata_signals(
            business,
            repository.locations_for(business_id),
            categories_config=load_categories(settings.categories_file or None),
        )
    )

    added = 0
    for signal in signals:
        _, inserted = repository.add_signal_ex(signal)
        if inserted:
            added += 1

    logger.info(
        "research.complete business_id=%s pages=%s signals=%s fetch_failures=%s",
        business_id,
        len(pages),
        added,
        fetch_failures,
    )
    return ResearchResult(
        business_id=business_id,
        pages_fetched=len(pages),
        signals_added=added,
        fetch_failures=fetch_failures,
    )


__all__ = ["ResearchResult", "research_business"]
