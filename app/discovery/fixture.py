"""Fixture discovery provider: reads businesses from a local JSON file.

Used for tests, demos and offline runs. No network access.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.discovery.base import DiscoveredBusiness, DiscoveryRequest
from app.models import Location


class FixtureProvider:
    name = "fixture"

    def __init__(self, path: str | Path = "") -> None:
        self.path = str(path or "")

    def discover(self, request: DiscoveryRequest) -> list[DiscoveredBusiness]:
        if not self.path:
            raise ValueError(
                "fixture file not configured (set LEAD_AGENT_FIXTURE_FILE "
                "or pass --fixture)"
            )
        file_path = Path(self.path)
        if not file_path.is_file():
            raise ValueError(f"fixture file not found: {file_path}")
        data: dict[str, Any] = json.loads(file_path.read_text(encoding="utf-8"))
        results: list[DiscoveredBusiness] = []
        for raw in data.get("businesses", []):
            candidate = self._to_discovered(raw, request)
            if candidate is not None:
                results.append(candidate)
            if len(results) >= request.limit:
                break
        return results

    @staticmethod
    def _to_discovered(
        raw: dict[str, Any], request: DiscoveryRequest
    ) -> DiscoveredBusiness | None:
        country = str(raw.get("country", ""))
        if country.lower() != request.country.lower():
            return None
        if request.city and str(raw.get("city", "")).lower() != request.city.lower():
            return None
        if request.category:
            want = request.category.strip().lower()
            have = str(raw.get("category", "")).lower()
            if not have or (want not in have and have not in want):
                return None
        locations = tuple(
            Location(
                name=str(loc.get("name", "")),
                address=str(loc.get("address", "")),
                city=str(loc.get("city", "")),
                region=str(loc.get("region", "")),
                country=str(loc.get("country", country)),
                latitude=_maybe_float(loc.get("latitude")),
                longitude=_maybe_float(loc.get("longitude")),
                source_url=str(loc.get("source_url", "")),
            )
            for loc in raw.get("locations", [])
        )
        tags = raw.get("tags", {})
        return DiscoveredBusiness(
            name=str(raw.get("name", "")),
            website=str(raw.get("website", "")),
            phone=str(raw.get("phone", "")),
            address=str(raw.get("address", "")),
            city=str(raw.get("city", "")),
            region=str(raw.get("region", "")),
            country=country,
            category=str(raw.get("category", "")),
            source=str(raw.get("source", "fixture")),
            source_url=str(raw.get("source_url", "")),
            locations=locations,
            query_category=request.category,
            tags=tuple(sorted((str(k), str(v)) for k, v in tags.items()))
            if isinstance(tags, dict)
            else (),
        )


def _maybe_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


__all__ = ["FixtureProvider"]
