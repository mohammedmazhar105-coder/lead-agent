"""Transparent OSM-tag classification for discovery results.

Broad searches (for example ``beauty salon``) can match *retail* shops that
share an OpenStreetMap tag with the intended personal-care *service*
businesses. This module keeps the requested search category separate from the
business's actual tags and applies an explicit, testable policy:

- a business is ``retail`` only when a tag *positively* indicates retail
  (e.g. ``shop=cosmetics``) and nothing indicates a service;
- any explicit service tag wins (e.g. ``shop=beauty``, ``amenity=spa``);
- records with incomplete tags are ``unknown`` and are never excluded, so a
  legitimate salon or spa without full tags is preserved.

The policy lives in ``categories.json`` under ``business_classification`` so it
can be tuned per deployment without code changes.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.config.defaults import load_categories, normalize_category

RETAIL = "retail"
SERVICE = "service"
UNKNOWN = "unknown"

_RELEVANT_KEYS = ("shop", "amenity", "leisure")


def _normalize(value: Any) -> str:
    """Lower-case and collapse ``_``/``-``/whitespace so tag variants match."""
    try:
        text = str(value or "").strip().lower()
    except Exception:  # noqa: BLE001 - non-string tag values must not crash
        return ""
    return " ".join(text.replace("_", " ").replace("-", " ").split())


def _normalized_set(values: Any) -> frozenset[str]:
    if not values:
        return frozenset()
    return frozenset(_normalize(v) for v in values if _normalize(v))


def classify_osm_tags(
    tags: Mapping[str, Any], config: Mapping[str, Any] | None = None
) -> str:
    """Return ``"retail"``, ``"service"`` or ``"unknown"`` for one business."""
    categories = config if config is not None else load_categories()
    policy = categories.get("business_classification", {}) or {}
    retail_values = _normalized_set(policy.get("retail_shop_values"))
    service_shop = _normalized_set(policy.get("service_shop_values"))
    service_amenity = _normalized_set(policy.get("service_amenity_values"))
    service_leisure = _normalized_set(policy.get("service_leisure_values"))

    shop = _normalize(tags.get("shop"))
    amenity = _normalize(tags.get("amenity"))
    leisure = _normalize(tags.get("leisure"))

    is_service = (
        (shop and shop in service_shop)
        or (amenity and amenity in service_amenity)
        or (leisure and leisure in service_leisure)
    )
    if is_service:
        return SERVICE
    if shop and shop in retail_values:
        return RETAIL
    return UNKNOWN


def is_retail(
    tags: Mapping[str, Any], config: Mapping[str, Any] | None = None
) -> bool:
    """True only when the tags positively indicate a retail-only shop."""
    return classify_osm_tags(tags, config) == RETAIL


def classify_business_type(
    tags: Mapping[str, Any],
    requested_category: str,
    config: Mapping[str, Any] | None = None,
) -> str:
    """Canonical category derived from tags, falling back to the query.

    ``shop``/``leisure`` values that unambiguously identify a distinct type
    (for example ``shop=nail_salon``) override the requested search category, so
    a broad ``med spa`` query can still surface the true business type. Tags
    that do not distinguish types (``shop=beauty``, ``amenity=spa``) and
    incomplete records keep the requested category, so a legitimately ambiguous
    business is never mislabelled or discarded.
    """
    categories = config if config is not None else load_categories()
    policy = categories.get("business_classification", {}) or {}
    for entry in policy.get("tag_type_map", []) or []:
        tag = _normalize(entry.get("tag"))
        value = _normalize(entry.get("value"))
        if tag and value and _normalize(tags.get(tag)) == value:
            return str(entry.get("category", "")).strip()
    return normalize_category(str(requested_category or ""), categories)


def classification_tags(tags: Mapping[str, Any]) -> dict[str, str]:
    """The subset of tags relevant to classification, for audit logging."""
    return {
        key: str(tags[key])
        for key in _RELEVANT_KEYS
        if tags.get(key) not in (None, "")
    }


__all__ = [
    "RETAIL",
    "SERVICE",
    "UNKNOWN",
    "classification_tags",
    "classify_business_type",
    "classify_osm_tags",
    "is_retail",
]
