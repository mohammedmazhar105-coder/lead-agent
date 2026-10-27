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
    Signal,
    SignalCategory,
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


def _csv_cells(path) -> list[dict[str, str]]:  # noqa: ANN001
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def test_export_csv_neutralizes_formula_prefixes(tmp_path) -> None:
    hostile = ["=1+1", "+1", "-1", "@SUM(A1)", "\t=cmd", "\r=cmd"]
    path = tmp_path / "leads.csv"
    export_csv([{"value": value} for value in hostile], path)

    cells = [row["value"] for row in _csv_cells(path)]
    assert cells == ["'" + value for value in hostile]


def test_export_csv_neutralizes_formula_after_leading_whitespace(tmp_path) -> None:
    hostile = ["  =1+1", "\t@SUM(A1)", " \t\r-1"]
    path = tmp_path / "leads.csv"
    export_csv([{"value": value} for value in hostile], path)

    cells = [row["value"] for row in _csv_cells(path)]
    assert cells == ["'" + value for value in hostile]


def test_export_csv_preserves_ordinary_values(tmp_path) -> None:
    rows = [
        {
            "name": "Zoë Nails",
            "city": "Austin, TX",
            "note": 'He said "hi"',
            "multiline": "line one\nline two",
            "negative_number": -5,
            "positive_number": 12,
            "flag": True,
            "empty": None,
        }
    ]
    path = tmp_path / "leads.csv"
    export_csv(rows, path)

    cell = _csv_cells(path)[0]
    assert cell["name"] == "Zoë Nails"
    assert cell["city"] == "Austin, TX"
    assert cell["note"] == 'He said "hi"'
    assert cell["multiline"] == "line one\nline two"
    assert cell["negative_number"] == "-5"
    assert cell["positive_number"] == "12"
    assert cell["flag"] == "true"
    assert cell["empty"] == ""


def test_export_json_does_not_neutralize_values(tmp_path) -> None:
    rows = [{"value": "=1+1", "other": "-1", "at": "@SUM(A1)"}]
    path = tmp_path / "leads.json"
    export_json(rows, path)
    assert json.loads(path.read_text(encoding="utf-8")) == rows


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


def test_build_lead_rows_counts_distinct_signals(db) -> None:
    repo = Repository(db)
    business, _ = repo.upsert_business(
        Business(name="Glow", country="US", category="med spa")
    )
    for url in [
        "https://glow.example/",
        "https://glow.example/about",
        "https://glow.example/services",
    ]:
        repo.add_signal(
            Signal(
                business_id=business.id,
                category=SignalCategory.SCALE,
                key="contact_form",
                value="present",
                evidence="Contact Us",
                confidence=Confidence.INFERRED,
                source_url=url,
            )
        )
    repo.add_signal(
        Signal(
            business_id=business.id,
            category=SignalCategory.BUYING,
            key="hiring",
            value="present",
            evidence="Careers",
            confidence=Confidence.VERIFIED,
            source_url="https://glow.example/",
        )
    )
    rows = build_lead_rows(repo)
    assert rows[0]["signals"] == 2


def test_build_lead_rows_without_score(db) -> None:
    repo = Repository(db)
    repo.upsert_business(Business(name="NoScore", city="Leeds", country="UK"))
    rows = build_lead_rows(repo)
    assert len(rows) == 1
    assert rows[0]["score"] == ""
    assert rows[0]["classification"] == ""
    assert rows[0]["package"] == ""
    assert rows[0]["score_stale"] is None


def test_build_lead_rows_reports_score_staleness(db) -> None:
    from app.exporters.leads import ROW_COLUMNS

    repo = Repository(db)
    for name, city in [("Fresh", "Austin"), ("Stale", "Dallas"), ("Unscored", "Denver")]:
        repo.upsert_business(Business(name=name, city=city, country="US", category="spa"))
    businesses = {b.name: b for b in repo.list_businesses()}

    fresh = businesses["Fresh"]
    repo.save_score(
        LeadScore(
            business_id=fresh.id,
            total=50,
            classification=Classification.POSSIBLE,
            fit=15,
            complexity=10,
            automation=15,
            buying=10,
            scored_at="2026-10-07T00:00:00+00:00",
        )
    )
    repo.add_signal(
        Signal(
            business_id=fresh.id,
            category=SignalCategory.SCALE,
            key="online_booking",
            value="present",
            evidence="Book online",
            confidence=Confidence.VERIFIED,
            source_url="https://fresh.example/",
            observed_at="2026-10-06T00:00:00+00:00",
        )
    )

    stale = businesses["Stale"]
    repo.save_score(
        LeadScore(
            business_id=stale.id,
            total=40,
            classification=Classification.LOW_PRIORITY,
            fit=10,
            complexity=10,
            automation=10,
            buying=10,
            scored_at="2026-10-01T00:00:00+00:00",
        )
    )
    repo.add_signal(
        Signal(
            business_id=stale.id,
            category=SignalCategory.OPERATIONAL,
            key="call_to_book",
            value="call to book",
            evidence="Call us to book",
            confidence=Confidence.VERIFIED,
            source_url="https://stale.example/",
            observed_at="2026-10-05T00:00:00+00:00",
        )
    )

    rows = {r["name"]: r for r in build_lead_rows(repo)}
    assert rows["Fresh"]["score_stale"] is False
    assert rows["Stale"]["score_stale"] is True
    assert rows["Unscored"]["score_stale"] is None
    assert type(rows["Fresh"]["score_stale"]) is bool
    assert "score_stale" in ROW_COLUMNS


