"""Research pipeline: fetch a business website and extract grounded signals."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.config.defaults import load_signal_rules
from app.config.settings import Settings
from app.database.repository import Repository, utc_now
from app.extraction.extractor import extract_signals, metadata_signals
from app.logging_utils import get_logger
from app.models import Business, ResearchOutcome, SourceRecord

logger = get_logger(__name__)

OUTCOME_SUCCESS = "success"
OUTCOME_NO_EXTRACTABLE_TEXT = "no_extractable_text"
OUTCOME_FAILURE = "failure"
OUTCOME_SKIPPED_NO_WEBSITE = "skipped_no_website"


@dataclass(frozen=True)
class ResearchResult:
    business_id: int
    pages_fetched: int
    signals_added: int
    skipped_reason: str = ""
    fetch_failures: int = 0
    outcome: str = ""
    reason: str = ""


def _failure_reason(pages: list[Any], failures: list[tuple[str, str]]) -> str:
    """Condense fetch failures into one auditable reason string."""
    unique = sorted({detail for _, detail in failures if detail})
    if unique:
        return "; ".join(unique)[:500]
    return f"no pages fetched (failures={len(failures)}, pages={len(pages)})"


def _research_website(
    repository: Repository,
    business: Business,
    business_id: int,
    settings: Settings,
    website: str,
    fetcher: Any,
    rules: list[dict[str, Any]],
) -> ResearchResult:
    """Run the fetch/extract/persist pipeline for an already-resolved website."""
    # Prefer the outcome API (pages + failure reasons) when available;
    # simple fetchers exposing only fetch_site remain supported.
    failures: list[tuple[str, str]] = []
    fetch_site_outcome = getattr(fetcher, "fetch_site_outcome", None)
    if callable(fetch_site_outcome):
        outcome = fetch_site_outcome(website)
        pages = outcome.pages
        failures = list(getattr(outcome, "failures", []) or [])
        fetch_failures = len(failures)
    else:
        pages = fetcher.fetch_site(website)
        fetch_failures = 0
    observed = utc_now()

    # An HTTP success is not a research success if no page carried readable
    # text (e.g. a JavaScript-only storefront). Keep it distinct from failure.
    has_text = any(page.text.strip() for page in pages)
    if not pages:
        result_outcome = OUTCOME_FAILURE
        result_reason = _failure_reason(pages, failures)
    elif has_text:
        result_outcome = OUTCOME_SUCCESS
        result_reason = ""
    else:
        result_outcome = OUTCOME_NO_EXTRACTABLE_TEXT
        result_reason = f"fetched {len(pages)} page(s) with no extractable text"

    if pages:
        summary = f"fetched {len(pages)} page(s)"
        if not has_text:
            summary += " (no extractable text)"
        repository.add_source(
            SourceRecord(
                business_id=business_id,
                source_type="website",
                source_url=website,
                provider="website_fetcher",
                summary=summary,
                retrieved_at=observed,
            )
        )

    website_signals = []
    for page in pages:
        website_signals.extend(
            extract_signals(
                rules,
                page.text,
                source_url=page.url,
                source_type="website",
                business_id=business_id,
                observed_at=observed,
            )
        )
    metadata = metadata_signals(business, repository.locations_for(business_id))

    added = 0
    for signal in website_signals:
        _, inserted = repository.add_signal_ex(signal)
        if inserted:
            added += 1
    for signal in metadata:
        _, inserted = repository.add_metadata_signal_ex(signal)
        if inserted:
            added += 1

    repository.save_research_outcome(
        ResearchOutcome(
            business_id=business_id,
            source_url=website,
            outcome=result_outcome,
            pages_fetched=len(pages),
            signals_added=added,
            reason=result_reason,
            created_at=observed,
        )
    )

    logger.info(
        "research.complete business_id=%s outcome=%s pages=%s signals=%s "
        "fetch_failures=%s",
        business_id,
        result_outcome,
        len(pages),
        added,
        fetch_failures,
    )
    return ResearchResult(
        business_id=business_id,
        pages_fetched=len(pages),
        signals_added=added,
        fetch_failures=fetch_failures,
        outcome=result_outcome,
        reason=result_reason,
    )


def research_business(
    repository: Repository,
    business_id: int,
    settings: Settings,
    *,
    fetcher: Any = None,
    rules: list[dict[str, Any]] | None = None,
) -> ResearchResult:
    """Fetch the business website (bounded/robots-aware) and store signals.

    Idempotent: duplicate website signals are ignored via the
    ``(business_id, key, source_url)`` conflict rule, and discovery metadata
    signals dedupe per ``(business_id, key)``, so research can be repeated
    safely even when a metadata source URL changes.

    Every attempt is recorded as a :class:`ResearchOutcome` so failures, skips
    and empty-text fetches stay auditable instead of vanishing. Unexpected
    errors are isolated: they are recorded as a failure outcome and returned
    instead of propagating, so one bad website cannot abort a batch run.
    """
    business = repository.get_business(business_id)
    if business is None:
        raise LookupError(f"business {business_id} not found")
    from app.research.fetcher import redact_url_credentials

    website = redact_url_credentials(business.website or "")
    if not website:
        logger.info("research.skipped business_id=%s reason=no_website", business_id)
        repository.save_research_outcome(
            ResearchOutcome(
                business_id=business_id,
                source_url="",
                outcome=OUTCOME_SKIPPED_NO_WEBSITE,
                pages_fetched=0,
                signals_added=0,
                reason="no website",
                created_at=utc_now(),
            )
        )
        return ResearchResult(
            business_id=business_id,
            pages_fetched=0,
            signals_added=0,
            skipped_reason="no website",
            outcome=OUTCOME_SKIPPED_NO_WEBSITE,
            reason="no website",
        )

    if fetcher is None:
        from app.research.fetcher import WebsiteFetcher

        fetcher = WebsiteFetcher(settings)
    if rules is None:
        rules = load_signal_rules(settings.signal_rules_file or None)

    try:
        return _research_website(
            repository, business, business_id, settings, website, fetcher, rules
        )
    except Exception as exc:  # noqa: BLE001 - isolate one record, never abort a batch
        detail = " ".join(str(exc).split()) or exc.__class__.__name__
        detail = detail[:500]
        logger.warning("research.error business_id=%s error=%s", business_id, detail)
        try:
            repository.save_research_outcome(
                ResearchOutcome(
                    business_id=business_id,
                    source_url=website,
                    outcome=OUTCOME_FAILURE,
                    pages_fetched=0,
                    signals_added=0,
                    reason=detail,
                    created_at=utc_now(),
                )
            )
        except Exception:  # noqa: BLE001 - recording must never mask the failure
            logger.error("research.outcome_save_failed business_id=%s", business_id)
        return ResearchResult(
            business_id=business_id,
            pages_fetched=0,
            signals_added=0,
            outcome=OUTCOME_FAILURE,
            reason=detail,
        )


__all__ = [
    "OUTCOME_FAILURE",
    "OUTCOME_NO_EXTRACTABLE_TEXT",
    "OUTCOME_SKIPPED_NO_WEBSITE",
    "OUTCOME_SUCCESS",
    "ResearchResult",
    "research_business",
]
