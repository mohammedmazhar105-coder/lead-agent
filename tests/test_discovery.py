from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.config.settings import Settings
from app.discovery.base import DiscoveryRequest
from app.discovery.registry import get_provider, known_providers
from app.discovery.selection import resolve_selection


def test_registry_returns_fixture_provider(tmp_path: Path) -> None:
    provider = get_provider("fixture", Settings(fixture_file=str(tmp_path / "x.json")))
    assert provider.name == "fixture"


def test_registry_rejects_unknown_provider() -> None:
    with pytest.raises(ValueError, match="unknown discovery provider"):
        get_provider("definitely-not-real", Settings())


def test_known_providers_lists_defaults() -> None:
    names = known_providers()
    assert "overpass" in names
    assert "fixture" in names


def test_fixture_provider_filters_and_limits(tmp_path: Path) -> None:
    fixture = tmp_path / "businesses.json"
    fixture.write_text(
        json.dumps(
            {
                "businesses": [
                    {"name": "A Med Spa", "city": "Austin", "country": "US", "category": "med spa"},
                    {
                        "name": "B Salon",
                        "city": "Houston",
                        "country": "US",
                        "category": "beauty salon",
                    },
                    {"name": "C Spa", "city": "Manchester", "country": "UK", "category": "spa"},
                    {"name": "D Med Spa", "city": "Austin", "country": "US", "category": "med spa"},
                ]
            }
        ),
        encoding="utf-8",
    )
    provider = get_provider("fixture", Settings(fixture_file=str(fixture)))
    result = provider.discover(
        DiscoveryRequest(country="US", city="Austin", category="med spa", limit=10)
    )
    assert [b.name for b in result] == ["A Med Spa", "D Med Spa"]


def test_fixture_provider_matches_category_bidirectionally(tmp_path: Path) -> None:
    fixture = tmp_path / "businesses.json"
    fixture.write_text(
        json.dumps(
            {
                "businesses": [
                    {"name": "Solo Spa", "city": "Austin", "country": "US", "category": "spa"}
                ]
            }
        ),
        encoding="utf-8",
    )
    provider = get_provider("fixture", Settings(fixture_file=str(fixture)))
    result = provider.discover(DiscoveryRequest(country="US", category="day spa", limit=10))
    assert [b.name for b in result] == ["Solo Spa"]


def test_fixture_provider_respects_limit(tmp_path: Path) -> None:
    fixture = tmp_path / "businesses.json"
    fixture.write_text(
        json.dumps(
            {"businesses": [{"name": f"B{i}", "city": "X", "country": "US"} for i in range(10)]}
        ),
        encoding="utf-8",
    )
    provider = get_provider("fixture", Settings(fixture_file=str(fixture)))
    result = provider.discover(DiscoveryRequest(country="US", limit=3))
    assert len(result) == 3


def test_fixture_provider_requires_file(tmp_path: Path) -> None:
    provider = get_provider("fixture", Settings(fixture_file=""))
    with pytest.raises(ValueError, match="fixture file"):
        provider.discover(DiscoveryRequest(country="US"))


def test_discovery_request_defaults() -> None:
    request = DiscoveryRequest(country="US")
    assert request.limit == 50
    assert request.city == ""
    assert request.region == ""


def test_ingest_discovered_persists_and_deduplicates(tmp_path) -> None:
    from app.database.db import Database
    from app.database.repository import Repository
    from app.discovery.base import DiscoveredBusiness, ingest_discovered
    from app.models import Location

    database = Database(tmp_path / "ingest.db")
    database.initialize()
    repo = Repository(database)

    first = DiscoveredBusiness(
        name="Glow Med Spa",
        website="https://glowmedspa.example",
        city="Austin",
        region="Texas",
        country="US",
        category="med spa",
        source="overpass",
        source_url="https://www.openstreetmap.org/node/1",
        locations=(
            Location(name="Glow Med Spa", city="Austin", country="US", source_url="osm://node/1"),
            Location(name="Glow Med Spa 2", city="Austin", country="US", source_url="osm://node/2"),
        ),
    )
    results = ingest_discovered(repo, [first])
    assert results[0][1] is True
    business = results[0][0]
    assert len(repo.locations_for(business.id)) == 2

    duplicate = DiscoveredBusiness(
        name="Glow Med Spa",
        website="http://www.glowmedspa.example/",
        city="Austin",
        country="US",
        source="manual",
        source_url="https://example.org/listing",
    )
    results = ingest_discovered(repo, [duplicate])
    assert results[0][1] is False
    assert len(repo.list_businesses()) == 1
    database.close()


def test_ingest_adds_default_location_when_none_supplied(tmp_path) -> None:
    from app.database.db import Database
    from app.database.repository import Repository
    from app.discovery.base import DiscoveredBusiness, ingest_discovered

    database = Database(tmp_path / "ingest2.db")
    database.initialize()
    repo = Repository(database)
    (business, created) = ingest_discovered(
        repo,
        [DiscoveredBusiness(name="Solo Salon", city="Leeds", country="UK", source="fixture")],
    )[0]
    assert created is True
    locations = repo.locations_for(business.id)
    assert len(locations) == 1
    assert locations[0].city == "Leeds"
    database.close()


