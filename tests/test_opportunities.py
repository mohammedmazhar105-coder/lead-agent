from __future__ import annotations

import json

import pytest

from app.config.defaults import load_opportunities, load_packages, load_signal_rules
from app.config.settings import Settings
from app.database.repository import Repository
from app.models import (
    AnalysisType,
    Business,
    Classification,
    Confidence,
    LeadScore,
    Location,
    Signal,
    SignalCategory,
)
from app.opportunities.ai import AIAnalyzer
from app.opportunities.analyze import analyze_business
from app.opportunities.grounding import validate_claims
from app.opportunities.packages import select_package
from app.opportunities.rules import AnalysisContext, analyze_rules


def _score(total: int, *, complexity: int = 0) -> LeadScore:
    return LeadScore(
        business_id=1,
        total=total,
        classification=Classification.WARM if total >= 65 else Classification.POSSIBLE,
        complexity=complexity,
    )


# --- package selection ----------------------------------------------------


def test_select_package_enterprise_by_score() -> None:
    choice = select_package(_score(85, complexity=20), 1, load_packages())
    assert choice.id == "enterprise"
    assert choice.price_usd == 1200
    assert choice.monthly_value_usd == 800


def test_select_package_enterprise_by_locations() -> None:
    choice = select_package(_score(50), 6, load_packages())
    assert choice.id == "enterprise"


def test_select_package_multi_by_score() -> None:
    choice = select_package(_score(70), 1, load_packages())
    assert choice.id == "multi_location"
    assert choice.price_usd == 1000
    assert choice.monthly_value_usd == 650


def test_select_package_multi_by_locations() -> None:
    choice = select_package(_score(40), 3, load_packages())
    assert choice.id == "multi_location"


def test_select_package_boundary_64_is_basic() -> None:
    choice = select_package(_score(64), 1, load_packages())
    assert choice.id == "basic"
    assert choice.price_usd == 500
    assert choice.monthly_value_usd == 300


def test_select_package_boundary_65_is_multi() -> None:
    choice = select_package(_score(65), 1, load_packages())
    assert choice.id == "multi_location"


def test_select_package_not_enterprise_below_thresholds() -> None:
    choice = select_package(_score(79, complexity=17), 1, load_packages())
    assert choice.id == "multi_location"


def test_select_package_unknown_requirement_raises() -> None:
    config = {
        "packages": [
            {
                "id": "x",
                "name": "X",
                "price_usd": 1,
                "priority": 1,
                "requirements": {"any": [{"bogus_key": 1}]},
            }
        ]
    }
    with pytest.raises(ValueError, match="bogus_key"):
        select_package(_score(50), 1, config)


# --- grounding ------------------------------------------------------------


def _sig(key: str, evidence: str, confidence: Confidence = Confidence.VERIFIED) -> Signal:
    return Signal(
        business_id=1,
        category=SignalCategory.OPERATIONAL,
        key=key,
        value=key,
        evidence=evidence,
        confidence=confidence,
    )


def test_validate_claims_keeps_cited_claim() -> None:
    signals = [_sig("call_to_book", "Please call us to book an appointment")]
    grounded, flagged = validate_claims(
        ["Customers must phone in to book (call_to_book)"], signals=signals
    )
    assert grounded == ["Customers must phone in to book (call_to_book)"]
    assert flagged == []


def test_validate_claims_accepts_bare_key() -> None:
    signals = [_sig("call_to_book", "call us to book")]
    grounded, flagged = validate_claims(["call_to_book friction"], signals=signals)
    assert grounded == ["call_to_book friction"]
    assert flagged == []


def test_validate_claims_flags_evidence_token_without_citation() -> None:
    """A lexical match alone is no longer enough; a citation is required."""
    signals = [_sig("contact_form", "contact form receives enquiries daily")]
    grounded, flagged = validate_claims(
        ["Contact form routing is missing"], signals=signals
    )
    assert grounded == []
    assert flagged == ["Contact form routing is missing"]


def test_validate_claims_flags_contradiction() -> None:
    signals = [_sig("online_booking", "Book your appointment online")]
    claim = "The site does not offer online booking (online_booking)"
    grounded, flagged = validate_claims([claim], signals=signals)
    assert grounded == []
    assert flagged == [claim]


