"""Orchestration for contact/email discovery.

Responsibilities kept here (providers stay stateless):

* freshness policy — skip a re-search while a recent successful run exists
  (``contacts_freshness_seconds``), overridable per call with ``force``;
* persistence — merge provider output through ``Repository.upsert_contact``
  (dedup + evidence only ever strengthens), and record every attempt as a
  :class:`ContactDiscoveryRun`, including empty ones, so "Not Found" is a
  real, timestamped result;
* failure isolation — a provider failure never deletes or downgrades
  previously found contacts, and never aborts a batch;
* reporting — an explicit note when no email was found and no external
  provider is configured (coverage could improve, silently switching to a
  paid service is never done).

Nothing here touches scoring: contact confidence stays separate from the
business lead score.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta

from app.config.settings import Settings
from app.contacts.base import ContactDiscoveryResult, ContactProvider
from app.contacts.extract import rejection_note
from app.contacts.registry import get_contact_provider
from app.contacts.website import WebsiteContactProvider
from app.database.repository import Repository, utc_now
from app.models import Business, Contact, ContactDiscoveryRun, EmailStatus

# Statuses reported to the dashboard / CLI (spec section 6).
STATUS_PENDING = "Pending"        # discovery has never run
STATUS_NOT_FOUND = "Not Found"    # ran, nothing suitable found
STATUS_FOUND = "Found"            # at least one VERIFIED address
STATUS_INFERRED = "Inferred"      # only INFERRED addresses on file
STATUS_NEEDS_REVIEW = "Needs Review"  # people/invalid addresses, no verified email


@dataclass(frozen=True)
class ContactSummary:
    """Display state for one business's discovered contacts."""

    status: str = STATUS_PENDING
    stale: bool = False
    last_checked: str = ""
    contacts: int = 0
    emails: int = 0      # VERIFIED + INFERRED addresses on file
    verified: int = 0
    inferred: int = 0


@dataclass(frozen=True)
class ContactDiscoveryOutcome:
    """Result of one discovery/recheck call (for CLI, jobs and tests)."""

    business_id: int
    provider: str = ""
    reason: str = "ok"       # fresh | ok | failure | no_website | ...
    detail: str = ""
    skipped: bool = False
    pages_fetched: int = 0
    contacts_stored: int = 0
    emails_found: int = 0
    notes: tuple[str, ...] = ()
    summary: ContactSummary | None = None
    rejected: int = 0
    rejected_by_reason: dict[str, int] = field(default_factory=dict)


