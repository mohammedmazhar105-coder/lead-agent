from __future__ import annotations

from app.config.defaults import load_signal_rules
from app.database.repository import Repository
from app.extraction.extractor import extract_signals, metadata_signals
from app.models import Business, Confidence, Location, SignalCategory


def test_extract_signals_finds_online_booking() -> None:
    rules = load_signal_rules()
    signals = extract_signals(
        rules,
        "Welcome to Glow. Book online using our scheduling system any time.",
        source_url="https://glow.example/",
    )
    keys = {s.key for s in signals}
    assert "online_booking" in keys
    booking = next(s for s in signals if s.key == "online_booking")
    assert booking.confidence == Confidence.VERIFIED
    assert booking.source_url == "https://glow.example/"
    assert "book online" in booking.evidence.lower()


def test_extract_signals_no_match_returns_empty() -> None:
    rules = load_signal_rules()
    signals = extract_signals(rules, "Plain text with nothing relevant.", source_url="u")
    assert signals == []


def test_extract_signals_custom_rule() -> None:
    rules = [
        {
            "key": "custom_signal",
            "category": "buying",
            "confidence": "INFERRED",
            "pattern": r"special phrase",
        }
    ]
    signals = extract_signals(rules, "this has SPECIAL PHRASE here", source_url="u")
    assert len(signals) == 1
    assert signals[0].key == "custom_signal"
    assert signals[0].confidence == Confidence.INFERRED
    assert signals[0].category == SignalCategory.BUYING
    assert "special phrase" in signals[0].evidence.lower()


def test_extract_signals_evidence_includes_context() -> None:
    rules = load_signal_rules()
    text = "x " * 100 + "now hiring stylists " + "y " * 100
    signals = extract_signals(rules, text, source_url="u")
    hiring = next(s for s in signals if s.key == "hiring")
    assert "hiring" in hiring.evidence.lower()
    assert len(hiring.evidence) < len(text)


def test_metadata_signals_multi_location(db) -> None:
    repo = Repository(db)
    business, _ = repo.upsert_business(
        Business(name="Chain Spa", city="Dallas", country="US", category="spa")
    )
    repo.add_locations(
        business.id,
        [
            Location(name="A", city="Dallas", country="US"),
            Location(name="B", city="Austin", country="US"),
        ],
    )
    signals = metadata_signals(business, repo.locations_for(business.id))
    keys = {s.key for s in signals}
    assert keys == {"multiple_locations"}
    multi = next(s for s in signals if s.key == "multiple_locations")
    assert multi.confidence == Confidence.VERIFIED
    assert "2" in multi.evidence


def test_metadata_signals_single_location(db) -> None:
    repo = Repository(db)
    business, _ = repo.upsert_business(
        Business(name="Solo Salon", city="Leeds", country="UK", category="beauty salon")
    )
    repo.add_locations(business.id, [Location(name="Solo", city="Leeds", country="UK")])
    signals = metadata_signals(business, repo.locations_for(business.id))
    assert signals == []


def test_research_service_extracts_and_persists(db, tmp_path) -> None:
    from app.config.settings import Settings
    from app.research.service import research_business

    repo = Repository(db)
    business, _ = repo.upsert_business(
        Business(
            name="Glow Med Spa",
            website="https://glow.example/",
            city="Austin",
            country="US",
            category="med spa",
        )
    )

    class StubFetcher:
        def fetch_site(self, url: str) -> list:
            from app.research.fetcher import FetchedPage

            return [
                FetchedPage(
                    url=url,
                    status=200,
                    text="Book online with our booking system. Now hiring aestheticians.",
                    html="<html></html>",
                    fetched_at="2026-10-07T00:00:00+00:00",
                )
            ]

    settings = Settings(cache_dir=str(tmp_path / "cache"))
    result = research_business(
        repo, business.id, settings, fetcher=StubFetcher()  # type: ignore[arg-type]
    )
    assert result.pages_fetched == 1
    assert result.signals_added >= 2
    stored = repo.signals_for(business.id)
    keys = {s.key for s in stored}
    assert "online_booking" in keys
    assert "hiring" in keys

    again = research_business(
        repo, business.id, settings, fetcher=StubFetcher()  # type: ignore[arg-type]
    )
    assert again.signals_added == 0
    assert len(repo.signals_for(business.id)) == len(stored)


