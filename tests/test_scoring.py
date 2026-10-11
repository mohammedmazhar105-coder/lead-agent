from __future__ import annotations

from app.config.defaults import load_scoring
from app.database.repository import Repository
from app.models import (
    Business,
    Classification,
    Confidence,
    LeadScore,
    Location,
    Signal,
    SignalCategory,
)
from app.scoring.engine import Fact, build_facts, classify, compute_score, score_business


def _categories() -> dict:
    from app.config.defaults import load_categories

    return load_categories()


def test_classify_band_boundaries() -> None:
    config = load_scoring()
    assert classify(79, config) == Classification.WARM
    assert classify(80, config) == Classification.HOT
    assert classify(64, config) == Classification.POSSIBLE
    assert classify(65, config) == Classification.WARM
    assert classify(49, config) == Classification.LOW_PRIORITY
    assert classify(100, config) == Classification.HOT
    assert classify(0, config) == Classification.LOW_PRIORITY


def test_classify_clamps_out_of_range_totals() -> None:
    config = load_scoring()
    assert classify(140, config) == Classification.HOT
    assert classify(-5, config) == Classification.LOW_PRIORITY


def test_build_facts_target_category_exact() -> None:
    business = Business(name="Glow", category="med spa", country="US")
    facts = build_facts(business, [], [], categories_config=_categories())
    fact = facts["target_category_exact"]
    assert fact.value
    assert fact.confidence == Confidence.VERIFIED
    assert "med spa" in fact.evidence
    assert "target_category_related" not in facts


def test_build_facts_related_category() -> None:
    business = Business(name="Fit Gym", category="gym", country="US")
    facts = build_facts(business, [], [], categories_config=_categories())
    assert facts["target_category_related"].value
    assert "target_category_exact" not in facts


def test_build_facts_normalizes_category_alias() -> None:
    business = Business(name="Glow", category="MedSpa", country="US")
    facts = build_facts(business, [], [], categories_config=_categories())
    assert facts["target_category_exact"].value
    assert facts["target_category_exact"].confidence == Confidence.VERIFIED
    assert "target_category_related" not in facts


def test_build_facts_unsupported_country_and_unknown_category() -> None:
    business = Business(name="Kaffee", category="coffee shop", country="DE")
    facts = build_facts(business, [], [], categories_config=_categories())
    assert "target_category_exact" not in facts
    assert "target_category_related" not in facts
    assert "country_supported" not in facts


def test_build_facts_contact_and_website() -> None:
    with_site = Business(name="A", website="https://a.example", phone="+15125550100")
    facts = build_facts(with_site, [], [], categories_config=_categories())
    assert facts["has_website"].value
    assert facts["has_contact"].value

    without = Business(name="B")
    facts = build_facts(without, [], [], categories_config=_categories())
    assert "has_website" not in facts
    assert "has_contact" not in facts


def test_build_facts_from_signals() -> None:
    business = Business(name="A")
    signals = [
        Signal(
            business_id=1,
            category=SignalCategory.OPERATIONAL,
            key="call_to_book",
            value="call to book",
            evidence="please call us to book",
            confidence=Confidence.VERIFIED,
            source_url="https://a.example/",
        ),
        Signal(
            business_id=1,
            category=SignalCategory.SCALE,
            key="online_booking",
            value="book online",
            evidence="book online",
            confidence=Confidence.INFERRED,
            source_url="https://a.example/",
        ),
    ]
    facts = build_facts(business, [], signals, categories_config=_categories())
    assert facts["booking_friction"].confidence == Confidence.VERIFIED
    assert "call us to book" in facts["booking_friction"].evidence
    assert facts["online_booking"].confidence == Confidence.INFERRED


def test_build_facts_appointment_based_from_signal() -> None:
    business = Business(name="A")
    signals = [
        Signal(
            business_id=1,
            category=SignalCategory.SCALE,
            key="appointment_based",
            value="appointment_based",
            evidence="Book Appointment",
            confidence=Confidence.VERIFIED,
            source_url="https://a.example/",
        )
    ]
    facts = build_facts(business, [], signals, categories_config=_categories())
    assert facts["appointment_based"].value
    assert facts["appointment_based"].confidence == Confidence.VERIFIED


