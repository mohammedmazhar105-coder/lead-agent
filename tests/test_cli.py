from __future__ import annotations

import json

import pytest

from app.cli.main import main
from app.config.settings import Settings
from app.database.db import Database
from app.database.repository import Repository
from app.models import AnalysisType, Business, Confidence, Opportunity, Signal, SignalCategory


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        db_path=str(tmp_path / "cli.db"),
        cache_dir=str(tmp_path / "cache"),
        export_dir=str(tmp_path / "exports"),
        request_delay_seconds=0.0,
        fixture_file=str(tmp_path / "fixture.json"),
    )


def _write_fixture(path, businesses: list[dict]) -> None:
    path.write_text(json.dumps({"businesses": businesses}), encoding="utf-8")


def _open_repo(settings: Settings) -> Repository:
    database = Database(settings.db_path)
    database.initialize()
    return Repository(database)


def test_cli_discover_with_fixture(settings, tmp_path, capsys) -> None:
    _write_fixture(
        tmp_path / "fixture.json",
        [
            {"name": "Glow Spa", "city": "Austin", "country": "US", "category": "spa"},
            {"name": "Luxe Spa", "city": "Dallas", "country": "US", "category": "spa"},
            {"name": "UK Spa", "city": "Leeds", "country": "UK", "category": "spa"},
        ],
    )
    code = main(
        ["discover", "--country", "US", "--category", "spa", "--provider", "fixture"],
        settings=settings,
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "discovered=2" in out
    assert "new=2" in out

    repo = _open_repo(settings)
    assert len(repo.list_businesses()) == 2


def test_cli_discover_deduplicates_on_rerun(settings, tmp_path) -> None:
    _write_fixture(
        tmp_path / "fixture.json",
        [{"name": "Glow Spa", "city": "Austin", "country": "US", "category": "spa"}],
    )
    args = ["discover", "--country", "US", "--category", "spa", "--provider", "fixture"]
    assert main(args, settings=settings) == 0
    assert main(args, settings=settings) == 0
    repo = _open_repo(settings)
    assert len(repo.list_businesses()) == 1


def test_cli_discover_unknown_provider(settings, capsys) -> None:
    code = main(["discover", "--country", "US", "--provider", "bogus"], settings=settings)
    assert code == 1
    assert "unknown discovery provider" in capsys.readouterr().err


def test_cli_discover_unsupported_country_exits_2(settings, capsys) -> None:
    code = main(["discover", "--country", "DE", "--provider", "fixture"], settings=settings)
    assert code == 2
    assert "unsupported country" in capsys.readouterr().err


def test_cli_discover_normalizes_category_alias(settings, tmp_path, capsys) -> None:
    _write_fixture(
        tmp_path / "fixture.json",
        [{"name": "Glow", "city": "Austin", "country": "US", "category": "med spa"}],
    )
    code = main(
        ["discover", "--country", "us", "--category", "MedSpa", "--provider", "fixture"],
        settings=settings,
    )
    assert code == 0
    assert "discovered=1" in capsys.readouterr().out


def test_cli_score_and_show(settings, tmp_path, capsys) -> None:
    _write_fixture(
        tmp_path / "fixture.json",
        [{"name": "Glow Spa", "city": "Austin", "country": "US", "category": "spa"}],
    )
    args = ["discover", "--country", "US", "--category", "spa", "--provider", "fixture"]
    assert main(args, settings=settings) == 0
    repo = _open_repo(settings)
    business = repo.list_businesses()[0]

    assert main(["score", "--business-id", str(business.id)], settings=settings) == 0
    out = capsys.readouterr().out
    assert "total=" in out
    assert "classification=" in out

    assert main(["show", "--business-id", str(business.id)], settings=settings) == 0
    out = capsys.readouterr().out
    assert "Glow Spa" in out
    assert "score" in out.lower()


def test_cli_show_unknown_business(settings, capsys) -> None:
    code = main(["show", "--business-id", "999"], settings=settings)
    assert code == 1
    assert "not found" in capsys.readouterr().err


def test_cli_research_skips_without_website(settings, tmp_path, capsys) -> None:
    _write_fixture(
        tmp_path / "fixture.json",
        [{"name": "NoSite", "city": "Austin", "country": "US", "category": "spa"}],
    )
    args = ["discover", "--country", "US", "--category", "spa", "--provider", "fixture"]
    assert main(args, settings=settings) == 0
    repo = _open_repo(settings)
    business = repo.list_businesses()[0]
    assert main(["research", "--business-id", str(business.id)], settings=settings) == 0
    out = capsys.readouterr().out
    assert "no website" in out


def test_cli_research_unknown_business(settings, capsys) -> None:
    code = main(["research", "--business-id", "12345"], settings=settings)
    assert code == 1
    assert "not found" in capsys.readouterr().err


def test_cli_research_failure_exits_nonzero(settings, capsys, monkeypatch) -> None:
    import app.cli.main as cli_main
    from app.research.service import ResearchResult

    repo = _open_repo(settings)
    business, _ = repo.upsert_business(
        Business(
            name="Down",
            website="https://down.example/",
            city="Austin",
            country="US",
            category="spa",
        )
    )
    monkeypatch.setattr(
        cli_main,
        "research_business",
        lambda _repo, business_id, _settings: ResearchResult(
            business_id=business_id,
            pages_fetched=0,
            signals_added=0,
            fetch_failures=2,
        ),
    )
    code = main(["research", "--business-id", str(business.id)], settings=settings)
    captured = capsys.readouterr()
    assert code == 1
    assert "research_failed" in captured.err
    assert "fetch_failures=2" in captured.err


def test_cli_research_no_extractable_text_exits_nonzero(
    settings, capsys, monkeypatch
) -> None:
    import app.cli.main as cli_main
    from app.research.service import ResearchResult

    repo = _open_repo(settings)
    business, _ = repo.upsert_business(
        Business(
            name="JsOnly",
            website="https://js-only.example/",
            city="Austin",
            country="US",
            category="spa",
        )
    )
    monkeypatch.setattr(
        cli_main,
        "research_business",
        lambda _repo, business_id, _settings: ResearchResult(
            business_id=business_id,
            pages_fetched=1,
            signals_added=0,
            outcome="no_extractable_text",
            reason="fetched 1 page(s) with no extractable text",
        ),
    )
    code = main(["research", "--business-id", str(business.id)], settings=settings)
    captured = capsys.readouterr()
    assert code == 1
    assert "no_extractable_text" in captured.err


def test_cli_research_continues_after_record_error(settings, capsys, monkeypatch) -> None:
    import app.cli.main as cli_main
    from app.research.service import ResearchResult

    repo = _open_repo(settings)
    broken, _ = repo.upsert_business(
        Business(
            name="Broken",
            website="https://broken.example/",
            city="A",
            country="US",
            category="spa",
        )
    )
    healthy, _ = repo.upsert_business(
        Business(
            name="Healthy",
            website="https://healthy.example/",
            city="B",
            country="US",
            category="spa",
        )
    )

    def fake_research(_repo, business_id, _settings):
        if business_id == broken.id:
            raise RuntimeError("unexpected research crash")
        return ResearchResult(business_id=business_id, pages_fetched=1, signals_added=0)

    monkeypatch.setattr(cli_main, "research_business", fake_research)
    code = main(["research", "--all"], settings=settings)
    captured = capsys.readouterr()
    assert code == 1
    assert f"business_id={broken.id} research_failed" in captured.err
    assert f"business_id={healthy.id} pages=1" in captured.out


def test_cli_export_writes_files(settings, tmp_path, capsys) -> None:
    repo = _open_repo(settings)
    business, _ = repo.upsert_business(
        Business(name="Glow", city="Austin", country="US", category="med spa")
    )
    repo.add_signal(
        Signal(
            business_id=business.id,
            category=SignalCategory.OPERATIONAL,
            key="call_to_book",
            value="call",
            evidence="call us to book",
            confidence=Confidence.VERIFIED,
            source_url="https://glow.example/",
        )
    )
    assert main(["score", "--business-id", str(business.id)], settings=settings) == 0
    capsys.readouterr()

    assert main(["export", "--format", "both"], settings=settings) == 0
    out = capsys.readouterr().out
    assert ".csv" in out
    assert ".json" in out
    export_dir = tmp_path / "exports"
    files = list(export_dir.iterdir())
    assert any(f.suffix == ".csv" for f in files)
    assert any(f.suffix == ".json" for f in files)

    csv_file = next(f for f in files if f.suffix == ".csv")
    content = csv_file.read_text(encoding="utf-8")
    assert "Glow" in content


def test_cli_export_no_leads(settings, capsys) -> None:
    code = main(["export", "--format", "csv"], settings=settings)
    assert code == 0
    out = capsys.readouterr().out
    assert "0" in out


def test_cli_packages(settings, capsys) -> None:
    assert main(["packages"], settings=settings) == 0
    out = capsys.readouterr().out
    assert "Basic Business Automation" in out
    assert "500" in out
    assert "Enterprise Automation" in out
    assert "1200" in out


def test_cli_requires_action(settings, capsys) -> None:
    code = main([], settings=settings)
    assert code == 2


def _rule_opportunity(business_id: int):
    return Opportunity(
        business_id=business_id,
        analysis_type=AnalysisType.RULE,
        recommended_package="Basic Business Automation",
        package_price_usd=500,
        confidence=Confidence.INFERRED,
    )


def test_cli_analyze_continues_on_ai_failure(settings, capsys, monkeypatch) -> None:
    import app.cli.main as cli_main

    repo = _open_repo(settings)
    failing, _ = repo.upsert_business(Business(name="Failing", city="A", country="US"))
    healthy, _ = repo.upsert_business(Business(name="Healthy", city="B", country="US"))

    def fake_analyze(repository, business_id, _settings, *, use_ai=False, budget=None):
        if business_id == failing.id:
            raise ValueError("AI call budget exhausted")
        return _rule_opportunity(business_id)

    monkeypatch.setattr(cli_main, "analyze_business", fake_analyze)
    code = main(["analyze", "--all", "--ai"], settings=settings)
    captured = capsys.readouterr()
    assert code == 1
    assert "analyze_failed" in captured.err
    assert f"business_id={healthy.id} type=" in captured.out
    assert f"business_id={failing.id} " not in captured.out


def test_cli_analyze_records_ai_failure_and_continues(
    settings, capsys, monkeypatch
) -> None:
    import app.cli.main as cli_main

    repo = _open_repo(settings)
    failing, _ = repo.upsert_business(Business(name="Broken AI", city="A", country="US"))
    healthy, _ = repo.upsert_business(Business(name="Healthy", city="B", country="US"))
    ai_error = (
        "AI analysis failed after 2 attempt(s): "
        "empty content (HTTP 200 but no usable output)"
    )

    def fake_analyze(repository, business_id, _settings, *, use_ai=False, budget=None):
        if business_id == failing.id:
            raise ValueError(ai_error)
        return _rule_opportunity(business_id)

    monkeypatch.setattr(cli_main, "analyze_business", fake_analyze)
    code = main(["analyze", "--all", "--ai"], settings=settings)
    captured = capsys.readouterr()
    assert code == 1
    assert f"business_id={failing.id} analyze_failed error={ai_error}" in captured.err
    assert f"business_id={healthy.id} type=" in captured.out


def test_cmd_analyze_shares_budget_across_businesses(settings, capsys, monkeypatch) -> None:
    import app.cli.main as cli_main

    repo = _open_repo(settings)
    repo.upsert_business(Business(name="One", city="A", country="US"))
    repo.upsert_business(Business(name="Two", city="B", country="US"))

    seen: list = []

    def fake_analyze(repository, business_id, _settings, *, use_ai=False, budget=None):
        seen.append(budget)
        return _rule_opportunity(business_id)

    monkeypatch.setattr(cli_main, "analyze_business", fake_analyze)
    assert main(["analyze", "--all", "--ai"], settings=settings) == 0
    assert len(seen) == 2
    assert seen[0] is not None
    assert seen[0] is seen[1]
    assert seen[0].limit == settings.ai_max_calls


def test_cmd_analyze_small_flag_uses_small_model(settings, capsys, monkeypatch) -> None:
    from dataclasses import replace

    import app.cli.main as cli_main

    settings = replace(
        settings, ai_enabled=True, ai_model="ibm/granite4.2:8b", ai_small_model="llama3.2:3b"
    )
    repo = _open_repo(settings)
    repo.upsert_business(Business(name="One", city="A", country="US"))
    seen: list = []

    def fake_analyze(repository, business_id, _settings, *, use_ai=False, budget=None):
        seen.append(_settings.ai_model)
        return _rule_opportunity(business_id)

    monkeypatch.setattr(cli_main, "analyze_business", fake_analyze)
    assert main(["analyze", "--all", "--ai", "--small"], settings=settings) == 0
    assert seen == ["llama3.2:3b"]
