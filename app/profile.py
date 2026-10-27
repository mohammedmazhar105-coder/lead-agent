"""Derived, evidence-backed business profile (read-only).

This is a *view* over data the engine already stores (businesses, locations,
signals, sources, research outcomes and contacts). It deliberately does not add
tables or fetch anything: a profile is a summary of recorded evidence, and
every field states whether it is ``VERIFIED``, ``INFERRED`` or ``UNKNOWN``.

Rules:

* A field with no recorded value is ``UNKNOWN`` and listed in ``gaps``; nothing
  is filled in from a guess.
* Fields discovered from the source record are verified only when provenance
  (a source URL/provider) was retained; otherwise they are inferred.
* Category is inferred because it is a mapping from source tags, not a value
  the source stated.
* Contact confidence is reduced to the contact's e-mail status (``VERIFIED`` /
  ``INFERRED``); an invalid or unchecked address is ``UNKNOWN`` here.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.database.repository import Repository
from app.models import (
    Business,
    Confidence,
    Contact,
    EmailStatus,
    LeadScore,
    ResearchOutcome,
    Signal,
)

_PROVENANCE_ORDER = {
    Confidence.VERIFIED: 0,
    Confidence.INFERRED: 1,
    Confidence.UNKNOWN: 2,
}


@dataclass(frozen=True)
class ProfileField:
    """One profile field with its value, confidence and provenance."""

    key: str
    label: str
    value: str = ""
    confidence: Confidence = Confidence.UNKNOWN
    source: str = ""
    evidence: str = ""
    observed_at: str = ""

    @property
    def known(self) -> bool:
        return self.confidence is not Confidence.UNKNOWN


@dataclass(frozen=True)
class BusinessProfile:
    """A read-only, evidence-classified summary of one business."""

    business_id: int
    name: str
    fields: tuple[ProfileField, ...]
    gaps: tuple[str, ...]
    verified: int
    inferred: int
    unknown: int
    total: int
    completeness_pct: int = 0
    score: int | None = None
    classification: str = ""
    signal_count: int = 0
    location_count: int = 0
    source_count: int = 0
    contact_count: int = 0


def _identity_field(
    key: str,
    label: str,
    value: str,
    business: Business,
    *,
    confidence: Confidence | None = None,
) -> ProfileField:
    if not value:
        return ProfileField(key=key, label=label)
    source = business.source_url
    if confidence is None:
        confidence = Confidence.VERIFIED if source or business.source else Confidence.INFERRED
    evidence = business.source or "business record"
    return ProfileField(
        key=key,
        label=label,
        value=value,
        confidence=confidence,
        source=source,
        evidence=evidence,
        observed_at=business.updated_at or business.created_at,
    )


def _best_signal(signals: list[Signal], keys: set[str]) -> Signal | None:
    matches = [signal for signal in signals if signal.key in keys]
    if not matches:
        return None
    return min(
        matches,
        key=lambda signal: _PROVENANCE_ORDER.get(signal.confidence, 3),
    )


def _signal_field(
    key: str, label: str, value: str, signal: Signal
) -> ProfileField:
    return ProfileField(
        key=key,
        label=label,
        value=value,
        confidence=signal.confidence,
        source=signal.source_url,
        evidence=signal.evidence,
        observed_at=signal.observed_at,
    )


def _presence_field(
    key: str,
    label: str,
    value: str,
    signals: list[Signal],
    signal_keys: set[str],
) -> ProfileField:
    """Report a page feature only when research actually recorded the signal."""
    signal = _best_signal(signals, signal_keys)
    if signal is None:
        return ProfileField(key=key, label=label)
    return _signal_field(key, label, value, signal)


def _booking_field(signals: list[Signal]) -> ProfileField:
    online = _best_signal(signals, {"online_booking"})
    if online is not None:
        return _signal_field(
            "booking_channel", "Booking channel", "online booking", online
        )
    phone = _best_signal(signals, {"call_to_book", "manual_booking_language"})
    if phone is not None:
        return _signal_field(
            "booking_channel", "Booking channel", "phone / manual booking", phone
        )
    return ProfileField(key="booking_channel", label="Booking channel")


def _contact_field(
    contacts: list[Contact],
) -> tuple[ProfileField, ProfileField]:
    """Return (decision maker, contact e-mail) fields from recorded contacts."""
    named = [contact for contact in contacts if contact.full_name.strip()]
    named.sort(key=lambda contact: (contact.role_tier, -int(contact.id or 0)))
    decision = ProfileField(key="decision_maker", label="Decision maker")
    if named:
        contact = named[0]
        value = contact.full_name.strip()
        if contact.title.strip():
            value = f"{value} ({contact.title.strip()})"
        status = (
            contact.confidence
            if contact.confidence in (Confidence.VERIFIED, Confidence.INFERRED)
            else Confidence.UNKNOWN
        )
        decision = ProfileField(
            key="decision_maker",
            label="Decision maker",
            value=value,
            confidence=status,
            source=contact.source_url,
            evidence=contact.evidence,
            observed_at=contact.checked_at
            or contact.created_at
            or contact.updated_at,
        )

    email_field = ProfileField(key="contact_email", label="Contact e-mail")
    by_status: dict[EmailStatus, list[Contact]] = {
        EmailStatus.VERIFIED: [],
        EmailStatus.INFERRED: [],
    }
    for contact in contacts:
        if contact.email.strip() and contact.email_status in by_status:
            by_status[contact.email_status].append(contact)
    for email_status in (EmailStatus.VERIFIED, EmailStatus.INFERRED):
        if not by_status[email_status]:
            continue
        contact = by_status[email_status][0]
        confidence = (
            Confidence.VERIFIED
            if email_status is EmailStatus.VERIFIED
            else Confidence.INFERRED
        )
        email_field = ProfileField(
            key="contact_email",
            label="Contact e-mail",
            value=contact.email.strip(),
            confidence=confidence,
            source=contact.source_url,
            evidence=contact.evidence,
            observed_at=contact.checked_at
            or contact.created_at
            or contact.updated_at,
        )
        break
    return decision, email_field


def _research_field(outcomes: list[ResearchOutcome]) -> ProfileField:
    if not outcomes:
        return ProfileField(key="website_research", label="Website research")
    latest = max(outcomes, key=lambda outcome: (outcome.created_at, outcome.id or 0))
    if latest.outcome == "success":
        value = (
            f"researched {latest.pages_fetched} page(s), "
            f"{latest.signals_added} signal(s)"
        )
    elif latest.outcome.startswith("skipped"):
        value = "not researched: no website recorded"
    else:
        reason = latest.reason.strip() or "unknown reason"
        value = f"research failed: {reason}"
    return ProfileField(
        key="website_research",
        label="Website research",
        value=value,
        confidence=Confidence.VERIFIED,
        source=latest.source_url,
        evidence=f"research outcome: {latest.outcome}",
        observed_at=latest.created_at,
    )


def build_business_profile(
    repository: Repository, business_id: int
) -> BusinessProfile | None:
    """Build the profile for ``business_id``, or ``None`` when it is unknown."""
    business = repository.get_business(business_id)
    if business is None:
        return None
    signals = repository.signals_for(business_id)
    locations = repository.locations_for(business_id)
    sources = repository.sources_for(business_id)
    contacts = repository.contacts_for(business_id)
    outcomes = repository.research_outcomes_for(business_id)
    score: LeadScore | None = repository.latest_score(business_id)

    decision, email_field = _contact_field(contacts)
    fields = (
        _identity_field("name", "Name", business.name, business),
        _identity_field(
            "category",
            "Category",
            business.category,
            business,
            confidence=Confidence.INFERRED if business.category else None,
        ),
        _identity_field("website", "Website", business.website, business),
        _identity_field("phone", "Phone", business.phone, business),
        _identity_field("address", "Address", business.address, business),
        _identity_field("city", "City", business.city, business),
        _identity_field("region", "Region", business.region, business),
        _identity_field("country", "Country", business.country, business),
        (
            ProfileField(
                key="locations",
                label="Locations",
                value=f"{len(locations)} location(s) recorded",
                confidence=Confidence.VERIFIED,
                source=locations[0].source_url if locations else "",
                evidence="locations table",
                # Locations are ingested with the business and carry no
                # timestamp of their own, so the parent record's time is used.
                observed_at=business.updated_at or business.created_at,
            )
            if locations
            else ProfileField(key="locations", label="Locations")
        ),
        _booking_field(signals),
        _presence_field(
            "appointment_model",
            "Appointment model",
            "appointment-based",
            signals,
            {"appointment_based"},
        ),
        _presence_field(
            "staff_public",
            "Staff published",
            "staff/team published",
            signals,
            {"has_staff_list"},
        ),
        _presence_field(
            "services_public",
            "Services published",
            "service/treatment menu published",
            signals,
            {"services_rich"},
        ),
        _presence_field(
            "hours_public",
            "Opening hours published",
            "opening hours published",
            signals,
            {"hours_detail"},
        ),
        email_field,
        decision,
        _research_field(outcomes),
    )
    gaps = tuple(field.key for field in fields if not field.known)
    verified = sum(1 for field in fields if field.confidence is Confidence.VERIFIED)
    inferred = sum(1 for field in fields if field.confidence is Confidence.INFERRED)
    unknown = len(fields) - verified - inferred
    return BusinessProfile(
        business_id=business_id,
        name=business.name,
        fields=fields,
        gaps=gaps,
        verified=verified,
        inferred=inferred,
        unknown=unknown,
        total=len(fields),
        completeness_pct=(
            round(100 * (verified + inferred) / len(fields)) if fields else 0
        ),
        score=score.total if score else None,
        classification=str(score.classification) if score else "",
        signal_count=len(signals),
        location_count=len(locations),
        source_count=len(sources),
        contact_count=len(contacts),
    )


__all__ = ["BusinessProfile", "ProfileField", "build_business_profile"]