def test_validate_claims_flags_unsupported_claim() -> None:
    signals = [_sig("online_booking", "Book your appointment online")]
    claim = "Buy our enterprise CRM license (online_booking)"
    grounded, flagged = validate_claims([claim], signals=signals)
    assert grounded == []
    assert flagged == [claim]


def test_validate_claims_flags_ambiguous_multiple_citations() -> None:
    signals = [
        _sig("call_to_book", "call us to book"),
        _sig("online_booking", "book online"),
    ]
    claim = "Automate booking (call_to_book) and capture demand (online_booking)"
    grounded, flagged = validate_claims([claim], signals=signals)
    assert grounded == []
    assert flagged == [claim]


def test_validate_claims_flags_fabricated_signal_key() -> None:
    signals = [_sig("call_to_book", "please call us to book")]
    claim = "The business lacks a modern digital strategy (invented_key)"
    grounded, flagged = validate_claims([claim], signals=signals)
    assert grounded == []
    assert flagged == [claim]


def test_validate_claims_rejects_prefix_only_overlap() -> None:
    """Words that merely share a prefix must not establish support."""
    signals = [
        _sig("contact_form", "contact form receives enquiries daily"),
        _sig("online_booking", "Book online with our booking system"),
    ]
    contactless = "Contactless payments now supported (contact_form)"
    bookkeeping = "Bookkeeping service now available (online_booking)"
    grounded, flagged = validate_claims([contactless, bookkeeping], signals=signals)
    assert grounded == []
    assert flagged == [contactless, bookkeeping]


def test_validate_claims_accepts_inflection_variants() -> None:
    """Plurals and simple verb forms still count as demonstrable support."""
    signals = [
        _sig("online_booking", "Book online with our booking system"),
        _sig("services_rich", "our services and treatments"),
    ]
    claims = [
        "Online bookings are available (online_booking)",
        "Large service menu (services_rich)",
    ]
    grounded, flagged = validate_claims(claims, signals=signals)
    assert flagged == []
    assert grounded == claims


def test_validate_claims_accepts_book_bookings_online_variants() -> None:
    """The wording variations the extractor emits remain grounded."""
    signals = [_sig("online_booking", "Book online with our booking system")]
    claims = [
        "Online booking is available (online_booking)",
        "Customers can book online (online_booking)",
        "Online bookings available (online_booking)",
    ]
    grounded, flagged = validate_claims(claims, signals=signals)
    assert flagged == []
    assert grounded == claims


# --- rule-based analyzer --------------------------------------------------


def _ctx(
    business: Business,
    score: LeadScore,
    signals: list[Signal],
    locations: list[Location] | None = None,
) -> AnalysisContext:
    from app.config.defaults import load_categories, load_scoring

    return AnalysisContext(
        business=business,
        score=score,
        signals=tuple(signals),
        locations=tuple(locations or []),
        packages_config=load_packages(),
        scoring_config=load_scoring(),
        categories_config=load_categories(),
        label_by_key={r["key"]: r.get("label", r["key"]) for r in load_signal_rules()},
    )


def _signal(
    key: str,
    category: SignalCategory,
    confidence: Confidence,
    evidence: str = "",
    source_type: str = "website",
) -> Signal:
    return Signal(
        business_id=1,
        category=category,
        key=key,
        value=key,
        evidence=evidence or f"{key} evidence",
        confidence=confidence,
        source_url="https://example.com/",
        source_type=source_type,
    )


def test_analyze_rules_pains_only_from_operational_signals() -> None:
    business = Business(id=1, name="Glow", category="med spa", country="US")
    signals = [
        _signal("call_to_book", SignalCategory.OPERATIONAL, Confidence.VERIFIED, "call us to book"),
        _signal("hiring", SignalCategory.BUYING, Confidence.VERIFIED, "now hiring"),
    ]
    result = analyze_rules(_ctx(business, _score(60), signals))
    assert len(result.pain_points) == 1
    assert "phone" in result.pain_points[0].lower()
    assert "call us to book" in result.pain_points[0]
    assert AnalysisType.RULE == result.analysis_type