def test_failed_research_retains_discovery_metadata_signals(db, tmp_path) -> None:
    from app.config.settings import Settings
    from app.discovery.base import DiscoveredBusiness, ingest_discovered
    from app.research.fetcher import FetchOutcome
    from app.research.service import research_business

    repo = Repository(db)
    business, _ = ingest_discovered(
        repo,
        [
            DiscoveredBusiness(
                name="Chain Spa",
                website="https://chain.example/",
                city="Austin",
                country="US",
                category="spa",
                source="fixture",
                source_url="https://data.example/chain",
                locations=(
                    Location(name="Chain A", city="Austin", country="US"),
                    Location(name="Chain B", city="Dallas", country="US"),
                ),
            )
        ],
    )[0]
    assert any(s.key == "multiple_locations" for s in repo.signals_for(business.id))

    class FailingFetcher:
        def fetch_site_outcome(self, url: str) -> FetchOutcome:
            return FetchOutcome(pages=[], failures=[(url, "HTTP 503")])

    research_business(
        repo,
        business.id,
        Settings(cache_dir=str(tmp_path / "c")),
        fetcher=FailingFetcher(),  # type: ignore[arg-type]
    )
    multi = [s for s in repo.signals_for(business.id) if s.key == "multiple_locations"]
    assert len(multi) == 1


def test_successful_research_does_not_duplicate_metadata_signals(db, tmp_path) -> None:
    from app.config.settings import Settings
    from app.discovery.base import DiscoveredBusiness, ingest_discovered
    from app.research.fetcher import FetchedPage
    from app.research.service import research_business

    repo = Repository(db)
    business, _ = ingest_discovered(
        repo,
        [
            DiscoveredBusiness(
                name="Chain Spa",
                website="https://chain.example/",
                city="Austin",
                country="US",
                category="spa",
                source="fixture",
                source_url="https://data.example/chain",
                locations=(
                    Location(name="Chain A", city="Austin", country="US"),
                    Location(name="Chain B", city="Dallas", country="US"),
                ),
            )
        ],
    )[0]

    class StubFetcher:
        def fetch_site(self, url: str) -> list:
            return [
                FetchedPage(
                    url=url,
                    status=200,
                    text="Book online with our scheduling system.",
                    html="<html></html>",
                    fetched_at="2026-10-07T00:00:00+00:00",
                )
            ]

    result = research_business(
        repo,
        business.id,
        Settings(cache_dir=str(tmp_path / "c")),
        fetcher=StubFetcher(),  # type: ignore[arg-type]
    )
    assert result.signals_added >= 1
    multi = [s for s in repo.signals_for(business.id) if s.key == "multiple_locations"]
    assert len(multi) == 1


def test_reingest_after_source_url_change_does_not_duplicate_metadata_signal(
    db,
) -> None:
    from dataclasses import replace

    from app.discovery.base import DiscoveredBusiness, ingest_discovered

    repo = Repository(db)
    item = DiscoveredBusiness(
        name="Chain Spa",
        city="Austin",
        country="US",
        category="spa",
        source="fixture",
        source_url="",
        locations=(
            Location(name="Chain A", city="Austin", country="US"),
            Location(name="Chain B", city="Dallas", country="US"),
        ),
    )
    business, _ = ingest_discovered(repo, [item])[0]
    repo.update_business(replace(business, source_url="https://new.example/url"))

    results = ingest_discovered(repo, [item])
    multi = [s for s in repo.signals_for(business.id) if s.key == "multiple_locations"]
    assert results[0][1] is False
    assert len(multi) == 1
    assert multi[0].source_url == ""
    assert "2 locations" in multi[0].evidence


def test_research_after_source_url_change_does_not_duplicate_metadata_signal(
    db, tmp_path
) -> None:
    from dataclasses import replace

    from app.config.settings import Settings
    from app.discovery.base import DiscoveredBusiness, ingest_discovered
    from app.research.fetcher import FetchOutcome
    from app.research.service import research_business

    repo = Repository(db)
    item = DiscoveredBusiness(
        name="Chain Spa",
        website="https://chain.example/",
        city="Austin",
        country="US",
        category="spa",
        source="fixture",
        source_url="",
        locations=(
            Location(name="Chain A", city="Austin", country="US"),
            Location(name="Chain B", city="Dallas", country="US"),
        ),
    )
    business, _ = ingest_discovered(repo, [item])[0]

    class FailingFetcher:
        def fetch_site_outcome(self, url: str) -> FetchOutcome:
            return FetchOutcome(pages=[], failures=[(url, "HTTP 503")])

    repo.update_business(replace(business, source_url="https://research.example/url"))

    research_business(
        repo,
        business.id,
        Settings(cache_dir=str(tmp_path / "c")),
        fetcher=FailingFetcher(),  # type: ignore[arg-type]
    )

    multi = [s for s in repo.signals_for(business.id) if s.key == "multiple_locations"]
    assert len(multi) == 1
    assert multi[0].source_url == ""
    assert "2 locations" in multi[0].evidence


