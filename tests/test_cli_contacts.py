"""CLI coverage for the ``contacts`` command.

The website provider is stubbed in-process so no test performs network I/O.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from app.cli.main import main
from app.config.settings import Settings
from app.contacts.base import ContactDiscoveryResult
from app.database.db import Database
from app.database.repository import Repository
from app.models import Business, Confidence, Contact, EmailStatus


@dataclass
class FakeProvider:
    name: str = "website"
    contacts: tuple[Contact, ...] = ()
    reason: str = "ok"
    detail: str = ""
    pages_fetched: int = 1

    def discover(self, business, *, force=False):  # noqa: ANN001, ARG002
        return ContactDiscoveryResult(
            provider=self.name,
            contacts=self.contacts,
            pages_fetched=self.pages_fetched,
            reason=self.reason,
            detail=self.detail,
        )


def _contact(**overrides) -> Contact:
    base = {
        "business_id": 0,
        "full_name": "Jane Roe",
        "title": "Owner",
        "role_tier": 1,
        "email": "jane.roe@glow.example",
        "email_status": EmailStatus.VERIFIED,
        "confidence": Confidence.VERIFIED,
        "provider": "website",
        "source_url": "https://glow.example/team",
        "evidence": "Jane Roe, Owner",
    }
    base.update(overrides)
    return Contact(**base)


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        db_path=str(tmp_path / "contacts.db"),
        cache_dir=str(tmp_path / "cache"),
        export_dir=str(tmp_path / "exports"),
    )


def _seed(settings: Settings, *, website: str = "https://glow.example") -> int:
    database = Database(settings.db_path)
    database.initialize()
    try:
        repository = Repository(database)
        business, _ = repository.upsert_business(
            Business(
                name="Glow Spa",
                city="Austin",
                country="US",
                website=website,
                domain="glow.example" if website else "",
            )
        )
        assert business.id is not None
        return business.id
    finally:
        database.close()


@pytest.fixture
def stub_provider(monkeypatch):
    """Patch the provider the CLI service builds, so nothing hits the net."""

    holder: dict[str, FakeProvider] = {"provider": FakeProvider()}

    def fake_build(settings, notes):  # noqa: ANN001, ARG001
        return [holder["provider"]]

    monkeypatch.setattr("app.contacts.service._build_providers", fake_build)
    return holder


def test_contacts_reports_found_contacts(settings, stub_provider, capsys) -> None:
    business_id = _seed(settings)
    stub_provider["provider"] = FakeProvider(contacts=(_contact(),))
    code = main(["contacts", "--business-id", str(business_id)], settings=settings)
    assert code == 0
    out = capsys.readouterr().out
    assert f"business_id={business_id} provider=website" in out
    assert "reason=ok" in out
    assert "status=Found" in out
    assert "contacts=1" in out
    assert "emails=1" in out


def test_contacts_not_found_is_reported_without_failing(
    settings, stub_provider, capsys
) -> None:
    business_id = _seed(settings)
    stub_provider["provider"] = FakeProvider(contacts=())
    code = main(["contacts", "--business-id", str(business_id)], settings=settings)
    assert code == 0
    out = capsys.readouterr().out
    assert "status=Not Found" in out
    assert "contacts=0" in out
    # Coverage hint is surfaced (no external provider configured).
    assert "external email-discovery provider" in out


def test_contacts_failure_exits_1(settings, stub_provider, capsys) -> None:
    business_id = _seed(settings)
    stub_provider["provider"] = FakeProvider(
        contacts=(), reason="failure", detail="fetch failed"
    )
    code = main(["contacts", "--business-id", str(business_id)], settings=settings)
    assert code == 1
    assert "contact_discovery_failed" in capsys.readouterr().err


def test_contacts_no_website_is_skipped(settings, stub_provider, capsys) -> None:
    business_id = _seed(settings, website="")
    stub_provider["provider"] = FakeProvider(
        contacts=(), reason="no_website", detail="no website"
    )
    code = main(["contacts", "--business-id", str(business_id)], settings=settings)
    assert code == 0
    assert f"business_id={business_id} skipped=no_website" in capsys.readouterr().out


def test_contacts_missing_business_exits_1(settings, stub_provider, capsys) -> None:
    code = main(["contacts", "--business-id", "999"], settings=settings)
    assert code == 1
    assert "error: business 999 not found" in capsys.readouterr().err


def test_contacts_all_targets_every_business(settings, stub_provider, capsys) -> None:
    first = _seed(settings)
    database = Database(settings.db_path)
    database.initialize()
    try:
        repository = Repository(database)
        second, _ = repository.upsert_business(Business(name="Zen Spa", country="US"))
        assert second.id is not None
        second_id = second.id
    finally:
        database.close()
    stub_provider["provider"] = FakeProvider(contacts=(_contact(),))
    code = main(["contacts", "--all"], settings=settings)
    assert code == 0
    out = capsys.readouterr().out
    assert f"business_id={first} " in out
    assert f"business_id={second_id} " in out


def test_contacts_force_rechecks_within_the_freshness_window(
    settings, stub_provider, capsys
) -> None:
    business_id = _seed(settings)
    stub_provider["provider"] = FakeProvider(contacts=(_contact(),))
    assert main(["contacts", "--business-id", str(business_id)], settings=settings) == 0
    capsys.readouterr()
    # Second run without --force reuses the recent success.
    assert main(["contacts", "--business-id", str(business_id)], settings=settings) == 0
    assert "reason=fresh" in capsys.readouterr().out
    # --force re-runs.
    assert (
        main(["contacts", "--business-id", str(business_id), "--force"], settings=settings)
        == 0
    )
    assert "reason=ok" in capsys.readouterr().out


def test_contacts_does_not_send_email_or_change_scores(settings, stub_provider) -> None:
    business_id = _seed(settings)
    stub_provider["provider"] = FakeProvider(contacts=(_contact(),))
    assert main(["contacts", "--business-id", str(business_id)], settings=settings) == 0
    database = Database(settings.db_path)
    database.initialize()
    try:
        repository = Repository(database)
        # Contacts recorded; no score produced and no outreach drafts.
        assert len(repository.contacts_for(business_id)) == 1
        assert repository.latest_score(business_id) is None
    finally:
        database.close()