def test_analyze_rules_opportunities_from_facts() -> None:
    business = Business(id=1, name="Glow", category="med spa", country="US")
    signals = [
        _signal("call_to_book", SignalCategory.OPERATIONAL, Confidence.VERIFIED),
        _signal("contact_form", SignalCategory.OPERATIONAL, Confidence.VERIFIED),
    ]
    result = analyze_rules(_ctx(business, _score(60), signals))
    joined = " | ".join(result.opportunities)
    assert "online scheduling" in joined
    assert "Add online booking" in joined
    assert "route website enquiries" in joined
    assert result.ungrounded_claims == ()


def test_analyze_rules_absent_claim_requires_observed_evidence() -> None:
    business = Business(id=1, name="Glow", category="med spa", country="US")
    result = analyze_rules(_ctx(business, _score(20), []))
    joined = " | ".join(result.opportunities)
    assert "Add online booking" not in joined


def test_analyze_rules_absent_claim_fires_when_researched() -> None:
    business = Business(id=1, name="Glow", category="med spa", country="US")
    signals = [_signal("review_pain", SignalCategory.OPERATIONAL, Confidence.VERIFIED)]
    result = analyze_rules(_ctx(business, _score(50), signals))
    joined = " | ".join(result.opportunities)
    assert "Add online booking" in joined


def test_analyze_rules_discovery_metadata_does_not_enable_absent_claim() -> None:
    business = Business(id=1, name="Chain", category="spa", country="US")
    locations = [
        Location(name="A", city="Dallas", country="US"),
        Location(name="B", city="Austin", country="US"),
    ]
    metadata = _signal(
        "multiple_locations",
        SignalCategory.SCALE,
        Confidence.VERIFIED,
        "2 locations recorded from discovery",
        source_type="discovery",
    )
    result = analyze_rules(_ctx(business, _score(30), [metadata], locations))
    joined = " | ".join(result.opportunities)
    assert "Add online booking" not in joined
    assert any("multi-location" in o for o in result.opportunities)


def test_analyze_rules_selects_package_and_values() -> None:
    business = Business(id=1, name="Glow", category="med spa", country="US")
    result = analyze_rules(_ctx(business, _score(65), []))
    assert result.recommended_package == "Multi-Location Automation"
    assert result.package_price_usd == 1000
    assert result.estimated_monthly_value_usd == 650
    assert "Multi-Location Automation" in result.recommended_solution


def test_analyze_rules_confidence_is_weakest_cited() -> None:
    business = Business(id=1, name="Glow", category="med spa", country="US")
    signals = [
        _signal("call_to_book", SignalCategory.OPERATIONAL, Confidence.VERIFIED),
        _signal(
            "manual_booking_language",
            SignalCategory.OPERATIONAL,
            Confidence.INFERRED,
            "dm to book",
        ),
    ]
    result = analyze_rules(_ctx(business, _score(60), signals))
    assert result.confidence == Confidence.INFERRED


def test_analyze_rules_confidence_unknown_without_signals() -> None:
    business = Business(id=1, name="Glow", category="med spa", country="US")
    result = analyze_rules(_ctx(business, _score(30), []))
    assert result.confidence == Confidence.UNKNOWN
    assert result.reasoning


def test_analyze_rules_multi_location_opportunity() -> None:
    business = Business(id=1, name="Chain", category="spa", country="US")
    locations = [
        Location(name="A", city="Dallas", country="US"),
        Location(name="B", city="Austin", country="US"),
    ]
    result = analyze_rules(_ctx(business, _score(70), [], locations))
    assert any("multi-location" in o for o in result.opportunities)


# --- analyze_business (integration) ---------------------------------------


def test_analyze_business_persists_rule_analysis(db, tmp_path) -> None:
    repo = Repository(db)
    business, _ = repo.upsert_business(
        Business(name="Glow", website="https://glow.example", category="med spa", country="US")
    )
    repo.add_signal(
        _signal("call_to_book", SignalCategory.OPERATIONAL, Confidence.VERIFIED)
    )
    settings = Settings(cache_dir=str(tmp_path / "cache"))
    opportunity = analyze_business(repo, business.id, settings)
    assert opportunity.analysis_type == AnalysisType.RULE
    assert opportunity.recommended_package

    stored = repo.opportunity_for(business.id, AnalysisType.RULE)
    assert stored is not None
    assert stored.recommended_package == opportunity.recommended_package


