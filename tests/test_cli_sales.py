"""CLI coverage for the ``sales`` command.

Deterministic and offline: AI is disabled, so the command prints the grounded
brief and the template draft. Nothing is persisted and nothing is sent.
"""

from __future__ import annotations

import pytest

from app.cli.main import main
from app.config.settings import Settings
from app.database.db import Database
from app.database.repository import Repository
from app.models import (
    Business,
    Confidence,
    Contact,
    EmailStatus,
    Signal,
    SignalCategory,
)


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        db_path=str(tmp_path / "sales.db"),
        cache_dir=str(tmp_path / "cache"),
        export_dir=str(tmp_path / "exports"),
    )


def _seed(settings: Settings) -> int:
    database = Database(settings.db_path)
    database.initialize()
    try:
        repository = Repository(database)
        business, _ = repository.upsert_business(
            Business(
                name="Glow Med Spa",
                city="Austin",
                country="US",
                website="https://glow.example",
                domain="glow.example",
                category="med spa",
            )
        )
        assert business.id is not None
        repository.add_signal(
            Signal(
                business_id=business.id,
                category=SignalCategory.OPERATIONAL,
                key="call_to_book",
                value="yes",
                evidence="Please call us to book an appointment",
                confidence=Confidence.VERIFIED,
                source_url="https://glow.example",
                source_type="website",
            )
        )
        repository.upsert_contact(
            Contact(
                business_id=business.id,
                full_name="Jane Roe",
                title="Owner",
                role_tier=1,
                email="jane@glow.example",
                email_status=EmailStatus.VERIFIED,
                confidence=Confidence.VERIFIED,
                provider="website",
                source_url="https://glow.example/team",
                evidence="Jane Roe, Owner | email observed: jane@glow.example",
            )
        )
        return business.id
    finally:
        database.close()


def test_sales_prints_brief_and_template_draft(settings, capsys) -> None:
    business_id = _seed(settings)
    code = main(["sales", "--business-id", str(business_id)], settings=settings)
    assert code == 0
    out = capsys.readouterr().out
    assert f"business_id={business_id} observation[OBSERVED]=" in out
    assert "state=OBSERVED" in out  # brief summary
    assert "principle=cognitive_fluency" in out
    assert "draft_model=template" in out
    assert "body_begin" in out and "body_end" in out
    assert "OppleAI" in out


def test_sales_without_evidence_withholds(settings, capsys) -> None:
    database = Database(settings.db_path)
    database.initialize()
    try:
        repository = Repository(database)
        business, _ = repository.upsert_business(
            Business(
                name="Bare Spa",
                city="Austin",
                country="US",
                website="https://barespa.example",
                domain="barespa.example",
            )
        )
        assert business.id is not None
        business_id = business.id
    finally:
        database.close()

    code = main(["sales", "--business-id", str(business_id)], settings=settings)
    assert code == 0
    out = capsys.readouterr().out
    assert "observation[UNKNOWN]" in out
    assert "withhold=" in out
    # Still emits an honest, general draft rather than inventing a problem.
    assert "draft_model=template" in out


def test_sales_ai_flag_without_enablement_uses_template(settings, capsys) -> None:
    business_id = _seed(settings)
    code = main(
        ["sales", "--business-id", str(business_id), "--ai"], settings=settings
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "note=ai_disabled using_offline_template" in out
    assert "draft_model=template" in out
