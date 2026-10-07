"""OpenStreetMap discovery provider (Nominatim geocoding + Overpass query).

Free, keyless, public data. Usage follows the public usage policies:
identifying User-Agent, throttled requests, bounded result counts. No CAPTCHA
or anti-bot bypasses are used, and no authenticated endpoints are involved.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from app.config.defaults import load_categories
from app.config.settings import Settings
from app.discovery.base import DiscoveredBusiness, DiscoveryRequest
from app.logging_utils import get_logger
from app.models import Location

logger = get_logger(__name__)

NOMINATIM_URL = "https://nominatim.openstreetmap.org"
OVERPASS_URL = "https://overpass-api.de/api/interpreter"
OSM_ELEMENT_URL = "https://www.openstreetmap.org/{element_type}/{element_id}"

CITY_RADIUS_M = 8000
REGION_RADIUS_M = 40000


@dataclass(frozen=True)
class Area:
    latitude: float
    longitude: float
    display_name: str


def resolve_area(
    request: DiscoveryRequest,
    *,
    session: Any,
    user_agent: str,
    timeout: int,
) -> Area | None:
    """Geocode the requested city (preferred) or region via Nominatim."""
    place = request.city or request.region
    if not place:
        raise ValueError("city or region is required for location-based discovery")
    query = ", ".join(part for part in (place, request.region, request.country) if part)
    if request.city and request.region and request.region != request.city:
        query = ", ".join(part for part in (request.city, request.country) if part)
    url = f"{NOMINATIM_URL}/search?format=json&limit=1&q={quote(query)}"
    response = session.get(url, headers={"User-Agent": user_agent}, timeout=timeout)
    payload = response.json()
    return parse_nominatim(payload)


def parse_nominatim(payload: Any) -> Area | None:
    if not isinstance(payload, list) or not payload:
        return None
    first = payload[0]
    try:
        return Area(
            latitude=float(first["lat"]),
            longitude=float(first["lon"]),
            display_name=str(first.get("display_name", "")),
        )
    except (KeyError, TypeError, ValueError):
        return None


def build_overpass_query(
    category: str,
    latitude: float,
    longitude: float,
    categories_config: dict[str, Any],
    *,
    radius_m: int,
    limit: int,
    timeout: int = 60,
) -> str:
    """Build an Overpass QL query for the category near a coordinate."""
    key = category.strip().lower()
    filters = categories_config.get("osm_tags", {}).get(key)
    if not filters:
        logger.warning(
            "discovery.no_tag_mapping category=%s using default tag set", category
        )
        filters = categories_config.get("default_osm_tags", [])
    lines = [f"[out:json][timeout:{timeout}];", "("]
    for tag_filter in filters:
        for tag, values in tag_filter.items():
            value_list = [values] if isinstance(values, str) else list(values)
            pattern = "^(" + "|".join(re.escape(v) for v in value_list) + ")$"
            for element_type in ("node", "way"):
                lines.append(
                    f'  {element_type}["{tag}"~"{pattern}"]'
                    f"(around:{radius_m},{latitude},{longitude});"
                )
    lines.append(")")
    lines.append(f"out center {limit};")
    return "\n".join(lines)


def parse_overpass(payload: Any, request: DiscoveryRequest) -> list[DiscoveredBusiness]:
    """Convert Overpass elements into provider-neutral businesses.

    Elements sharing a business name are grouped: the first element becomes
    the primary record, the rest become additional locations (real evidence of
    a multi-site business).
    """
    elements = payload.get("elements", []) if isinstance(payload, dict) else []
    grouped: dict[str, list[dict[str, Any]]] = {}
    order: list[str] = []
    for element in elements:
        tags = element.get("tags") or {}
        name = str(tags.get("name", "")).strip()
        if not name:
            continue
        if name not in grouped:
            grouped[name] = []
            order.append(name)
        grouped[name].append(element)

    results: list[DiscoveredBusiness] = []
    for name in order[: request.limit]:
        group = grouped[name]
        primary_tags = _merged_tags(group)
        primary_element = group[0]
        city = str(primary_tags.get("addr:city", "") or request.city)
        locations = tuple(_element_location(name, element, request) for element in group)
        results.append(
            DiscoveredBusiness(
                name=name,
                website=str(
                    primary_tags.get("website")
                    or primary_tags.get("contact:website")
                    or primary_tags.get("url")
                    or ""
                ),
                phone=str(
                    primary_tags.get("phone") or primary_tags.get("contact:phone") or ""
                ),
                address=_address(primary_tags),
                city=city,
                region=request.region,
                country=request.country,
                category=request.category,
                source="overpass",
                source_url=OSM_ELEMENT_URL.format(
                    element_type=primary_element.get("type", "node"),
                    element_id=primary_element.get("id", ""),
                ),
                locations=locations,
            )
        )
    return results


def _merged_tags(group: list[dict[str, Any]]) -> dict[str, str]:
    merged: dict[str, str] = {}
    for element in group:
        for key, value in (element.get("tags") or {}).items():
            if key not in merged and value:
                merged[key] = str(value)
    return merged


def _address(tags: dict[str, Any]) -> str:
    parts = [
        str(tags.get("addr:housenumber", "") or "").strip(),
        str(tags.get("addr:street", "") or "").strip(),
    ]
    return " ".join(part for part in parts if part)


def _element_location(
    name: str, element: dict[str, Any], request: DiscoveryRequest
) -> Location:
    tags = element.get("tags") or {}
    latitude = element.get("lat")
    longitude = element.get("lon")
    center = element.get("center") or {}
    if latitude is None:
        latitude = center.get("lat")
    if longitude is None:
        longitude = center.get("lon")
    return Location(
        name=name,
        address=_address(tags),
        city=str(tags.get("addr:city", "") or request.city),
        region=request.region,
        country=request.country,
        latitude=float(latitude) if latitude is not None else None,
        longitude=float(longitude) if longitude is not None else None,
        source_url=OSM_ELEMENT_URL.format(
            element_type=element.get("type", "node"),
            element_id=element.get("id", ""),
        ),
    )


class OverpassProvider:
    """Keyless discovery over OpenStreetMap public endpoints."""

    name = "overpass"

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        session: Any = None,
        categories_config: dict[str, Any] | None = None,
    ) -> None:
        self.settings = settings or Settings.from_env(env={})
        self._session = session
        self._categories = categories_config or load_categories(
            self.settings.categories_file or None
        )

    @property
    def session(self) -> Any:
        if self._session is None:
            import requests

            self._session = requests.Session()
        return self._session

    def discover(self, request: DiscoveryRequest) -> list[DiscoveredBusiness]:
        settings = self.settings
        area = resolve_area(
            request,
            session=self.session,
            user_agent=settings.user_agent,
            timeout=settings.http_timeout,
        )
        if area is None:
            raise ValueError(
                f"could not resolve location for "
                f"{', '.join(p for p in (request.city, request.region, request.country) if p)}"
            )
        time.sleep(settings.request_delay_seconds)
        radius = CITY_RADIUS_M if request.city else REGION_RADIUS_M
        query = build_overpass_query(
            request.category,
            area.latitude,
            area.longitude,
            self._categories,
            radius_m=radius,
            limit=request.limit,
        )
        logger.info(
            "discovery.overpass area=%s radius_m=%s limit=%s",
            area.display_name,
            radius,
            request.limit,
        )
        response = self.session.post(
            OVERPASS_URL,
            data={"data": query},
            headers={"User-Agent": settings.user_agent},
            timeout=max(settings.http_timeout, 60),
        )
        payload = response.json()
        results = parse_overpass(payload, request)
        logger.info("discovery.complete provider=overpass count=%s", len(results))
        return results


__all__ = [
    "Area",
    "OverpassProvider",
    "build_overpass_query",
    "parse_nominatim",
    "parse_overpass",
    "resolve_area",
]
