"""OpenStreetMap discovery provider (Nominatim geocoding + Overpass query).

Free, keyless, public data. Usage follows the public usage policies:
identifying User-Agent, throttled requests, bounded result counts. No CAPTCHA
or anti-bot bypasses are used, and no authenticated endpoints are involved.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from math import asin, cos, radians, sin, sqrt
from typing import Any
from urllib.parse import quote

from app.config.defaults import load_categories
from app.config.settings import Settings
from app.database.dedup import normalize_address, normalize_domain, phone_last10
from app.discovery.base import DiscoveredBusiness, DiscoveryRequest
from app.discovery.classification import (
    classification_tags,
    classify_business_type,
    is_retail,
)
from app.logging_utils import get_logger
from app.models import Location

logger = get_logger(__name__)

NOMINATIM_URL = "https://nominatim.openstreetmap.org"
OVERPASS_URL = "https://overpass-api.de/api/interpreter"
OSM_ELEMENT_URL = "https://www.openstreetmap.org/{element_type}/{element_id}"

CITY_RADIUS_M = 8000
REGION_RADIUS_M = 40000
# Two elements may only be grouped as one business if their coordinates agree
# to within this distance (or coordinates are missing and identity keys decide).
SAME_BUSINESS_MAX_DISTANCE_M = 5000

_MAX_ATTEMPTS = 3
_RETRYABLE_STATUSES = frozenset({408, 429, 502, 503, 504})
_MAX_BACKOFF_SECONDS = 8.0


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def _retry_delay(response: Any, attempt: int) -> float:
    headers = getattr(response, "headers", None) or {}
    try:
        retry_after = str(headers.get("Retry-After", ""))
        if retry_after:
            return min(_MAX_BACKOFF_SECONDS, max(0.0, float(retry_after)))
    except (TypeError, ValueError):
        pass
    return min(_MAX_BACKOFF_SECONDS, 1.0 * (2**attempt))


def _request_json(fetch: Callable[[], Any], *, service: str) -> Any:
    """Perform an HTTP request with bounded retries and friendly errors.

    Retries transient failures (408/429/502/503/504 and network errors) with
    capped exponential backoff, honouring ``Retry-After`` when present. Any
    other outcome raises ``ValueError`` with a message naming ``service``.
    """
    last_detail = "no response"
    next_delay = 1.0
    for attempt in range(_MAX_ATTEMPTS):
        if attempt:
            _sleep(next_delay)
        try:
            response = fetch()
        except Exception as exc:  # noqa: BLE001 - surfaced as a clean domain error
            last_detail = f"network error: {exc}"
            next_delay = _retry_delay(None, attempt)
            continue
        status = getattr(response, "status_code", 0)
        if status == 200:
            try:
                return response.json()
            except (ValueError, TypeError):
                raise ValueError(f"{service} returned a non-JSON response") from None
        last_detail = f"HTTP {status}"
        if status not in _RETRYABLE_STATUSES:
            raise ValueError(f"{service} request failed: HTTP {status}")
        next_delay = _retry_delay(response, attempt)
    raise ValueError(
        f"{service} request failed after {_MAX_ATTEMPTS} attempts: {last_detail}"
    )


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
    parts = [place]
    region = (request.region or "").strip()
    if region and region.lower() != place.lower():
        parts.append(region)
    if request.country:
        parts.append(request.country)
    query = ", ".join(parts)
    url = f"{NOMINATIM_URL}/search?format=json&limit=1&q={quote(query)}"
    payload = _request_json(
        lambda: session.get(url, headers={"User-Agent": user_agent}, timeout=timeout),
        service="Nominatim",
    )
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
    lines.append(");")
    lines.append(f"out center {limit};")
    return "\n".join(lines)


def parse_overpass(
    payload: Any,
    request: DiscoveryRequest,
    *,
    categories_config: dict[str, Any] | None = None,
) -> list[DiscoveredBusiness]:
    """Convert Overpass elements into provider-neutral businesses.

    Elements are grouped into one business only when they share a name AND
    identity evidence (same phone, website/domain or address) within
    :data:`SAME_BUSINESS_MAX_DISTANCE_M`. Shared names alone never merge
    distinct businesses.

    Broad searches (for example ``beauty salon``) can match *retail* shops that
    merely share an OpenStreetMap tag. Results are classified from their actual
    tags and confidently-retail shops are excluded, while records with
    incomplete tags are preserved.
    """
    config = categories_config if categories_config is not None else load_categories()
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
    for name in order:
        for cluster in _cluster_elements(grouped[name]):
            merged = _merged_tags(cluster)
            if is_retail(merged, config):
                logger.info(
                    "discovery.excluded_retail name=%s query_category=%s tags=%s",
                    name,
                    request.category,
                    classification_tags(merged),
                )
                continue
            if len(results) >= request.limit:
                return results
            results.append(_business_from_cluster(name, cluster, request, config))
    return results


def _business_from_cluster(
    name: str,
    cluster: list[dict[str, Any]],
    request: DiscoveryRequest,
    categories_config: dict[str, Any],
) -> DiscoveredBusiness:
    primary_tags = _merged_tags(cluster)
    primary_element = cluster[0]
    city = str(primary_tags.get("addr:city", "") or request.city)
    locations = tuple(_element_location(name, element, request) for element in cluster)
    return DiscoveredBusiness(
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
        category=classify_business_type(primary_tags, request.category, categories_config),
        source="overpass",
        source_url=OSM_ELEMENT_URL.format(
            element_type=primary_element.get("type", "node"),
            element_id=primary_element.get("id", ""),
        ),
        locations=locations,
        query_category=request.category,
        tags=tuple(sorted(primary_tags.items())),
    )


def _identity_keys(element: dict[str, Any]) -> set[str]:
    """Identity evidence for one OSM element: phone, domain or full address."""
    tags = element.get("tags") or {}
    keys: set[str] = set()
    for raw in (tags.get("phone"), tags.get("contact:phone")):
        last10 = phone_last10(str(raw or ""))
        if last10:
            keys.add(f"phone:{last10}")
    for raw in (tags.get("website"), tags.get("contact:website"), tags.get("url")):
        domain = normalize_domain(str(raw or ""))
        if domain:
            keys.add(f"domain:{domain}")
    if tags.get("addr:housenumber") and tags.get("addr:street"):
        keys.add(f"address:{normalize_address(_address(tags))}")
    return keys


def _element_coords(element: dict[str, Any]) -> tuple[float, float] | None:
    latitude = element.get("lat")
    longitude = element.get("lon")
    center = element.get("center") or {}
    if latitude is None:
        latitude = center.get("lat")
    if longitude is None:
        longitude = center.get("lon")
    if latitude is None or longitude is None:
        return None
    return float(latitude), float(longitude)


def _haversine_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1 = a
    lat2, lon2 = b
    dlat = radians(lat2 - lat1)
    dlon = radians(lon2 - lon1)
    h = (
        sin(dlat / 2) ** 2
        + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlon / 2) ** 2
    )
    return 2 * 6371000 * asin(sqrt(h))


def _within_distance(
    a: dict[str, Any], b: dict[str, Any], max_distance_m: int
) -> bool:
    coords_a = _element_coords(a)
    coords_b = _element_coords(b)
    if coords_a is None or coords_b is None:
        return True  # distance unknown: identity keys alone decide
    return _haversine_m(coords_a, coords_b) <= max_distance_m


def _cluster_elements(
    elements: list[dict[str, Any]],
) -> list[list[dict[str, Any]]]:
    """Union-find grouping: shared identity key AND distance guard."""
    parent = list(range(len(elements)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(left: int, right: int) -> None:
        root_left, root_right = find(left), find(right)
        if root_left != root_right:
            parent[root_right] = root_left

    keys = [_identity_keys(element) for element in elements]
    for i in range(len(elements)):
        for j in range(i + 1, len(elements)):
            if not (keys[i] and keys[j]) or not (keys[i] & keys[j]):
                continue
            if _within_distance(elements[i], elements[j], SAME_BUSINESS_MAX_DISTANCE_M):
                union(i, j)

    clusters: dict[int, list[dict[str, Any]]] = {}
    for index, element in enumerate(elements):
        clusters.setdefault(find(index), []).append(element)
    return list(clusters.values())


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
    coords = _element_coords(element)
    return Location(
        name=name,
        address=_address(tags),
        city=str(tags.get("addr:city", "") or request.city),
        region=request.region,
        country=request.country,
        latitude=coords[0] if coords else None,
        longitude=coords[1] if coords else None,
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
        if settings.request_delay_seconds > 0:
            _sleep(settings.request_delay_seconds)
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
        payload = _request_json(
            lambda: self.session.post(
                OVERPASS_URL,
                data={"data": query},
                headers={"User-Agent": settings.user_agent},
                timeout=max(settings.http_timeout, 60),
            ),
            service="Overpass",
        )
        results = parse_overpass(payload, request, categories_config=self._categories)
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