def test_research_service_skips_business_without_website(db, tmp_path) -> None:
    from app.config.settings import Settings
    from app.research.service import research_business

    repo = Repository(db)
    business, _ = repo.upsert_business(Business(name="No Site", city="Austin", country="US"))
    result = research_business(
        repo, business.id, Settings(cache_dir=str(tmp_path / "c"))
    )
    assert result.pages_fetched == 0
    assert result.signals_added == 0
    assert result.skipped_reason == "no website"


def test_research_service_unknown_business(db, tmp_path) -> None:
    import pytest

    from app.config.settings import Settings
    from app.research.service import research_business

    repo = Repository(db)
    with pytest.raises(LookupError):
        research_business(repo, 4242, Settings(cache_dir=str(tmp_path / "c")))


def test_research_service_reports_fetch_failures(db, tmp_path) -> None:
    from app.config.settings import Settings
    from app.research.fetcher import FetchOutcome
    from app.research.service import research_business

    repo = Repository(db)
    business, _ = repo.upsert_business(
        Business(
            name="Down Site",
            website="https://down.example/",
            city="Austin",
            country="US",
            category="spa",
        )
    )

    class FailingFetcher:
        def fetch_site_outcome(self, url: str) -> FetchOutcome:
            return FetchOutcome(pages=[], failures=[(url, "HTTP 503")])

    result = research_business(
        repo,
        business.id,
        Settings(cache_dir=str(tmp_path / "c")),
        fetcher=FailingFetcher(),  # type: ignore[arg-type]
    )
    assert result.pages_fetched == 0
    assert result.fetch_failures == 1


def test_research_service_records_success_outcome(db, tmp_path) -> None:
    from app.config.settings import Settings
    from app.research.fetcher import FetchedPage
    from app.research.service import research_business

    repo = Repository(db)
    business, _ = repo.upsert_business(
        Business(
            name="Glow",
            website="https://glow.example/",
            city="Austin",
            country="US",
            category="med spa",
        )
    )

    class StubFetcher:
        def fetch_site_outcome(self, url: str):
            from app.research.fetcher import FetchOutcome

            return FetchOutcome(
                pages=[
                    FetchedPage(
                        url=url,
                        status=200,
                        text="Book online with our booking system.",
                        html="<html></html>",
                        fetched_at="2026-10-07T00:00:00+00:00",
                    )
                ],
                failures=[],
            )

    result = research_business(
        repo,
        business.id,
        Settings(cache_dir=str(tmp_path / "c")),
        fetcher=StubFetcher(),  # type: ignore[arg-type]
    )
    assert result.outcome == "success"
    assert result.reason == ""
    outcomes = repo.research_outcomes_for(business.id)
    assert len(outcomes) == 1
    assert outcomes[0].outcome == "success"
    assert outcomes[0].pages_fetched == 1
    assert outcomes[0].source_url == "https://glow.example/"


def test_research_service_records_failure_outcome(db, tmp_path) -> None:
    from app.config.settings import Settings
    from app.research.fetcher import FetchOutcome
    from app.research.service import research_business

    repo = Repository(db)
    business, _ = repo.upsert_business(
        Business(
            name="Down Site",
            website="https://down.example/",
            city="Austin",
            country="US",
            category="spa",
        )
    )

    class FailingFetcher:
        def fetch_site_outcome(self, url: str) -> FetchOutcome:
            return FetchOutcome(pages=[], failures=[(url, "HTTP 503")])

    result = research_business(
        repo,
        business.id,
        Settings(cache_dir=str(tmp_path / "c")),
        fetcher=FailingFetcher(),  # type: ignore[arg-type]
    )
    assert result.outcome == "failure"
    outcomes = repo.research_outcomes_for(business.id)
    assert len(outcomes) == 1
    assert outcomes[0].outcome == "failure"
    assert "HTTP 503" in outcomes[0].reason
    assert outcomes[0].pages_fetched == 0


def test_research_service_records_skipped_outcome(db, tmp_path) -> None:
    from app.config.settings import Settings
    from app.research.service import research_business

    repo = Repository(db)
    business, _ = repo.upsert_business(Business(name="NoSite", city="Austin", country="US"))
    research_business(repo, business.id, Settings(cache_dir=str(tmp_path / "c")))
    outcomes = repo.research_outcomes_for(business.id)
    assert [o.outcome for o in outcomes] == ["skipped_no_website"]
    assert outcomes[0].reason == "no website"