def test_analyze_business_scores_when_missing(db, tmp_path) -> None:
    repo = Repository(db)
    business, _ = repo.upsert_business(Business(name="Glow", category="med spa", country="US"))
    settings = Settings(cache_dir=str(tmp_path / "cache"))
    analyze_business(repo, business.id, settings)
    assert repo.latest_score(business.id) is not None


def test_analyze_business_unknown_raises(db, tmp_path) -> None:
    repo = Repository(db)
    settings = Settings(cache_dir=str(tmp_path / "cache"))
    with pytest.raises(LookupError):
        analyze_business(repo, 4242, settings)


# --- AI analyzer ----------------------------------------------------------


class _StubResponse:
    def __init__(self, status: int, payload: dict) -> None:
        self.status_code = status
        self._payload = payload

    def json(self) -> dict:
        return self._payload


class _StubSession:
    def __init__(self, response: _StubResponse) -> None:
        self.response = response
        self.calls: list[dict] = []
        self.urls: list[str] = []

    def post(self, url: str, **kwargs: object) -> _StubResponse:
        self.urls.append(url)
        self.calls.append(kwargs)  # type: ignore[arg-type]
        return self.response


def _ai_settings(**overrides: object) -> Settings:
    base = dict(ai_enabled=True, ai_api_key="test-key", cache_dir="data/cache")
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def _ai_payload(pains: list[str], opportunities: list[str]) -> dict:
    return {
        "choices": [
            {
                "message": {
                    "content": json.dumps(
                        {
                            "pain_points": pains,
                            "opportunities": opportunities,
                            "recommended_solution": "call_to_book automation",
                        }
                    )
                }
            }
        ]
    }


def _ai_context() -> AnalysisContext:
    business = Business(id=1, name="Glow", category="med spa", country="US")
    return _ctx(
        business,
        _score(60),
        [
            _signal(
                "call_to_book", SignalCategory.OPERATIONAL, Confidence.VERIFIED, "call us to book"
            )
        ],
    )


def test_ai_requires_enabled_flag() -> None:
    analyzer = AIAnalyzer(Settings(ai_enabled=False, ai_api_key="k"))
    with pytest.raises(ValueError, match="not enabled"):
        analyzer.analyze(_ai_context())


def test_ai_requires_api_key() -> None:
    # A remote (non-local) endpoint still requires a key; the local-first
    # default would otherwise proceed without one.
    analyzer = AIAnalyzer(
        Settings(
            ai_enabled=True,
            ai_api_key="",
            ai_base_url="https://api.openai.com/v1",
        )
    )
    with pytest.raises(ValueError, match="API key"):
        analyzer.analyze(_ai_context())


def test_ai_grounding_splits_claims() -> None:
    payload = _ai_payload(
        pains=["Phone booking friction observed (call_to_book)"],
        opportunities=["They already run enterprise AI CRM"],
    )
    session = _StubSession(_StubResponse(200, payload))
    analyzer = AIAnalyzer(_ai_settings(), session=session)
    result = analyzer.analyze(_ai_context())
    assert result.analysis_type == AnalysisType.AI
    assert len(result.pain_points) == 1
    assert len(result.ungrounded_claims) == 1
    assert result.confidence == Confidence.INFERRED


def test_ai_cited_claim_grounded_fabricated_claim_ungrounded() -> None:
    payload = _ai_payload(
        pains=["Phone booking friction observed (call_to_book)"],
        opportunities=["Buy our enterprise CRM (invented_key)"],
    )
    session = _StubSession(_StubResponse(200, payload))
    analyzer = AIAnalyzer(_ai_settings(), session=session)
    result = analyzer.analyze(_ai_context())
    assert len(result.pain_points) == 1
    assert result.opportunities == ()
    assert any("invented_key" in claim for claim in result.ungrounded_claims)
    assert result.confidence == Confidence.INFERRED


def test_ai_missing_citation_is_ungrounded() -> None:
    payload = _ai_payload(
        pains=["The business lacks a modern digital strategy"],
        opportunities=[],
    )
    session = _StubSession(_StubResponse(200, payload))
    analyzer = AIAnalyzer(_ai_settings(), session=session)
    result = analyzer.analyze(_ai_context())
    assert result.pain_points == ()
    assert len(result.ungrounded_claims) == 1
    assert result.confidence == Confidence.UNKNOWN