def test_ingest_records_metadata_signals_without_website(tmp_path) -> None:
    from app.database.db import Database
    from app.database.repository import Repository
    from app.discovery.base import DiscoveredBusiness, ingest_discovered
    from app.models import Confidence, Location

    database = Database(tmp_path / "meta.db")
    database.initialize()
    repo = Repository(database)
    business, _ = ingest_discovered(
        repo,
        [
            DiscoveredBusiness(
                name="No Site Chain",
                city="Austin",
                country="US",
                category="med spa",
                source="fixture",
                source_url="https://data.example/no-site",
                locations=(
                    Location(name="No Site Chain A", city="Austin", country="US"),
                    Location(name="No Site Chain B", city="Dallas", country="US"),
                ),
            )
        ],
    )[0]
    signals = repo.signals_for(business.id)
    multi = [s for s in signals if s.key == "multiple_locations"]
    assert len(multi) == 1
    assert multi[0].confidence == Confidence.VERIFIED
    assert "2" in multi[0].evidence
    assert multi[0].source_url == "https://data.example/no-site"
    database.close()


def test_ingest_metadata_signals_are_idempotent(tmp_path) -> None:
    from app.database.db import Database
    from app.database.repository import Repository
    from app.discovery.base import DiscoveredBusiness, ingest_discovered
    from app.models import Location

    database = Database(tmp_path / "meta2.db")
    database.initialize()
    repo = Repository(database)
    item = DiscoveredBusiness(
        name="Repeat Chain",
        city="Austin",
        country="US",
        category="spa",
        source="fixture",
        source_url="https://data.example/repeat",
        locations=(
            Location(name="Repeat A", city="Austin", country="US"),
            Location(name="Repeat B", city="Austin", country="US"),
        ),
    )
    ingest_discovered(repo, [item])
    ingest_discovered(repo, [item])
    business = repo.list_businesses()[0]
    multi = [s for s in repo.signals_for(business.id) if s.key == "multiple_locations"]
    assert len(multi) == 1
    database.close()


def test_ingest_single_location_records_no_metadata_signals(tmp_path) -> None:
    from app.database.db import Database
    from app.database.repository import Repository
    from app.discovery.base import DiscoveredBusiness, ingest_discovered

    database = Database(tmp_path / "meta3.db")
    database.initialize()
    repo = Repository(database)
    business, _ = ingest_discovered(
        repo,
        [DiscoveredBusiness(name="Solo", city="Leeds", country="UK", source="fixture")],
    )[0]
    assert repo.signals_for(business.id) == []
    database.close()


# --- provider/fixture selection contract -----------------------------------


def _write_empty_fixture(path: Path) -> Path:
    path.write_text(json.dumps({"businesses": []}), encoding="utf-8")
    return path


def test_selection_explicit_fixture_with_valid_path(tmp_path: Path) -> None:
    fixture = _write_empty_fixture(tmp_path / "f.json")
    selection = resolve_selection(
        provider="fixture", fixture=str(fixture), configured_fixture=""
    )
    assert selection.provider == "fixture"
    assert selection.fixture == str(fixture)


def test_selection_fixture_path_without_provider_is_offline(tmp_path: Path) -> None:
    fixture = _write_empty_fixture(tmp_path / "f.json")
    selection = resolve_selection(
        provider="", fixture=str(fixture), configured_fixture=""
    )
    assert selection.provider == "fixture"
    assert selection.fixture == str(fixture)


def test_selection_omitted_provider_and_fixture_uses_default() -> None:
    selection = resolve_selection(provider="", fixture="", configured_fixture="")
    assert selection.provider == ""
    assert selection.fixture == ""


def test_selection_case_and_whitespace_tolerant(tmp_path: Path) -> None:
    fixture = _write_empty_fixture(tmp_path / "f.json")
    selection = resolve_selection(
        provider="  FiXtUrE ", fixture=f"  {fixture}  ", configured_fixture=""
    )
    assert selection.provider == "fixture"
    assert selection.fixture == str(fixture)


def test_selection_live_provider_with_fixture_is_rejected(tmp_path: Path) -> None:
    fixture = _write_empty_fixture(tmp_path / "f.json")
    with pytest.raises(ValueError, match="fixture"):
        resolve_selection(
            provider="overpass", fixture=str(fixture), configured_fixture=""
        )


def test_selection_unknown_provider_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown discovery provider"):
        resolve_selection(provider="bogus", fixture="", configured_fixture="")


def test_selection_fixture_without_path_or_config_is_rejected() -> None:
    with pytest.raises(ValueError, match="fixture file"):
        resolve_selection(provider="fixture", fixture="", configured_fixture="")


def test_selection_fixture_path_not_a_file_is_rejected(tmp_path: Path) -> None:
    directory = tmp_path / "adir"
    directory.mkdir()
    with pytest.raises(ValueError, match="not found"):
        resolve_selection(provider="", fixture=str(directory), configured_fixture="")


def test_selection_configured_fixture_is_validated_and_not_echoed(
    tmp_path: Path,
) -> None:
    fixture = _write_empty_fixture(tmp_path / "configured.json")
    selection = resolve_selection(
        provider="fixture", fixture="", configured_fixture=str(fixture)
    )
    assert selection.provider == "fixture"
    # The explicit path stays empty: the job resolves the configured default.
    assert selection.fixture == ""


def test_selection_configured_fixture_missing_is_rejected() -> None:
    with pytest.raises(ValueError, match="not found"):
        resolve_selection(
            provider="fixture", fixture="", configured_fixture="does/not/exist.json"
        )


def test_selection_omitted_provider_without_fixture_uses_default() -> None:
    selection = resolve_selection(provider=None, fixture=None, configured_fixture=None)
    assert selection.provider == ""
    assert selection.fixture == ""