def _parse_ts(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _is_stale(checked_at: str, freshness_seconds: int, now: datetime) -> bool:
    parsed = _parse_ts(checked_at)
    if parsed is None or not checked_at:
        return False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return now - parsed > timedelta(seconds=freshness_seconds)


def summarize_contacts(
    contacts: list[Contact],
    last_run: ContactDiscoveryRun | None,
    *,
    freshness_seconds: int,
    now: datetime | None = None,
) -> ContactSummary:
    """Compute the dashboard status message (Found / Inferred / Not Found /
    Needs Review / Pending) plus staleness for ``contacts``."""
    now = now or datetime.now(UTC)
    if last_run is not None and last_run.checked_at:
        last_checked = last_run.checked_at
    else:
        last_checked = max((c.checked_at for c in contacts), default="")

    if not last_checked:
        status = STATUS_PENDING
    elif not contacts:
        status = STATUS_NOT_FOUND
    elif any(c.email_status is EmailStatus.VERIFIED for c in contacts):
        status = STATUS_FOUND
    elif any(c.email_status is EmailStatus.INFERRED for c in contacts):
        status = STATUS_INFERRED
    else:
        status = STATUS_NEEDS_REVIEW

    verified = sum(1 for c in contacts if c.email_status is EmailStatus.VERIFIED)
    inferred = sum(1 for c in contacts if c.email_status is EmailStatus.INFERRED)
    return ContactSummary(
        status=status,
        stale=_is_stale(last_checked, freshness_seconds, now),
        last_checked=last_checked,
        contacts=len(contacts),
        emails=verified + inferred,
        verified=verified,
        inferred=inferred,
    )


def _build_providers(
    settings: Settings, notes: list[str]
) -> list[ContactProvider]:
    """Website research always runs; the external provider is opt-in."""
    providers: list[ContactProvider] = [WebsiteContactProvider(settings)]
    external = (settings.contacts_provider or "website").strip().lower()
    if external != "website":
        try:
            providers.append(get_contact_provider(external, settings))
        except ValueError as exc:
            # Surface the misconfiguration instead of silently degrading;
            # website research still runs.
            notes.append(str(exc))
    return providers


def _run_reason(results: list[ContactDiscoveryResult]) -> str:
    if any(r.reason == "ok" for r in results):
        return "ok"
    for result in results:
        if result.reason == "failure":
            return "failure"
    return results[0].reason if results else "failure"


def discover_contacts(
    repository: Repository,
    business_id: int,
    settings: Settings,
    *,
    force: bool = False,
    providers: list[ContactProvider] | None = None,
) -> ContactDiscoveryOutcome:
    """Discover decision-maker contacts for one business.

    ``providers`` overrides the configured provider list (tests inject
    fakes); by default the website provider runs plus, when configured, the
    optional external provider. Fresh successful results are reused until
    ``contacts_freshness_seconds`` elapse unless ``force`` is set (manual
    recheck always forces).
    """
    business: Business | None = repository.get_business(business_id)
    if business is None:
        raise LookupError(f"business {business_id} not found")

    notes: list[str] = []
    previous_run = repository.latest_contact_run(business_id)
    existing = repository.contacts_for(business_id)
    now_dt = datetime.now(UTC)
    checked_at = utc_now()

    # Freshness: reuse a recent *successful* run. Failed runs stay retryable
    # on the next batch; a manual recheck passes force=True.
    if (
        not force
        and previous_run is not None
        and previous_run.reason == "ok"
        and bool(previous_run.checked_at)
        and not _is_stale(
            previous_run.checked_at,
            settings.contacts_freshness_seconds,
            now_dt,
        )
    ):
        return ContactDiscoveryOutcome(
            business_id=business_id,
            provider=previous_run.provider,
            reason="fresh",
            detail="recent results reused (use force to recheck)",
            skipped=True,
            contacts_stored=len(existing),
            emails_found=sum(
                1
                for c in existing
                if c.email_status in (EmailStatus.VERIFIED, EmailStatus.INFERRED)
            ),
            summary=summarize_contacts(
                existing,
                previous_run,
                freshness_seconds=settings.contacts_freshness_seconds,
                now=now_dt,
            ),
        )

    if providers is None:
        providers = _build_providers(settings, notes)

    results: list[ContactDiscoveryResult] = []
    pages_fetched = 0
    for provider in providers:
        try:
            result = provider.discover(business, force=force)
        except Exception as exc:  # one provider must not abort the run
            notes.append(f"{provider.name}: {exc}")
            results.append(
                ContactDiscoveryResult(
                    provider=provider.name, reason="failure", detail=str(exc)
                )
            )
            continue
        results.append(result)
        pages_fetched += result.pages_fetched
        if result.reason == "failure":
            notes.append(f"{provider.name}: {result.detail or 'failed'}")
        else:
            for candidate in result.contacts:
                repository.upsert_contact(
                    replace(
                        candidate,
                        business_id=business_id,
                        provider=candidate.provider or provider.name,
                        checked_at=checked_at,
                    )
                )
        notes.extend(result.notes)

    reason = _run_reason(results)
    rejected = sum(result.rejected for result in results)
    rejected_by_reason: dict[str, int] = {}
    for result in results:
        for rejected_reason, count in result.rejected_by_reason.items():
            rejected_by_reason[rejected_reason] = (
                rejected_by_reason.get(rejected_reason, 0) + count
            )
    if rejected:
        notes.append(rejection_note(rejected_by_reason))
    stored = repository.contacts_for(business_id)
    emails_found = sum(
        1
        for c in stored
        if c.email_status in (EmailStatus.VERIFIED, EmailStatus.INFERRED)
    )

    # Coverage report (never a silent switch to a paid service): if no
    # address was found and no external provider is configured, say so.
    external = (settings.contacts_provider or "website").strip().lower()
    if emails_found == 0 and external == "website":
        notes.append(
            "no external email-discovery provider configured; one (e.g. "
            "LEAD_AGENT_CONTACTS_PROVIDER=hunter with an API key) may "
            "improve coverage"
        )

    provider_label = "+".join(
        dict.fromkeys(r.provider for r in results if r.provider)
    )
    run = repository.record_contact_run(
        ContactDiscoveryRun(
            business_id=business_id,
            provider=provider_label,
            reason=reason,
            contacts_found=len(stored),
            emails_found=emails_found,
            checked_at=checked_at,
        )
    )
    return ContactDiscoveryOutcome(
        business_id=business_id,
        provider=provider_label,
        reason=reason,
        detail="; ".join(
            r.detail for r in results if r.reason != "ok" and r.detail
        ),
        pages_fetched=pages_fetched,
        contacts_stored=len(stored),
        emails_found=emails_found,
        notes=tuple(dict.fromkeys(notes)),
        summary=summarize_contacts(
            stored, run, freshness_seconds=settings.contacts_freshness_seconds, now=now_dt
        ),
        rejected=rejected,
        rejected_by_reason=rejected_by_reason,
    )


__all__ = [
    "STATUS_FOUND",
    "STATUS_INFERRED",
    "STATUS_NEEDS_REVIEW",
    "STATUS_NOT_FOUND",
    "STATUS_PENDING",
    "ContactDiscoveryOutcome",
    "ContactSummary",
    "discover_contacts",
    "summarize_contacts",
]
