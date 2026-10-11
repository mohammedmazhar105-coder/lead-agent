from __future__ import annotations

import pytest

from app.config.defaults import load_categories
from app.discovery.base import DiscoveryRequest
from app.discovery.classification import (
    RETAIL,
    SERVICE,
    UNKNOWN,
    classify_business_type,
    classify_osm_tags,
    is_retail,
)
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


def test_build_overpass_query_terminates_union_blocks_after_closing_paren() -> None:
    config = load_categories()
    query = build_overpass_query("med spa", 30.26, -97.74, config, radius_m=5000, limit=5)
    assert query.strip().endswith(");\nout center 5;")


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
                "lat": 30.21,
                "lon": -97.71,
                "tags": {
                    "name": "Glow Med Spa",
                    "website": "https://glowmedspa.example",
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


def test_parse_overpass_same_name_without_identity_stays_separate() -> None:
    payload = {
        "elements": [
            {
                "type": "node",
                "id": 1,
                "lat": 30.2,
                "lon": -97.7,
                "tags": {
                    "name": "Glow Med Spa",
                    "addr:housenumber": "123",
                    "addr:street": "Main St",
                    "addr:city": "Austin",
                },
            },
            {
                "type": "node",
                "id": 2,
                "lat": 30.21,
                "lon": -97.71,
                "tags": {
                    "name": "Glow Med Spa",
                    "addr:housenumber": "45",
                    "addr:street": "Congress Ave",
                    "addr:city": "Austin",
                },
            },
        ]
    }
    result = parse_overpass(payload, DiscoveryRequest(country="US", city="Austin"))
    assert len(result) == 2
    assert all(len(b.locations) == 1 for b in result)


def test_parse_overpass_shared_identity_far_apart_stays_separate() -> None:
    payload = {
        "elements": [
            {
                "type": "node",
                "id": 1,
                "lat": 30.2,
                "lon": -97.7,
                "tags": {"name": "Glow Med Spa", "website": "https://glowmedspa.example"},
            },
            {
                "type": "node",
                "id": 2,
                "lat": 45.0,
                "lon": -100.0,
                "tags": {"name": "Glow Med Spa", "website": "https://glowmedspa.example"},
            },
        ]
    }
    result = parse_overpass(payload, DiscoveryRequest(country="US", city="Austin"))
    assert len(result) == 2


def test_parse_overpass_shared_phone_format_merges() -> None:
    payload = {
        "elements": [
            {
                "type": "node",
                "id": 1,
                "lat": 30.2,
                "lon": -97.7,
                "tags": {"name": "Luxe Nails", "phone": "+1 512 555 0999"},
            },
            {
                "type": "node",
                "id": 2,
                "lat": 30.22,
                "lon": -97.72,
                "tags": {"name": "Luxe Nails", "contact:phone": "512-555-0999"},
            },
        ]
    }
    result = parse_overpass(payload, DiscoveryRequest(country="US", city="Austin"))
    assert len(result) == 1
    assert len(result[0].locations) == 2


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


def test_classify_osm_tags_distinguishes_retail_service_unknown() -> None:
    config = load_categories()
    # Retail-only shops matched by a broad "beauty salon" query.
    assert classify_osm_tags({"shop": "cosmetics"}, config) == RETAIL
    assert classify_osm_tags({"shop": "perfumery"}, config) == RETAIL
    # Personal-care service businesses, including legitimate salons/spas.
    assert classify_osm_tags({"shop": "beauty"}, config) == SERVICE
    assert classify_osm_tags({"shop": "hairdresser"}, config) == SERVICE
    assert classify_osm_tags({"amenity": "spa"}, config) == SERVICE
    # A service signal wins even when a retail tag is also present.
    assert classify_osm_tags({"shop": "cosmetics", "amenity": "spa"}, config) == SERVICE
    # Incomplete tags are never classified as retail.
    assert classify_osm_tags({}, config) == UNKNOWN
    assert classify_osm_tags({"name": "Mystery"}, config) == UNKNOWN
    assert is_retail({"shop": "cosmetics"}, config) is True
    assert is_retail({"shop": "beauty"}, config) is False


def test_parse_overpass_excludes_retail_but_keeps_salons() -> None:
    payload = {
        "elements": [
            {
                "type": "node",
                "id": 1,
                "lat": 30.2,
                "lon": -97.7,
                "tags": {"name": "Ulta Beauty", "shop": "cosmetics"},
            },
            {
                "type": "node",
                "id": 2,
                "lat": 30.21,
                "lon": -97.71,
                "tags": {"name": "Bath & Body Works", "shop": "cosmetics"},
            },
            {
                "type": "node",
                "id": 3,
                "lat": 30.22,
                "lon": -97.72,
                "tags": {"name": "Lush", "shop": "cosmetics"},
            },
            {
                "type": "node",
                "id": 4,
                "lat": 30.23,
                "lon": -97.73,
                "tags": {"name": "Glow Beauty Salon", "shop": "beauty"},
            },
            {
                "type": "node",
                "id": 5,
                "lat": 30.24,
                "lon": -97.74,
                # Incomplete tags: must be kept, not excluded.
                "tags": {"name": "Mystery Beauty Bar"},
            },
        ]
    }
    request = DiscoveryRequest(country="US", city="Austin", category="beauty salon")
    result = parse_overpass(payload, request=request)
    names = {b.name for b in result}
    assert names == {"Glow Beauty Salon", "Mystery Beauty Bar"}


def test_parse_overpass_records_category_and_tag_provenance() -> None:
    payload = {
        "elements": [
            {
                "type": "node",
                "id": 1,
                "lat": 30.2,
                "lon": -97.7,
                "tags": {"name": "Glow Beauty Salon", "shop": "beauty"},
            }
        ]
    }
    request = DiscoveryRequest(country="US", city="Austin", category="beauty salon")
    result = parse_overpass(payload, request=request)
    assert len(result) == 1
    business = result[0]
    # Requested search category is preserved separately from the actual tags.
    assert business.category == "beauty salon"
    assert business.query_category == "beauty salon"
    assert ("shop", "beauty") in business.tags


def test_classify_business_type_derives_specific_category_from_tags() -> None:
    config = load_categories()
    # A broad query must still surface the true, tag-evidenced business type.
    assert classify_business_type({"shop": "nail salon"}, "med spa", config) == "nail salon"
    assert classify_business_type({"shop": "hairdresser"}, "beauty salon", config) == "hair salon"
    assert classify_business_type({"shop": "barber"}, "beauty salon", config) == "barbershop"
    assert classify_business_type({"shop": "massage"}, "spa", config) == "massage salon"


def test_classify_business_type_keeps_requested_when_tags_ambiguous() -> None:
    config = load_categories()
    # shop=beauty does not distinguish a med spa from a beauty salon.
    assert classify_business_type({"shop": "beauty"}, "med spa", config) == "med spa"
    # Incomplete tags must never discard the requested category.
    assert classify_business_type({}, "med spa", config) == "med spa"
    assert classify_business_type({"phone": "123"}, "beauty salon", config) == "beauty salon"


def test_parse_overpass_derives_specific_category_from_tags() -> None:
    payload = {
        "elements": [
            {
                "type": "node",
                "id": 1,
                "lat": 30.2,
                "lon": -97.7,
                "tags": {"name": "Precision Cuts", "shop": "hairdresser"},
            },
            {
                "type": "node",
                "id": 2,
                "lat": 30.3,
                "lon": -97.8,
                "tags": {"name": "City Nails", "shop": "nail salon"},
            },
        ]
    }
    request = DiscoveryRequest(country="US", city="Austin", category="med spa")
    by_name = {b.name: b for b in parse_overpass(payload, request)}
    assert by_name["Precision Cuts"].category == "hair salon"
    assert by_name["Precision Cuts"].query_category == "med spa"
    assert by_name["City Nails"].category == "nail salon"


def test_resolve_area_uses_city_then_region() -> None:
    class StubResponse:
        status_code = 200
        headers: dict[str, str] = {}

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
    assert "Texas" in session.urls[0]
    assert "US" in session.urls[0]


def test_resolve_area_region_only_not_duplicated() -> None:
    class StubResponse:
        status_code = 200
        headers: dict[str, str] = {}

        def json(self) -> list[dict[str, object]]:
            return [{"lat": "30.1", "lon": "-97.2", "display_name": "Texas"}]

    class StubSession:
        def __init__(self) -> None:
            self.urls: list[str] = []

        def get(self, url: str, **kwargs: object) -> StubResponse:
            self.urls.append(url)
            return StubResponse()

    session = StubSession()
    resolve_area(
        DiscoveryRequest(country="US", region="Texas"),
        session=session,  # type: ignore[arg-type]
        user_agent="ua",
        timeout=5,
    )
    from urllib.parse import unquote

    query = unquote(session.urls[0])
    assert query.count("Texas") == 1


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


# --- OSM tag values (underscore convention) -------------------------------


def test_build_overpass_query_nail_salon_uses_osm_tag_value() -> None:
    config = load_categories()
    query = build_overpass_query("nail salon", 30.26, -97.74, config, radius_m=5000, limit=10)
    assert "nail_salon" in query


def test_build_overpass_query_tanning_salon_uses_osm_tag_value() -> None:
    config = load_categories()
    query = build_overpass_query("tanning salon", 30.26, -97.74, config, radius_m=5000, limit=10)
    assert "tanning_salon" in query


def test_build_overpass_query_default_tags_include_underscore_values() -> None:
    config = load_categories()
    query = build_overpass_query(
        "unmapped category xyz", 51.5, -0.1, config, radius_m=3000, limit=10
    )
    assert "nail_salon" in query
    assert "tanning_salon" in query


# --- HTTP hardening: status validation, retries, friendly errors ----------


class _RetryResponse:
    def __init__(self, status: int, headers: dict[str, str] | None = None) -> None:
        self.status_code = status
        self.headers = headers or {}

    def json(self) -> list[dict[str, object]]:
        if self.status_code != 200:
            raise ValueError(f"HTTP {self.status_code}")
        return [{"lat": "30.1", "lon": "-97.2", "display_name": "Austin, Texas"}]


class _RetrySession:
    def __init__(
        self,
        statuses: list[int],
        headers_by_call: dict[int, dict[str, str]] | None = None,
    ) -> None:
        self.statuses = list(statuses)
        self.headers_by_call = headers_by_call or {}
        self.calls = 0

    def get(self, url: str, **kwargs: object) -> _RetryResponse:
        self.calls += 1
        status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        return _RetryResponse(status, self.headers_by_call.get(self.calls))


def test_resolve_area_retries_transient_failures_with_backoff(monkeypatch) -> None:
    import app.discovery.overpass as overpass_mod

    sleeps: list[float] = []
    monkeypatch.setattr(overpass_mod.time, "sleep", sleeps.append)
    session = _RetrySession(
        [429, 504, 200],
        headers_by_call={1: {"Retry-After": "3"}},
    )
    area = resolve_area(
        DiscoveryRequest(country="US", city="Austin"),
        session=session,  # type: ignore[arg-type]
        user_agent="ua",
        timeout=5,
    )
    assert area is not None
    assert session.calls == 3
    assert sleeps == [3.0, 2.0]


def test_resolve_area_bounded_retries_then_friendly_error(monkeypatch) -> None:
    import app.discovery.overpass as overpass_mod

    sleeps: list[float] = []
    monkeypatch.setattr(overpass_mod.time, "sleep", sleeps.append)
    session = _RetrySession([504, 504, 504, 504])
    with pytest.raises(
        ValueError, match="Nominatim request failed after 3 attempts: HTTP 504"
    ):
        resolve_area(
            DiscoveryRequest(country="US", city="Austin"),
            session=session,  # type: ignore[arg-type]
            user_agent="ua",
            timeout=5,
        )
    assert session.calls == 3
    assert len(sleeps) == 2
    assert sleeps[1] > sleeps[0]


def test_resolve_area_fails_fast_on_non_retryable_status() -> None:
    session = _RetrySession([403, 200, 200])
    with pytest.raises(ValueError, match="Nominatim request failed: HTTP 403"):
        resolve_area(
            DiscoveryRequest(country="US", city="Austin"),
            session=session,  # type: ignore[arg-type]
            user_agent="ua",
            timeout=5,
        )
    assert session.calls == 1


def test_resolve_area_non_json_response_friendly_error() -> None:
    class HtmlSession:
        def __init__(self) -> None:
            self.calls = 0

        def get(self, url: str, **kwargs: object) -> object:
            self.calls += 1

            class Response:
                status_code = 200
                headers: dict[str, str] = {}

                def json(self) -> object:
                    raise ValueError("not json")

            return Response()

    session = HtmlSession()
    with pytest.raises(ValueError, match="Nominatim returned a non-JSON response"):
        resolve_area(
            DiscoveryRequest(country="US", city="Austin"),
            session=session,  # type: ignore[arg-type]
            user_agent="ua",
            timeout=5,
        )
    assert session.calls == 1


def test_resolve_area_network_error_friendly_error(monkeypatch) -> None:
    import app.discovery.overpass as overpass_mod

    monkeypatch.setattr(overpass_mod.time, "sleep", lambda _s: None)

    class BrokenSession:
        def __init__(self) -> None:
            self.calls = 0

        def get(self, url: str, **kwargs: object) -> object:
            self.calls += 1
            raise ConnectionError("connection refused")

    session = BrokenSession()
    with pytest.raises(ValueError, match="Nominatim request failed after 3 attempts"):
        resolve_area(
            DiscoveryRequest(country="US", city="Austin"),
            session=session,  # type: ignore[arg-type]
            user_agent="ua",
            timeout=5,
        )
    assert session.calls == 3


# --- provider-level HTTP hardening ----------------------------------------


class _ProviderNominatimResponse:
    status_code = 200
    headers: dict[str, str] = {}

    def json(self) -> list[dict[str, object]]:
        return [{"lat": "30.2672", "lon": "-97.7431", "display_name": "Austin, Texas"}]


class _ProviderOverpassResponse:
    def __init__(self, status: int) -> None:
        self.status_code = status
        self.headers: dict[str, str] = {}

    def json(self) -> dict[str, object]:
        if self.status_code != 200:
            raise ValueError(f"HTTP {self.status_code}")
        return {
            "elements": [
                {
                    "type": "node",
                    "id": 1,
                    "lat": 30.3,
                    "lon": -97.8,
                    "tags": {"name": "Polish Nail Bar", "shop": "nail_salon"},
                }
            ]
        }


class _ProviderSession:
    def __init__(self, post_statuses: list[int]) -> None:
        self.post_statuses = list(post_statuses)
        self.get_calls = 0
        self.post_calls = 0

    def get(self, url: str, **kwargs: object) -> _ProviderNominatimResponse:
        self.get_calls += 1
        return _ProviderNominatimResponse()

    def post(self, url: str, **kwargs: object) -> _ProviderOverpassResponse:
        self.post_calls += 1
        status = self.post_statuses.pop(0) if len(self.post_statuses) > 1 else self.post_statuses[0]
        return _ProviderOverpassResponse(status)


def test_provider_discover_retries_overpass_transient_errors(monkeypatch) -> None:
    import app.discovery.overpass as overpass_mod
    from app.config.settings import Settings

    monkeypatch.setattr(overpass_mod.time, "sleep", lambda _s: None)
    session = _ProviderSession([504, 200])
    provider = OverpassProvider(
        Settings(request_delay_seconds=0.0), session=session  # type: ignore[arg-type]
    )
    results = provider.discover(
        DiscoveryRequest(country="US", city="Austin", category="nail salon", limit=5)
    )
    assert session.post_calls == 2
    assert len(results) == 1
    assert results[0].name == "Polish Nail Bar"


def test_provider_discover_overpass_failure_raises_friendly_error(monkeypatch) -> None:
    import app.discovery.overpass as overpass_mod
    from app.config.settings import Settings

    monkeypatch.setattr(overpass_mod.time, "sleep", lambda _s: None)
    session = _ProviderSession([429, 429, 429])
    provider = OverpassProvider(
        Settings(request_delay_seconds=0.0), session=session  # type: ignore[arg-type]
    )
    with pytest.raises(ValueError, match="Overpass request failed after 3 attempts: HTTP 429"):
        provider.discover(
            DiscoveryRequest(country="US", city="Austin", category="nail salon", limit=5)
        )
    assert session.post_calls == 3