def test_export_json_serializes_score_stale_as_boolean(db, tmp_path) -> None:
    repo = Repository(db)
    fresh, _ = repo.upsert_business(
        Business(name="Fresh", city="Austin", country="US", category="spa")
    )
    repo.upsert_business(Business(name="Unscored", city="Denver", country="US", category="spa"))
    repo.save_score(
        LeadScore(
            business_id=fresh.id,
            total=50,
            classification=Classification.POSSIBLE,
            fit=15,
            complexity=10,
            automation=15,
            buying=10,
            scored_at="2026-10-07T00:00:00+00:00",
        )
    )
    loaded = json.loads(
        export_json(build_lead_rows(repo), tmp_path / "leads.json").read_text(encoding="utf-8")
    )
    rows = {r["name"]: r for r in loaded}
    assert rows["Fresh"]["score_stale"] is False
    assert type(rows["Fresh"]["score_stale"]) is bool
    assert rows["Unscored"]["score_stale"] is None


def test_export_csv_serializes_score_stale_lowercase(db, tmp_path) -> None:
    repo = Repository(db)
    fresh, _ = repo.upsert_business(
        Business(name="Fresh", city="Austin", country="US", category="spa")
    )
    repo.save_score(
        LeadScore(
            business_id=fresh.id,
            total=50,
            classification=Classification.POSSIBLE,
            fit=15,
            complexity=10,
            automation=15,
            buying=10,
            scored_at="2026-10-07T00:00:00+00:00",
        )
    )
    path = export_csv(build_lead_rows(repo), tmp_path / "leads.csv")
    with path.open(newline="", encoding="utf-8") as handle:
        data = list(csv.DictReader(handle))
    assert data[0]["score_stale"] == "false"


def test_export_csv_writes_exactly_one_row_per_input(tmp_path) -> None:
    single_path = export_csv(
        [{"id": 1, "name": "Glow", "score_stale": False}], tmp_path / "single.csv"
    )
    with single_path.open(newline="", encoding="utf-8") as handle:
        single_data = list(csv.DictReader(handle))
    assert len(single_data) == 1

    many = [{"id": i, "name": f"Co {i}", "score_stale": False} for i in range(1, 6)]
    many_path = export_csv(many, tmp_path / "many.csv")
    with many_path.open(newline="", encoding="utf-8") as handle:
        many_data = list(csv.DictReader(handle))
    assert len(many_data) == len(many) == 5


def test_export_csv_serializes_score_stale_true_and_none(tmp_path) -> None:
    path = export_csv(
        [
            {"id": 1, "name": "Fresh", "score_stale": False},
            {"id": 2, "name": "Stale", "score_stale": True},
            {"id": 3, "name": "Unscored", "score_stale": None},
        ],
        tmp_path / "leads.csv",
    )
    with path.open(newline="", encoding="utf-8") as handle:
        data = {row["name"]: row for row in csv.DictReader(handle)}
    assert data["Fresh"]["score_stale"] == "false"
    assert data["Stale"]["score_stale"] == "true"
    assert data["Unscored"]["score_stale"] == ""


def test_build_lead_rows_reports_profile_coverage(db) -> None:
    from app.exporters.leads import ROW_COLUMNS

    repo = Repository(db)
    repo.upsert_business(
        Business(
            name="Glow",
            website="https://glow.example",
            phone="+1 512 555 0100",
            address="1 Main St",
            city="Austin",
            region="TX",
            country="US",
            category="med spa",
            source="fixture",
            source_url="https://glow.example/",
        )
    )

    row = build_lead_rows(repo)[0]

    assert row["profile_completeness_pct"] == 47
    assert row["profile_verified"] == 7
    assert row["profile_inferred"] == 1
    assert row["profile_unknown"] == 9
    assert row["profile_gaps"] == (
        "locations;booking_channel;appointment_model;staff_public;"
        "services_public;hours_public;contact_email;decision_maker;"
        "website_research"
    )
    assert {
        "profile_completeness_pct",
        "profile_verified",
        "profile_inferred",
        "profile_unknown",
        "profile_gaps",
    } <= set(ROW_COLUMNS)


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