def test_ai_prompt_lists_allowed_keys_and_demands_citations() -> None:
    payload = _ai_payload(pains=["call_to_book friction"], opportunities=[])
    session = _StubSession(_StubResponse(200, payload))
    AIAnalyzer(_ai_settings(), session=session).analyze(_ai_context())
    system = session.calls[0]["json"]["messages"][0]["content"]
    user = session.calls[0]["json"]["messages"][1]["content"]
    assert "Allowed signal keys" in system
    assert "(call_to_book)" in system  # worked few-shot example cites a key
    assert "Allowed signal keys" in user
    assert "call_to_book" in user
    assert "every opportunity must end with (signal_key)" in user


def test_ai_never_reports_verified_confidence() -> None:
    payload = _ai_payload(pains=["call_to_book friction"], opportunities=[])
    session = _StubSession(_StubResponse(200, payload))
    analyzer = AIAnalyzer(_ai_settings(), session=session)
    result = analyzer.analyze(_ai_context())
    assert result.confidence != Confidence.VERIFIED


def test_ai_all_ungrounded_is_unknown_confidence() -> None:
    payload = _ai_payload(pains=["Total fabrication"], opportunities=[])
    session = _StubSession(_StubResponse(200, payload))
    analyzer = AIAnalyzer(_ai_settings(), session=session)
    result = analyzer.analyze(_ai_context())
    assert result.pain_points == ()
    assert len(result.ungrounded_claims) == 1
    assert result.confidence == Confidence.UNKNOWN


def test_ai_invalid_json_raises() -> None:
    bad = _StubResponse(200, {"choices": [{"message": {"content": "not json"}}]})
    session = _StubSessionSeq([bad, bad])
    analyzer = AIAnalyzer(_ai_settings(), session=session)
    with pytest.raises(ValueError, match="JSON"):
        analyzer.analyze(_ai_context())
    assert len(session.calls) == 2


def test_ai_http_error_raises() -> None:
    session = _StubSession(_StubResponse(500, {}))
    analyzer = AIAnalyzer(_ai_settings(), session=session)
    with pytest.raises(ValueError, match="status"):
        analyzer.analyze(_ai_context())


def test_ai_posts_to_configured_base_url_chat_completions() -> None:
    payload = _ai_payload(pains=["call_to_book friction"], opportunities=[])
    session = _StubSession(_StubResponse(200, payload))
    settings = _ai_settings(ai_base_url="http://localhost:11434/v1")
    analyzer = AIAnalyzer(settings, session=session)
    analyzer.analyze(_ai_context())
    assert session.urls == ["http://localhost:11434/v1/chat/completions"]


def test_ai_uses_dedicated_ai_timeout() -> None:
    payload = _ai_payload(pains=["call_to_book friction"], opportunities=[])
    session = _StubSession(_StubResponse(200, payload))
    settings = _ai_settings(http_timeout=15, ai_timeout=240)
    analyzer = AIAnalyzer(settings, session=session)
    analyzer.analyze(_ai_context())
    assert session.calls[0]["timeout"] == 240


def test_analyze_business_ai_requires_flag(db, tmp_path) -> None:
    repo = Repository(db)
    business, _ = repo.upsert_business(Business(name="Glow", category="med spa", country="US"))
    settings = Settings(cache_dir=str(tmp_path / "cache"), ai_enabled=False)
    with pytest.raises(ValueError, match="not enabled"):
        analyze_business(repo, business.id, settings, use_ai=True)


# --- AI budget, cache and robustness (fixes 1, 2, 11) --------------------


def test_ai_call_budget_enforces_max_calls() -> None:
    from app.opportunities.ai import AiCallBudget

    budget = AiCallBudget(2)
    budget.consume()
    budget.consume()
    with pytest.raises(ValueError, match="budget"):
        budget.consume()


def test_ai_analyze_consumes_budget_before_http() -> None:
    from app.opportunities.ai import AiCallBudget

    payload = _ai_payload(pains=["call_to_book friction"], opportunities=[])
    session = _StubSession(_StubResponse(200, payload))
    analyzer = AIAnalyzer(_ai_settings(), session=session)
    budget = AiCallBudget(1)
    analyzer.analyze(_ai_context(), budget=budget)
    with pytest.raises(ValueError, match="budget"):
        analyzer.analyze(_ai_context(), budget=budget)
    assert len(session.urls) == 1