def test_appointment_based_signal_contributes_to_score() -> None:
    config = load_scoring()
    facts = {"appointment_based": Fact(True, Confidence.VERIFIED, "Book Appointment")}
    score = compute_score(facts, config, business_id=1)
    contribution = next(c for c in score.contributions if c.key == "appointment_based")
    assert contribution.points == 4.0
    assert score.complexity == 4


def test_build_facts_multiple_locations_from_locations() -> None:
    business = Business(name="Chain")
    locations = [
        Location(name="A", city="Dallas", country="US"),
        Location(name="B", city="Austin", country="US"),
    ]
    facts = build_facts(business, locations, [], categories_config=_categories())
    assert facts["multiple_locations"].value
    assert facts["multiple_locations"].confidence == Confidence.VERIFIED


def test_build_facts_multiple_locations_from_signal() -> None:
    business = Business(name="Chain")
    signals = [
        Signal(
            business_id=1,
            category=SignalCategory.SCALE,
            key="multiple_locations",
            value="2",
            evidence="our locations",
            confidence=Confidence.INFERRED,
            source_url="https://a.example/",
        )
    ]
    facts = build_facts(business, [], signals, categories_config=_categories())
    assert facts["multiple_locations"].confidence == Confidence.INFERRED


def test_fit_component_sums_and_caps() -> None:
    config = load_scoring()
    facts = {
        key: Fact(value=True, confidence=Confidence.VERIFIED, evidence="e")
        for key in (
            "target_category_exact",
            "target_category_related",
            "country_supported",
            "has_website",
            "has_contact",
        )
    }
    score = compute_score(facts, config, business_id=1)
    assert score.fit == 25
    assert score.total == 25
    assert score.classification == Classification.LOW_PRIORITY


def test_component_capped_at_max() -> None:
    config = load_scoring()
    facts = {
        key: Fact(value=True, confidence=Confidence.VERIFIED, evidence="e")
        for key in (
            "target_category_exact",
            "target_category_related",
            "country_supported",
            "has_website",
            "has_contact",
            "multiple_locations",
            "staff_visible",
            "online_booking",
        )
    }
    score = compute_score(facts, config, business_id=1)
    assert score.fit <= 25
    assert score.complexity <= 25
    assert score.total == score.fit + score.complexity + score.automation + score.buying


def test_inferred_confidence_halves_points() -> None:
    config = load_scoring()
    facts = {"booking_friction": Fact(True, Confidence.INFERRED, "call to book")}
    score = compute_score(facts, config, business_id=1)
    assert score.automation == 3
    contribution = next(c for c in score.contributions if c.key == "booking_friction")
    assert contribution.confidence == Confidence.INFERRED
    assert contribution.points == 3.0


def test_unknown_confidence_scores_zero() -> None:
    config = load_scoring()
    facts = {"booking_friction": Fact(True, Confidence.UNKNOWN, "?")}
    score = compute_score(facts, config, business_id=1)
    assert score.automation == 0
    contribution = next(c for c in score.contributions if c.key == "booking_friction")
    assert contribution.points == 0.0


def test_absent_fact_scores_zero() -> None:
    config = load_scoring()
    score = compute_score({}, config, business_id=1)
    assert score.total == 0
    assert score.classification == Classification.LOW_PRIORITY
    assert score.contributions == ()


def test_full_engine_fixture_scores_79_warm(db, tmp_path) -> None:
    from app.config.settings import Settings

    repo = Repository(db)
    business, _ = repo.upsert_business(
        Business(
            name="Glow Med Spa",
            website="https://glow.example",
            phone="+15125550100",
            category="med spa",
            country="US",
        )
    )
    for key, category in [
        ("has_staff_list", SignalCategory.SCALE),
        ("online_booking", SignalCategory.SCALE),
        ("hours_detail", SignalCategory.SCALE),
        ("services_rich", SignalCategory.SCALE),
        ("contact_form", SignalCategory.OPERATIONAL),
        ("lead_capture", SignalCategory.OPERATIONAL),
        ("faq_burden", SignalCategory.OPERATIONAL),
        ("manual_process", SignalCategory.OPERATIONAL),
        ("hiring", SignalCategory.BUYING),
        ("new_location", SignalCategory.BUYING),
        ("franchise_expansion", SignalCategory.BUYING),
        ("new_services", SignalCategory.BUYING),
        ("website_redesign", SignalCategory.BUYING),
        ("tech_adoption", SignalCategory.BUYING),
    ]:
        repo.add_signal(
            Signal(
                business_id=business.id,
                category=category,
                key=key,
                value=key,
                evidence=f"{key} evidence",
                confidence=Confidence.VERIFIED,
                source_url="https://glow.example/",
            )
        )

    score = score_business(
        repo, business.id, Settings(cache_dir=str(tmp_path / "cache"))
    )
    assert score.fit == 25
    assert score.complexity == 15
    assert score.automation == 14
    assert score.buying == 25
    assert score.total == 79
    assert score.classification == Classification.WARM

    stored = repo.latest_score(business.id)
    assert stored is not None
    assert stored.total == 79
    assert stored.classification == Classification.WARM
    assert stored.scored_at


