from __future__ import annotations

import pytest

from app.config.defaults import load_categories
from app.discovery.base import DiscoveryRequest
from app.discovery.overpass import (
    OverpassProvider,
    build_overpass_query,
    parse_nominatim,
    parse_overpass,
    resolve_area,
)


def test_build_overpass_query_uses_category_tags() -> None:
    config = load_categories()
    query = build_overpass_query("hair salon", 30.26, -97.74, config, radius_m=5000, limit=25)
    assert "hairdresser" in query
    assert "around:5000,30.26,-97.74" in query
    assert "out center 25;" in query


def test_build_overpass_query_falls_back_to_default_tags() -> None:
    config = load_categories()
    query = build_overpass_query(
        "unmapped category xyz", 51.5, -0.1, config, radius_m=3000, limit=10
    )
    assert "hairdresser" in query
    assert "beauty" in query


def test_parse_nominatim_returns_coords() -> None:
    payload = [
        {
            "lat": "30.2672",
            "lon": "-97.7431",
            "display_name": "Austin, Travis County, Texas, USA",
            "type": "city",
        }
    ]
    area = parse_nominatim(payload)
    assert area is not None
    assert area.latitude == pytest.approx(30.2672)
    assert area.longitude == pytest.approx(-97.7431)


def test_parse_nominatim_empty_returns_none() -> None:
    assert parse_nominatim([]) is None


def test_parse_overpass_groups_multiple_locations() -> None:
    payload = {
        "elements": [
            {
                "type": "node",
                "id": 1,
                "lat": 30.2,
                "lon": -97.7,
                "tags": {
                    "name": "Glow Med Spa",
                    "website": "https://glowmedspa.example",
                    "phone": "+1 512 555 0100",
                    "addr:housenumber": "123",
                    "addr:street": "Main St",
                    "addr:city": "Austin",
                },
            },
            {
                "type": "node",
                "id": 2,
                "lat": 30.3,
                "lon": -97.8,
                "tags": {
                    "name": "Glow Med Spa",
                    "addr:housenumber": "45",
                    "addr:street": "Congress Ave",
                    "addr:city": "Austin",
                },
            },
            {
                "type": "way",
                "id": 3,
                "center": {"lat": 30.4, "lon": -97.9},
                "tags": {"name": "Luxe Nails", "contact:phone": "512-555-0999"},
            },
        ]
    }
    request = DiscoveryRequest(country="US", city="Austin", category="med spa")
    result = parse_overpass(payload, request=request)
    by_name = {b.name: b for b in result}
    assert set(by_name) == {"Glow Med Spa", "Luxe Nails"}
    glow = by_name["Glow Med Spa"]
    assert glow.website == "https://glowmedspa.example"
    assert glow.phone == "+1 512 555 0100"
    assert glow.address == "123 Main St"
    assert len(glow.locations) == 2
    assert glow.locations[0].source_url.endswith("/node/1")
    assert by_name["Luxe Nails"].phone == "512-555-0999"
    assert by_name["Luxe Nails"].category == "med spa"


def test_parse_overpass_omits_nameless_entries() -> None:
    payload = {
        "elements": [{"type": "node", "id": 9, "lat": 1.0, "lon": 2.0, "tags": {"phone": "x"}}]
    }
    assert parse_overpass(payload, DiscoveryRequest(country="US")) == []


def test_parse_overpass_respects_limit() -> None:
    payload = {
        "elements": [
            {"type": "node", "id": i, "lat": 1.0, "lon": 2.0, "tags": {"name": f"B{i}"}}
            for i in range(20)
        ]
    }
    result = parse_overpass(payload, DiscoveryRequest(country="US", limit=5))
    assert len(result) == 5


def test_resolve_area_uses_city_then_region() -> None:
    class StubResponse:
        def json(self) -> list[dict[str, object]]:
            return [{"lat": "30.1", "lon": "-97.2", "display_name": "Austin, Texas"}]

    class StubSession:
        def __init__(self) -> None:
            self.urls: list[str] = []

        def get(self, url: str, **kwargs: object) -> StubResponse:
            self.urls.append(url)
            return StubResponse()

    session = StubSession()
    area = resolve_area(
        DiscoveryRequest(country="US", region="Texas", city="Austin"),
        session=session,  # type: ignore[arg-type]
        user_agent="ua",
        timeout=5,
    )
    assert area is not None
    assert "Austin" in session.urls[0]


def test_resolve_area_requires_city_or_region() -> None:
    with pytest.raises(ValueError, match="city or region"):
        resolve_area(
            DiscoveryRequest(country="US"),
            session=object(),  # type: ignore[arg-type]
            user_agent="ua",
            timeout=5,
        )


def test_provider_name() -> None:
    assert OverpassProvider().name == "overpass"