class _StubSessionSeq:
    def __init__(self, responses: list[_StubResponse]) -> None:
        self.responses = list(responses)
        self.calls: list[dict] = []

    def post(self, url: str, **kwargs: object) -> _StubResponse:
        self.calls.append(kwargs)  # type: ignore[arg-type]
        return self.responses.pop(0)


def _truncated_response() -> _StubResponse:
    return _StubResponse(
        200,
        {"choices": [{"message": {"content": ""}, "finish_reason": "length"}]},
    )


def test_ai_retries_once_with_configured_budget_on_truncated_response() -> None:
    session = _StubSessionSeq(
        [
            _truncated_response(),
            _StubResponse(200, _ai_payload(pains=["call_to_book friction"], opportunities=[])),
        ]
    )
    settings = _ai_settings(ai_max_tokens=1024)
    analyzer = AIAnalyzer(settings, session=session)
    result = analyzer.analyze(_ai_context())
    assert len(session.calls) == 2
    assert session.calls[0]["json"]["max_tokens"] == 1024
    assert session.calls[1]["json"]["max_tokens"] == 1024
    assert session.calls[1]["json"]["model"] == settings.ai_model
    assert result.confidence == Confidence.INFERRED


def test_ai_truncated_retry_counts_toward_budget_limit() -> None:
    from app.opportunities.ai import AiCallBudget

    session = _StubSessionSeq(
        [
            _truncated_response(),
            _StubResponse(200, _ai_payload(pains=["call_to_book friction"], opportunities=[])),
        ]
    )
    analyzer = AIAnalyzer(_ai_settings(), session=session)
    budget = AiCallBudget(2)
    analyzer.analyze(_ai_context(), budget=budget)
    assert budget.used == 2


def test_ai_truncated_retry_honors_exhausted_budget() -> None:
    from app.opportunities.ai import AiCallBudget

    session = _StubSessionSeq([_truncated_response()])
    analyzer = AIAnalyzer(_ai_settings(), session=session)
    budget = AiCallBudget(1)
    with pytest.raises(ValueError, match="budget"):
        analyzer.analyze(_ai_context(), budget=budget)
    assert len(session.calls) == 1


def test_ai_retry_uses_configured_timeout() -> None:
    session = _StubSessionSeq(
        [
            _truncated_response(),
            _StubResponse(200, _ai_payload(pains=["call_to_book friction"], opportunities=[])),
        ]
    )
    settings = _ai_settings(ai_timeout=60)
    analyzer = AIAnalyzer(settings, session=session)
    analyzer.analyze(_ai_context())
    assert session.calls[0]["timeout"] == 60
    assert session.calls[1]["timeout"] == 60


def test_analyze_business_forwards_budget(db, tmp_path, monkeypatch) -> None:
    import app.opportunities.analyze as analyze_mod
    from app.opportunities.ai import AiCallBudget

    repo = Repository(db)
    business, _ = repo.upsert_business(Business(name="Glow", category="med spa", country="US"))
    settings = _ai_settings(cache_dir=str(tmp_path / "cache"))
    captured: dict = {}

    class FakeAnalyzer:
        def __init__(self, _settings: object, **_kwargs: object) -> None:
            pass

        def analyze(self, context, *, budget=None):  # type: ignore[no-untyped-def]
            captured["budget"] = budget
            return analyze_mod.analyze_rules(context)

    monkeypatch.setattr(analyze_mod, "AIAnalyzer", FakeAnalyzer)
    budget = AiCallBudget(3)
    analyze_business(repo, business.id, settings, use_ai=True, budget=budget)
    assert captured["budget"] is budget


def test_ai_local_endpoint_requires_no_key() -> None:
    payload = _ai_payload(pains=["call_to_book friction"], opportunities=[])
    session = _StubSession(_StubResponse(200, payload))
    settings = _ai_settings(ai_api_key="", ai_base_url="http://localhost:11434/v1")
    analyzer = AIAnalyzer(settings, session=session)
    result = analyzer.analyze(_ai_context())
    assert result.analysis_type == AnalysisType.AI
    assert "Authorization" not in session.calls[0]["headers"]


def test_ai_cloud_endpoint_without_key_still_rejected() -> None:
    analyzer = AIAnalyzer(
        _ai_settings(ai_api_key="", ai_base_url="https://api.openai.com/v1")
    )
    with pytest.raises(ValueError, match="API key"):
        analyzer.analyze(_ai_context())


