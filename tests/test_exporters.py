from __future__ import annotations

import csv
import json

from app.database.repository import Repository
from app.exporters.csv_exporter import export_csv
from app.exporters.json_exporter import export_json
from app.exporters.leads import build_lead_rows
from app.models import (
    AnalysisType,
    Business,
    Classification,
    Confidence,
    LeadScore,
    Opportunity,
)


def test_export_csv_writes_header_and_rows(tmp_path) -> None:
    path = tmp_path / "out" / "leads.csv"
    rows = [
        {"id": 1, "name": "Glow", "city": "Austin", "score": 79, "classification": "WARM"},
        {"id": 2, "name": "Luxe", "city": "Dallas", "score": 80, "classification": "HOT"},
    ]
    result = export_csv(rows, path)
    assert result == path
    assert path.is_file()
    with path.open(newline="", encoding="utf-8") as handle:
        data = list(csv.DictReader(handle))
    assert len(data) == 2
    assert data[0]["name"] == "Glow"
    assert data[1]["classification"] == "HOT"


def test_export_csv_empty_rows_writes_empty_file(tmp_path) -> None:
    path = tmp_path / "leads.csv"
    result = export_csv([], path)
    assert result.is_file()
    content = path.read_text(encoding="utf-8")
    assert content.strip() == ""


def test_export_json_round_trips(tmp_path) -> None:
    path = tmp_path / "out" / "leads.json"
    rows = [{"id": 1, "name": "Glow", "score": 65, "classification": "WARM"}]
    export_json(rows, path)
    loaded = json.loads(path.read_text(encoding="utf-8"))
    assert loaded == rows


def test_export_json_empty_list(tmp_path) -> None:
    path = tmp_path / "leads.json"
    export_json([], path)
    assert json.loads(path.read_text(encoding="utf-8")) == []


def test_build_lead_rows_combines_score_and_opportunity(db) -> None:
    repo = Repository(db)
    business, _ = repo.upsert_business(
        Business(
            name="Glow",
            website="https://glow.example",
            city="Austin",
            country="US",
            category="med spa",
        )
    )
    repo.save_score(
        LeadScore(
            business_id=business.id,
            total=80,
            classification=Classification.HOT,
            fit=25,
            complexity=15,
            automation=20,
            buying=20,
        )
    )
    repo.save_opportunity(
        Opportunity(
            business_id=business.id,
            analysis_type=AnalysisType.RULE,
            pain_points=("Booking only by phone: call us to book",),
            opportunities=("Add online booking",),
            recommended_solution="Basic automation",
            recommended_package="Basic Business Automation",
            package_price_usd=500,
            estimated_monthly_value_usd=300,
            confidence=Confidence.VERIFIED,
            reasoning="test",
        )
    )
    rows = build_lead_rows(repo)
    assert len(rows) == 1
    row = rows[0]
    assert row["name"] == "Glow"
    assert row["score"] == 80
    assert row["classification"] == "HOT"
    assert row["package"] == "Basic Business Automation"
    assert row["package_price_usd"] == 500
    assert row["pain_points"] == 1
    assert row["opportunities"] == 1


def test_build_lead_rows_without_score(db) -> None:
    repo = Repository(db)
    repo.upsert_business(Business(name="NoScore", city="Leeds", country="UK"))
    rows = build_lead_rows(repo)
    assert len(rows) == 1
    assert rows[0]["score"] == ""
    assert rows[0]["classification"] == ""
    assert rows[0]["package"] == ""


def test_build_lead_rows_empty_db(db) -> None:
    repo = Repository(db)
    assert build_lead_rows(repo) == []


def test_export_pipeline_end_to_end(db, tmp_path) -> None:
    repo = Repository(db)
    repo.upsert_business(Business(name="Glow", city="Austin", country="US"))
    rows = build_lead_rows(repo)
    csv_path = export_csv(rows, tmp_path / "leads.csv")
    json_path = export_json(rows, tmp_path / "leads.json")
    assert csv_path.is_file() and json_path.is_file()