def test_score_contributions_include_evidence(db, tmp_path) -> None:
    from app.config.settings import Settings

    repo = Repository(db)
    business, _ = repo.upsert_business(
        Business(name="Glow", category="med spa", country="US", city="Austin")
    )
    score = score_business(
        repo, business.id, Settings(cache_dir=str(tmp_path / "cache"))
    )
    fit = next(c for c in score.contributions if c.key == "target_category_exact")
    assert fit.confidence == Confidence.VERIFIED
    assert "med spa" in fit.evidence


def test_repeated_scoring_creates_new_version(db, tmp_path) -> None:
    from app.config.settings import Settings

    repo = Repository(db)
    business, _ = repo.upsert_business(Business(name="A", category="med spa", country="US"))
    settings = Settings(cache_dir=str(tmp_path / "cache"))
    first = score_business(repo, business.id, settings)
    second = score_business(repo, business.id, settings)
    assert first.id != second.id
    assert repo.latest_score(business.id).id == second.id  # type: ignore[union-attr]


def test_score_business_unknown_business(db, tmp_path) -> None:
    import pytest

    from app.config.settings import Settings

    repo = Repository(db)
    with pytest.raises(LookupError):
        score_business(repo, 999, Settings(cache_dir=str(tmp_path / "cache")))


def test_multi_location_business_gets_complexity_points(db, tmp_path) -> None:
    from app.config.settings import Settings

    repo = Repository(db)
    business, _ = repo.upsert_business(Business(name="Chain", category="spa", country="US"))
    repo.add_locations(
        business.id,
        [
            Location(name="A", city="Dallas", country="US"),
            Location(name="B", city="Austin", country="US"),
        ],
    )
    score = score_business(
        repo, business.id, Settings(cache_dir=str(tmp_path / "cache"))
    )
    contribution = next(c for c in score.contributions if c.key == "multiple_locations")
    assert contribution.points == 10.0
    assert score.complexity >= 10


def test_build_context_rescores_stale_scores(db, tmp_path) -> None:
    from app.config.settings import Settings
    from app.opportunities.analyze import build_context

    repo = Repository(db)
    business, _ = repo.upsert_business(
        Business(name="Glow", category="med spa", country="US", city="Austin")
    )
    repo.save_score(
        LeadScore(
            business_id=business.id,
            total=10,
            classification=Classification.LOW_PRIORITY,
            fit=3,
            complexity=2,
            automation=3,
            buying=2,
            scored_at="2000-01-01T00:00:00+00:00",
        )
    )
    repo.add_signal(
        Signal(
            business_id=business.id,
            category=SignalCategory.SCALE,
            key="online_booking",
            value="present",
            evidence="Book online via our scheduling page",
            confidence=Confidence.VERIFIED,
            source_url="https://glow.example/",
            observed_at="2000-01-02T00:00:00+00:00",
        )
    )
    assert repo.is_score_stale(business.id) is True

    settings = Settings(cache_dir=str(tmp_path / "cache"))
    context = build_context(repo, business.id, settings)
    assert context.score.scored_at > "2000-01-02T00:00:00+00:00"
    assert repo.is_score_stale(business.id) is False

    # A fresh score is reused instead of re-scored on the next call.
    first_scored_at = context.score.scored_at
    again = build_context(repo, business.id, settings)
    assert again.score.scored_at == first_scored_at