def test_ai_parses_fenced_json_content() -> None:
    inner = json.dumps(
        {
            "pain_points": ["Phone booking friction observed (call_to_book)"],
            "opportunities": [],
            "recommended_solution": "call_to_book automation",
        }
    )
    payload = {"choices": [{"message": {"content": f"```json\n{inner}\n```"}}]}
    session = _StubSession(_StubResponse(200, payload))
    analyzer = AIAnalyzer(_ai_settings(), session=session)
    result = analyzer.analyze(_ai_context())
    assert result.analysis_type == AnalysisType.AI
    assert len(result.pain_points) == 1


def _ai_content_response(content: str) -> _StubResponse:
    return _StubResponse(200, {"choices": [{"message": {"content": content}}]})


def test_ai_parses_fenced_json_with_surrounding_prose() -> None:
    inner = json.dumps(
        {
            "pain_points": ["Phone booking friction observed (call_to_book)"],
            "opportunities": [],
            "recommended_solution": "call_to_book automation",
        }
    )
    content = f"Sure! Here is the analysis:\n```json\n{inner}\n```\nLet me know!"
    session = _StubSession(_ai_content_response(content))
    result = AIAnalyzer(_ai_settings(), session=session).analyze(_ai_context())
    assert result.analysis_type == AnalysisType.AI
    assert len(result.pain_points) == 1


def test_ai_parses_raw_json_embedded_in_prose() -> None:
    inner = json.dumps(
        {
            "pain_points": ["Phone booking friction observed (call_to_book)"],
            "opportunities": [],
            "recommended_solution": "call_to_book automation",
        }
    )
    content = f"Here you go: {inner} - hope that helps!"
    session = _StubSession(_ai_content_response(content))
    result = AIAnalyzer(_ai_settings(), session=session).analyze(_ai_context())
    assert result.analysis_type == AnalysisType.AI
    assert len(result.pain_points) == 1


def test_ai_extracts_object_after_unparseable_braces_in_prose() -> None:
    inner = json.dumps(
        {
            "pain_points": ["Phone booking friction observed (call_to_book)"],
            "opportunities": [],
            "recommended_solution": "call_to_book automation",
        }
    )
    content = f"The schema is {{pain_points, opportunities}} -> {inner}"
    session = _StubSession(_ai_content_response(content))
    result = AIAnalyzer(_ai_settings(), session=session).analyze(_ai_context())
    assert result.analysis_type == AnalysisType.AI
    assert len(result.pain_points) == 1


def test_ai_fenced_but_invalid_json_still_fails_controlled() -> None:
    bad = "```json\n{\"pain_points\": [}\n```"
    session = _StubSessionSeq([_ai_content_response(bad), _ai_content_response(bad)])
    analyzer = AIAnalyzer(_ai_settings(), session=session)
    with pytest.raises(ValueError, match="not valid JSON"):
        analyzer.analyze(_ai_context())
    assert len(session.calls) == 2


def test_ai_cache_reuses_response_when_enabled(tmp_path) -> None:
    payload = _ai_payload(pains=["call_to_book friction"], opportunities=[])
    settings = _ai_settings(
        ai_cache_enabled=True, cache_dir=str(tmp_path / "cache")
    )
    first_session = _StubSession(_StubResponse(200, payload))
    first = AIAnalyzer(settings, session=first_session).analyze(_ai_context())
    assert len(first_session.urls) == 1

    class ExplodingSession:
        def post(self, *_args: object, **_kwargs: object) -> object:
            raise AssertionError("cache hit must not hit the network")

    cached = AIAnalyzer(settings, session=ExplodingSession()).analyze(_ai_context())
    assert cached.pain_points == first.pain_points
    assert cached.recommended_solution == first.recommended_solution


def test_ai_cache_disabled_by_default(tmp_path) -> None:
    payload = _ai_payload(pains=["call_to_book friction"], opportunities=[])
    settings = _ai_settings(cache_dir=str(tmp_path / "cache"))
    session = _StubSession(_StubResponse(200, payload))
    AIAnalyzer(settings, session=session).analyze(_ai_context())
    AIAnalyzer(settings, session=session).analyze(_ai_context())
    assert len(session.urls) == 2
    cache_root = tmp_path / "cache" / "ai"
    assert not cache_root.exists()


