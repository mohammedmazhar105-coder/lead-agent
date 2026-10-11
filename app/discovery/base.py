"""Discovery provider abstractions.

Providers are interchangeable: nothing outside this package knows which
backend produced a business, and no provider is hard-coded into the app.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Protocol, runtime_checkable

from app.database.repository import Repository, utc_now
from app.extraction.extractor import metadata_signals
from app.models import Business, Location, SourceRecord


@dataclass(frozen=True)
class DiscoveryRequest:
    """Normalized query passed to every provider."""

    country: str
    region: str = ""
    city: str = ""
    category: str = ""
    limit: int = 50

    def __post_init__(self) -> None:
        if not self.country:
            raise ValueError("country is required")
        if self.limit < 1:
            raise ValueError("limit must be >= 1")


@dataclass(frozen=True)
class DiscoveredBusiness:
    """Provider-neutral discovery result, before persistence."""

    name: str
    website: str = ""
    phone: str = ""
    address: str = ""
    city: str = ""
    region: str = ""
    country: str = ""
    category: str = ""
    source: str = ""
    source_url: str = ""
    locations: tuple[Location, ...] = ()
    query_category: str = ""
    tags: tuple[tuple[str, str], ...] = ()


@runtime_checkable
class DiscoveryProvider(Protocol):
    """Interface every discovery backend implements."""

    name: str

    def discover(self, request: DiscoveryRequest) -> list[DiscoveredBusiness]: ...


def to_business(discovered: DiscoveredBusiness) -> Business:
    return Business(
        name=discovered.name,
        website=discovered.website,
        domain="",
        phone=discovered.phone,
        address=discovered.address,
        city=discovered.city,
        region=discovered.region,
        country=discovered.country,
        category=discovered.category,
        source=discovered.source,
        source_url=discovered.source_url,
    )


def _discovery_summary(item: DiscoveredBusiness) -> str:
    """Auditable discovery provenance: requested category + actual OSM tags."""
    summary = f"discovered via {item.source}"
    details = []
    if item.query_category:
        details.append(f"query_category={item.query_category!r}")
    if item.tags:
        details.append("osm_tags=" + ",".join(f"{k}={v}" for k, v in item.tags))
    if details:
        summary = f"{summary} ({'; '.join(details)})"
    return summary


def ingest_discovered(
    repository: Repository,
    discovered: list[DiscoveredBusiness],
) -> list[tuple[Business, bool]]:
    """Persist discovery results with deduplication.

    Returns ``(business, created)`` per input item. Locations are attached the
    first time a business is seen (or when a stored business has none yet).
    Discovery-implied metadata signals are recorded here so they survive even
    when website research is skipped or fails; duplicates are ignored per
    ``(business_id, key)`` so a changed discovery source URL cannot create a
    second metadata row.
    """
    results: list[tuple[Business, bool]] = []
    for item in discovered:
        business, created = repository.upsert_business(to_business(item))
        assert business.id is not None
        if not repository.locations_for(business.id):
            locations = list(item.locations)
            if not locations:
                locations = [
                    Location(
                        name=item.name,
                        address=item.address,
                        city=item.city,
                        region=item.region,
                        country=item.country,
                        source_url=item.source_url,
                    )
                ]
            repository.add_locations(
                business.id,
                [
                    replace(
                        loc,
                        business_id=business.id,
                        city=loc.city or item.city,
                        region=loc.region or item.region,
                        country=loc.country or item.country,
                    )
                    for loc in locations
                ],
            )
        for signal in metadata_signals(business, repository.locations_for(business.id)):
            repository.add_metadata_signal_ex(signal)
        if created:
            repository.add_source(
                SourceRecord(
                    business_id=business.id,
                    source_type="discovery",
                    source_url=item.source_url,
                    provider=item.source,
                    summary=_discovery_summary(item),
                    retrieved_at=utc_now(),
                )
            )
        results.append((business, created))
    return results


__all__ = [
    "DiscoveryProvider",
    "DiscoveryRequest",
    "DiscoveredBusiness",
    "ingest_discovered",
    "to_business",
]