def test_research_service_records_no_extractable_text_outcome(db, tmp_path) -> None:
    from app.config.settings import Settings
    from app.research.fetcher import FetchedPage
    from app.research.service import research_business

    repo = Repository(db)
    business, _ = repo.upsert_business(
        Business(
            name="Spa SPA",
            website="https://js-only.example/",
            city="Austin",
            country="US",
            category="med spa",
        )
    )

    class EmptyTextFetcher:
        def fetch_site_outcome(self, url: str):
            from app.research.fetcher import FetchOutcome

            return FetchOutcome(
                pages=[
                    FetchedPage(
                        url=url,
                        status=200,
                        text="   \n  ",
                        html="<html><body></body></html>",
                        fetched_at="2026-10-07T00:00:00+00:00",
                    )
                ],
                failures=[],
            )

    result = research_business(
        repo,
        business.id,
        Settings(cache_dir=str(tmp_path / "c")),
        fetcher=EmptyTextFetcher(),  # type: ignore[arg-type]
    )
    # An HTTP success with no readable text is not a full research success.
    assert result.outcome == "no_extractable_text"
    assert result.pages_fetched == 1
    assert "no extractable text" in result.reason
    outcomes = repo.research_outcomes_for(business.id)
    assert outcomes[0].outcome == "no_extractable_text"
    website_sources = [
        s for s in repo.sources_for(business.id) if s.source_type == "website"
    ]
    assert any("no extractable text" in s.summary for s in website_sources)


def test_research_service_records_failure_on_unexpected_error(db, tmp_path) -> None:
    from app.config.settings import Settings
    from app.research.service import research_business

    repo = Repository(db)
    business, _ = repo.upsert_business(
        Business(
            name="Boom",
            website="https://boom.example/",
            city="Austin",
            country="US",
            category="spa",
        )
    )

    class ExplodingFetcher:
        def fetch_site_outcome(self, url: str):
            raise RuntimeError("unexpected boom")

    result = research_business(
        repo,
        business.id,
        Settings(cache_dir=str(tmp_path / "c")),
        fetcher=ExplodingFetcher(),  # type: ignore[arg-type]
    )
    # An unexpected error must never abort the batch or vanish: it is recorded
    # as a failure outcome and reported in the result.
    assert result.outcome == "failure"
    assert "boom" in result.reason
    outcomes = repo.research_outcomes_for(business.id)
    assert len(outcomes) == 1
    assert outcomes[0].outcome == "failure"
    assert "boom" in outcomes[0].reason


def test_research_service_strips_credentials_from_stored_url(db, tmp_path) -> None:
    from app.config.settings import Settings
    from app.research.fetcher import FetchedPage
    from app.research.service import research_business

    repo = Repository(db)
    business, _ = repo.upsert_business(
        Business(
            name="Glow",
            website="https://user:secret@glow.example/",
            city="Austin",
            country="US",
            category="med spa",
        )
    )

    class StubFetcher:
        def fetch_site_outcome(self, url: str):
            from app.research.fetcher import FetchOutcome

            return FetchOutcome(
                pages=[
                    FetchedPage(
                        url="https://glow.example/",
                        status=200,
                        text="Book online with our booking system.",
                        html="<html></html>",
                        fetched_at="2026-10-07T00:00:00+00:00",
                    )
                ],
                failures=[],
            )

    result = research_business(
        repo,
        business.id,
        Settings(cache_dir=str(tmp_path / "c")),
        fetcher=StubFetcher(),  # type: ignore[arg-type]
    )
    assert result.outcome == "success"
    outcomes = repo.research_outcomes_for(business.id)
    assert outcomes[0].source_url == "https://glow.example/"
    sources = [s for s in repo.sources_for(business.id) if s.source_type == "website"]
    assert sources
    assert all("secret" not in s.source_url for s in sources)
    assert all(s.source_url == "https://glow.example/" for s in sources)


def test_weak_boilerplate_rules_are_inferred() -> None:
    rules = {str(r["key"]): r for r in load_signal_rules()}
    for key in ("contact_form", "lead_capture", "faq_burden", "hours_detail"):
        assert rules[key]["confidence"] == "INFERRED", key
    assert rules["online_booking"]["confidence"] == "VERIFIED"
    assert rules["hiring"]["confidence"] == "VERIFIED"