def test_opportunities_config_loads() -> None:
    config = load_opportunities()
    assert config["rules"]
    assert all({"fact", "when", "opportunity"} <= set(r) for r in config["rules"])


# --- AI failure modes (empty content, malformed JSON, timeout) ------------


def _empty_content_response() -> _StubResponse:
    return _StubResponse(
        200,
        {"choices": [{"message": {"content": ""}, "finish_reason": "length"}]},
    )


class _TimeoutSession:
    def __init__(self, error: Exception) -> None:
        self.error = error
        self.calls: list[dict] = []

    def post(self, url: str, **kwargs: object) -> object:
        self.calls.append(kwargs)  # type: ignore[arg-type]
        raise self.error


def test_ai_empty_content_is_recoverable_error_after_one_retry() -> None:
    session = _StubSessionSeq([_empty_content_response(), _empty_content_response()])
    analyzer = AIAnalyzer(_ai_settings(), session=session)
    with pytest.raises(ValueError, match="empty content"):
        analyzer.analyze(_ai_context())
    assert len(session.calls) == 2


def test_ai_empty_content_retries_then_succeeds() -> None:
    session = _StubSessionSeq(
        [
            _empty_content_response(),
            _StubResponse(200, _ai_payload(pains=["call_to_book friction"], opportunities=[])),
        ]
    )
    analyzer = AIAnalyzer(_ai_settings(), session=session)
    result = analyzer.analyze(_ai_context())
    assert len(session.calls) == 2
    assert result.analysis_type == AnalysisType.AI


def test_ai_malformed_json_is_recoverable_error_after_one_retry() -> None:
    bad = _StubResponse(200, {"choices": [{"message": {"content": "nope {"}}]})
    session = _StubSessionSeq([bad, bad])
    analyzer = AIAnalyzer(_ai_settings(), session=session)
    with pytest.raises(ValueError, match="not valid JSON"):
        analyzer.analyze(_ai_context())
    assert len(session.calls) == 2


def test_ai_malformed_envelope_is_recoverable_error_after_one_retry() -> None:
    broken = _StubResponse(200, {"choices": []})
    session = _StubSessionSeq([broken, broken])
    analyzer = AIAnalyzer(_ai_settings(), session=session)
    with pytest.raises(ValueError, match="attempt"):
        analyzer.analyze(_ai_context())
    assert len(session.calls) == 2


def test_ai_timeout_is_not_retried() -> None:
    session = _TimeoutSession(TimeoutError("Read timed out. (read timeout=600)"))
    analyzer = AIAnalyzer(_ai_settings(), session=session)
    with pytest.raises(ValueError, match="AI request failed"):
        analyzer.analyze(_ai_context())
    assert len(session.calls) == 1
    assert session.calls[0]["timeout"] == 600


def test_ai_retry_never_expands_beyond_configured_limits() -> None:
    session = _StubSessionSeq([_empty_content_response(), _empty_content_response()])
    settings = _ai_settings(ai_max_tokens=1024, ai_timeout=600)
    analyzer = AIAnalyzer(settings, session=session)
    with pytest.raises(ValueError, match="attempt"):
        analyzer.analyze(_ai_context())
    assert len(session.calls) == 2
    for call in session.calls:
        assert call["json"]["max_tokens"] == 1024
        assert call["json"]["model"] == settings.ai_model
        assert call["timeout"] == 600


def test_ai_disables_thinking_for_local_endpoint() -> None:
    payload = _ai_payload(pains=["call_to_book friction"], opportunities=[])
    session = _StubSession(_StubResponse(200, payload))
    settings = _ai_settings(ai_base_url="http://localhost:11434/v1")
    AIAnalyzer(settings, session=session).analyze(_ai_context())
    assert session.calls[0]["json"]["reasoning_effort"] == "none"


def test_ai_does_not_send_thinking_field_to_cloud_endpoint() -> None:
    payload = _ai_payload(pains=["call_to_book friction"], opportunities=[])
    session = _StubSession(_StubResponse(200, payload))
    settings = _ai_settings(ai_base_url="https://api.openai.com/v1")
    AIAnalyzer(settings, session=session).analyze(_ai_context())
    assert "reasoning_effort" not in session.calls[0]["json"]
