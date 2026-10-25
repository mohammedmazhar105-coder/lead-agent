from __future__ import annotations

import pytest

from app.cli.main import main
from app.config.settings import Settings
from app.database.db import Database
from app.database.repository import Repository
from app.models import (
    Business,
    Classification,
    Confidence,
    LeadScore,
    ScoreContribution,
    Signal,
    SignalCategory,
)


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        db_path=str(tmp_path / "cli.db"),
        cache_dir=str(tmp_path / "cache"),
        export_dir=str(tmp_path / "exports"),
    )


def _seed(settings: Settings, *, with_score: bool = True) -> int:
    database = Database(settings.db_path)
    database.initialize()
    try:
        repository = Repository(database)
        business, _ = repository.upsert_business(
            Business(name="Glow Spa", city="Austin", country="US", category="med spa")
        )
        assert business.id is not None
        repository.add_signal(
            Signal(
                business_id=business.id,
                category=SignalCategory.OPERATIONAL,
                key="online_booking",
                value="book",
                evidence="Book Now button on the homepage",
                confidence=Confidence.VERIFIED,
                source_url="https://glow.example/",
                source_type="website",
            )
        )
        if with_score:
            repository.save_score(
                LeadScore(
                    business_id=business.id,
                    total=40,
                    classification=Classification.LOW_PRIORITY,
                    fit=25,
                    complexity=13,
                    automation=2,
                    buying=0,
                    contributions=(
                        ScoreContribution(
                            component="fit",
                            key="target_category_exact",
                            label="Exact target category",
                            points=15.0,
                            confidence=Confidence.VERIFIED,
                            evidence="Category 'med spa' is a target category",
                        ),
                        ScoreContribution(
                            component="buying",
                            key="new_location",
                            label="Recent/new location",
                            points=7.0,
                            confidence=Confidence.INFERRED,
                            evidence="opened a second location",
                        ),
                    ),
                    scored_at="2026-10-19T00:00:00+00:00",
                )
            )
        return business.id
    finally:
        database.close()


def test_evidence_prints_signals_and_contributions(settings, capsys) -> None:
    business_id = _seed(settings)
    code = main(["evidence", "--business-id", str(business_id)], settings=settings)
    assert code == 0
    out = capsys.readouterr().out
    assert "business_id=" in out and "name='Glow Spa'" in out
    assert "signals=1" in out
    assert (
        "signal key=online_booking confidence=VERIFIED source=website "
        "evidence='Book Now button on the homepage'" in out
    )
    assert "score total=40 classification=LOW PRIORITY" in out
    assert (
        "contribution component=fit key=target_category_exact points=15.0 "
        "confidence=VERIFIED" in out
    )
    assert "contribution component=buying key=new_location points=7.0" in out


def test_evidence_missing_business_exits_1(settings, capsys) -> None:
    code = main(["evidence", "--business-id", "999"], settings=settings)
    assert code == 1
    assert "error: business 999 not found" in capsys.readouterr().err


def test_evidence_without_score_prints_none(settings, capsys) -> None:
    business_id = _seed(settings, with_score=False)
    code = main(["evidence", "--business-id", str(business_id)], settings=settings)
    assert code == 0
    out = capsys.readouterr().out
    assert "signals=1" in out
    assert "score none" in out
    assert "contribution" not in out


def test_evidence_is_read_only(settings) -> None:
    from pathlib import Path

    business_id = _seed(settings)
    db_path = Path(settings.db_path)
    before = db_path.read_bytes()
    assert main(["evidence", "--business-id", str(business_id)], settings=settings) == 0
    assert db_path.read_bytes() == before


def test_evidence_excerpts_are_single_line_and_truncated(settings, capsys) -> None:
    database = Database(settings.db_path)
    database.initialize()
    try:
        repository = Repository(database)
        business, _ = repository.upsert_business(
            Business(name="Glow Spa", city="Austin", country="US", category="med spa")
        )
        assert business.id is not None
        repository.add_signal(
            Signal(
                business_id=business.id,
                category=SignalCategory.OPERATIONAL,
                key="hours_detail",
                value="hours",
                evidence=("line one\nline two   " + "x" * 300),
                confidence=Confidence.INFERRED,
                source_type="website",
            )
        )
        business_id = business.id
    finally:
        database.close()

    assert main(["evidence", "--business-id", str(business_id)], settings=settings) == 0
    out = capsys.readouterr().out
    evidence_lines = [
        ln for ln in out.splitlines() if ln.startswith("signal key=")
    ]
    assert len(evidence_lines) == 1
    assert "line one line two" in evidence_lines[0]
    assert "..." in evidence_lines[0]
    assert len(evidence_lines[0]) < 250