def test_rules_reject_bare_boilerplate_phrases() -> None:
    rules = load_signal_rules()

    keys = {s.key for s in extract_signals(rules, "Sign up today for updates.", source_url="u")}
    assert "lead_capture" not in keys

    keys = {s.key for s in extract_signals(rules, "We open on Monday.", source_url="u")}
    assert "hours_detail" not in keys

    keys = {
        s.key for s in extract_signals(rules, "Find us at 123 Main Street.", source_url="u")
    }
    assert "multiple_locations" not in keys


def test_rules_match_contextual_phrases() -> None:
    rules = load_signal_rules()

    keys = {
        s.key
        for s in extract_signals(
            rules, "Sign up for our newsletter to hear offers.", source_url="u"
        )
    }
    assert "lead_capture" in keys

    keys = {s.key for s in extract_signals(rules, "See our opening hours below.", source_url="u")}
    assert "hours_detail" in keys

    keys = {
        s.key
        for s in extract_signals(rules, "Our locations page lists every studio.", source_url="u")
    }
    assert "multiple_locations" in keys


def test_negation_guard_skips_negated_match() -> None:
    rules = load_signal_rules()
    keys = {
        s.key
        for s in extract_signals(rules, "We do not offer online booking here.", source_url="u")
    }
    assert "online_booking" not in keys


def test_negation_guard_uses_later_positive_match() -> None:
    rules = load_signal_rules()
    signals = extract_signals(
        rules, "No online booking is offered. Book online today.", source_url="u"
    )
    online = [s for s in signals if s.key == "online_booking"]
    assert len(online) == 1
    assert online[0].value == "Book online"


def test_negation_guard_ignores_negation_outside_window() -> None:
    rules = load_signal_rules()
    text = "We never did. " + "z " * 40 + "Book online with our system."
    keys = {s.key for s in extract_signals(rules, text, source_url="u")}
    assert "online_booking" in keys


# --- P3 broadened coverage: positive wording ------------------------------


def _keys(text: str) -> set[str]:
    return {s.key for s in extract_signals(load_signal_rules(), text, source_url="u")}


def test_broader_online_booking_phrases() -> None:
    assert "online_booking" in _keys("Request an appointment online at any time.")
    assert "online_booking" in _keys("Book now to reserve your slot.")
    assert "online_booking" in _keys("Book your visit in a few taps.")


def test_broader_appointment_based_phrases() -> None:
    assert "appointment_based" in _keys("Schedule an appointment with our team.")
    assert "appointment_based" in _keys("Book a consultation today.")
    assert "appointment_based" in _keys("Appointments available this week.")


def test_broader_hiring_phrases() -> None:
    assert "hiring" in _keys("Apply now - positions available.")
    assert "hiring" in _keys("We have two vacancies at reception.")
    assert "hiring" in _keys("Join the team as a stylist.")


def test_broader_multiple_locations_phrases() -> None:
    assert "multiple_locations" in _keys("Find a location near you.")
    assert "multiple_locations" in _keys("Visit our clinics across the city.")


def test_broader_new_location_phrases() -> None:
    assert "new_location" in _keys("Grand opening this weekend.")
    assert "new_location" in _keys("We are now expanding to Leeds.")


def test_broader_new_services_phrases() -> None:
    assert "new_services" in _keys("We now offer gift cards.")
    assert "new_services" in _keys("Newly added LED therapy treatments.")


def test_broader_services_rich_phrases() -> None:
    assert "services_rich" in _keys("See our services and view our treatments.")
    assert "services_rich" in _keys("Our packages start at $99.")


def test_broader_call_to_book_phrases() -> None:
    assert "call_to_book" in _keys("Please call us to book your visit.")
    assert "call_to_book" in _keys("Bookings by phone only.")


def test_broader_contact_form_phrases() -> None:
    assert "contact_form" in _keys("Complete the form and we will reply.")
    assert "contact_form" in _keys("Drop us a message for enquiries.")


# --- P3 broadened coverage: negative / retail guards ----------------------


def test_shopping_boilerplate_not_misread_as_signals() -> None:
    text = (
        "Shop our new arrivals. Add to cart. Free shipping on orders over $50. "
        "Find us on the high street."
    )
    keys = _keys(text)
    assert "online_booking" not in keys
    assert "appointment_based" not in keys
    assert "hiring" not in keys
    assert "new_location" not in keys
    assert "services_rich" not in keys


def test_generic_coming_soon_is_not_a_location_signal() -> None:
    assert "new_location" not in _keys("Coming soon to a store near you.")


def test_hours_do_not_match_bare_day_names() -> None:
    assert "hours_detail" not in _keys("We open on Monday and Friday.")


def test_find_us_phrase_is_not_multiple_locations() -> None:
    assert "multiple_locations" not in _keys("Find us at 123 Main Street.")
