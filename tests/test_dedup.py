from __future__ import annotations

from app.database.dedup import (
    match_keys,
    normalize_address,
    normalize_domain,
    normalize_name,
    normalize_phone,
)
from app.database.repository import Repository
from app.models import Business


def test_normalize_name() -> None:
    assert normalize_name("  Glow Med Spa, LLC ") == "glow med spa llc"
    assert normalize_name("GLOW   Med--Spa") == "glow med spa"
    assert normalize_name("") == ""


def test_normalize_domain() -> None:
    assert normalize_domain("https://www.GlowSpa.com/book?x=1") == "glowspa.com"
    assert normalize_domain("glowspa.com") == "glowspa.com"
    assert normalize_domain("") == ""
    assert normalize_domain("not a url") == ""


def test_normalize_phone() -> None:
    assert normalize_phone("+1 (512) 555-0100") == "+15125550100"
    assert normalize_phone("0161 555 0100") == "01615550100"
    assert normalize_phone("") == ""


def test_normalize_address() -> None:
    assert normalize_address("123 Main St., Suite 4") == "123 main st suite 4"
    assert normalize_address("") == ""


def test_match_keys_combination() -> None:
    business = Business(
        name="Glow Med Spa",
        domain="https://glowmedspa.example",
        phone="+1 512 555 0100",
        address="123 Main St",
        city="Austin",
    )
    keys = match_keys(business)
    assert keys["domain"] == "glowmedspa.example"
    assert keys["phone"] == "+15125550100"
    assert keys["name_city"] == "glow med spa|austin"
    assert keys["address_city"] == "123 main st|austin"


def test_dedup_by_domain_across_sources() -> None:
    repo = Repository(_db())
    repo.upsert_business(
        Business(
            name="Glow Med Spa",
            domain="glowspa.example",
            city="Austin",
            country="US",
            source="overpass",
        )
    )
    business, created = repo.upsert_business(
        Business(
            name="Glow Med Spa Austin",
            domain="https://www.glowspa.example/contact",
            city="Austin",
            country="US",
            source="manual",
        )
    )
    assert created is False
    assert business.source == "overpass"
    assert len(repo.list_businesses()) == 1


def test_dedup_by_name_and_city_across_sources() -> None:
    repo = Repository(_db())
    repo.upsert_business(
        Business(
            name="Bella Hair Studio", city="Manchester", country="UK", source="overpass"
        )
    )
    business, created = repo.upsert_business(
        Business(name="bella hair studio", city="Manchester", country="UK", source="fixture")
    )
    assert created is False
    assert len(repo.list_businesses()) == 1


def test_dedup_by_phone() -> None:
    repo = Repository(_db())
    repo.upsert_business(
        Business(name="Salon One", phone="+1 512 555 0100", city="Austin", country="US", source="a")
    )
    _, created = repo.upsert_business(
        Business(
            name="Salon Uno",
            phone="(512) 555-0100",
            city="Round Rock",
            country="US",
            source="b",
        )
    )
    assert created is False
    assert len(repo.list_businesses()) == 1


def test_dedup_by_address_and_city() -> None:
    repo = Repository(_db())
    repo.upsert_business(
        Business(name="Zen Spa", address="123 Main St", city="Austin", country="US", source="a")
    )
    _, created = repo.upsert_business(
        Business(
            name="Zen Wellness",
            address="123 main street",
            city="Austin",
            country="US",
            source="b",
        )
    )
    assert created is False
    assert len(repo.list_businesses()) == 1


def test_distinct_businesses_not_merged() -> None:
    repo = Repository(_db())
    repo.upsert_business(
        Business(
            name="Glow Med Spa",
            domain="glowa.example",
            phone="+1 512 555 0100",
            city="Austin",
            country="US",
        )
    )
    _, created = repo.upsert_business(
        Business(
            name="Luxe Nail Bar",
            domain="luxea.example",
            phone="+1 512 555 0999",
            city="Austin",
            country="US",
        )
    )
    assert created is True
    assert len(repo.list_businesses()) == 2


def test_partial_overlap_does_not_merge_without_key() -> None:
    repo = Repository(_db())
    repo.upsert_business(Business(name="Glow Med Spa", city="Austin", country="US", source="a"))
    _, created = repo.upsert_business(
        Business(name="Glow Med Spa", city="Dallas", country="US", source="b")
    )
    # Same name, different city, no shared domain/phone/address -> distinct.
    assert created is True
    assert len(repo.list_businesses()) == 2


def test_no_identity_keys_means_no_false_merge() -> None:
    keys = match_keys(Business(name="", city=""))
    assert all(not value for value in keys.values())
    repo = Repository(_db())
    _, created = repo.upsert_business(Business(name="", city="", country="US"))
    assert created is True


def _db():
    import tempfile
    from pathlib import Path

    from app.database.db import Database

    tmp = Path(tempfile.mkdtemp()) / "dedup.db"
    database = Database(tmp)
    database.initialize()
    return database
