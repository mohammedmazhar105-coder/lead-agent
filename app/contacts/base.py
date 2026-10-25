"""Provider contract for decision-maker / email contact discovery.

Contact providers follow the same shape as discovery providers: a named
object with one ``discover`` call that returns provider-neutral
:class:`Contact` records plus provenance. Providers never talk to each
other and never mutate the database - persistence, freshness policy and
merging live in :mod:`app.contacts.service`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from app.models import Business, Contact


@dataclass(frozen=True)
class ContactDiscoveryResult:
    """What one provider found for one business.

    ``reason`` is ``ok`` when research ran, otherwise a diagnosis:
    ``no_website``, ``no_domain``, ``not_configured`` or ``failure``.
    ``notes`` are advisory messages shown to the operator (e.g. that an
    external provider is not configured and could improve coverage).

    ``rejected`` / ``rejected_by_reason`` account for published addresses
    dropped for insufficient attribution or invalid/placeholder values.
    They are counts only; rejected addresses are never returned or logged.
    """

    provider: str
    contacts: tuple[Contact, ...] = ()
    pages_fetched: int = 0
    reason: str = "ok"
    detail: str = ""
    notes: tuple[str, ...] = ()
    rejected: int = 0
    rejected_by_reason: dict[str, int] = field(default_factory=dict)


@runtime_checkable
class ContactProvider(Protocol):
    """A source of decision-maker/contact candidates for one business."""

    name: str

    def discover(
        self, business: Business, *, force: bool = False
    ) -> ContactDiscoveryResult: ...


__all__ = ["ContactDiscoveryResult", "ContactProvider"]
