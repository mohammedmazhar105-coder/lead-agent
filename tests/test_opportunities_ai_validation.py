"""Tests for AI analysis parsing and validation of edge cases.

Covers regression cases for AI model output parsing, including the
post-parse field-type validation inside ``AIAnalyzer.analyze``.
"""
from __future__ import annotations

import json

import pytest

from app.config.defaults import (
    load_categories,
    load_packages,
    load_scoring,
    load_signal_rules,
)
from app.config.settings import Settings
from app.models import (
    Business,
    Classification,
    Confidence,
    LeadScore,
    Signal,
    SignalCategory,
)
from app.opportunities.ai import AIAnalyzer, parse_ai_json
from app.opportunities.rules import AnalysisContext


def test_parse_ai_json_with_empty_recommended_solution() -> None:
    """AI models sometimes return empty string for recommended_solution."""
    content = (
        '{"pain_points": ["Long wait times for appointments (signal_key)"], '
        '"opportunities": ["Limited availability for evening sessions (signal_key)"], '
        '"recommended_solution": ""}'
    )
    parsed = parse_ai_json(content)
    assert parsed["pain_points"] == [
        "Long wait times for appointments (signal_key)"
    ]
    assert parsed["opportunities"] == [
        "Limited availability for evening sessions (signal_key)"
    ]
    assert parsed["recommended_solution"] == ""


def test_parse_ai_json_with_valid_citation_form() -> None:
    """Model returns properly cited claims."""
    content = (
        '{"pain_points": ["Inconsistent scheduling (signal_key)"], '
        '"opportunities": ["Streamline scheduling (signal_key)"], '
        '"recommended_solution": "Automate scheduling (signal_key)"}'
    )
    parsed = parse_ai_json(content)
    assert isinstance(parsed["pain_points"], list)
    assert isinstance(parsed["opportunities"], list)
    assert isinstance(parsed["recommended_solution"], str)


# --- field-type validation via AIAnalyzer.analyze -------------------------


class _StubResponse:
    """Minimal stand-in for a ``requests`` response (status + JSON body)."""

    def __init__(self, status: int, payload: dict) -> None:
        self.status_code = status
        self._payload = payload

    def json(self) -> dict:
        return self._payload


class _StubSession:
    """Records every POST so tests can assert retry behavior.

    Same pattern as ``_StubSession`` in ``tests/test_opportunities.py``.
    """

    def __init__(self, response: _StubResponse) -> None:
        self.response = response
        self.calls: list[dict] = []
        self.urls: list[str] = []

    def post(self, url: str, **kwargs: object) -> _StubResponse:
        self.urls.append(url)
        self.calls.append(kwargs)  # type: ignore[arg-type]
        return self.response


def _ai_content_response(content: str) -> dict:
    return {"choices": [{"message": {"content": content}}]}


def _ai_context() -> AnalysisContext:
    business = Business(id=1, name="Glow", category="med spa", country="US")
    score = LeadScore(
        business_id=1,
        total=60,
        classification=Classification.POSSIBLE,
        complexity=0,
    )
    signal = Signal(
        business_id=1,
        category=SignalCategory.OPERATIONAL,
        key="call_to_book",
        value="call_to_book",
        evidence="call us to book",
        confidence=Confidence.VERIFIED,
    )
    return AnalysisContext(
        business=business,
        score=score,
        signals=(signal,),
        locations=(),
        packages_config=load_packages(),
        scoring_config=load_scoring(),
        categories_config=load_categories(),
        label_by_key={
            str(r["key"]): str(r.get("label", r["key"])) for r in load_signal_rules()
        },
    )


def test_ai_analyzer_rejects_string_pain_points(tmp_path) -> None:
    """Wrong field types fail with the controlled domain error.

    The response is valid JSON, so the parse-level retry loop accepts it on
    the first attempt; the field-type check afterwards raises
    ``unexpected field types`` instead of crashing or silently degrading
    to rule-based output.
    """
    content = json.dumps(
        {
            "pain_points": "Phone booking friction observed (call_to_book)",
            "opportunities": [],
            "recommended_solution": "call_to_book automation",
        }
    )
    session = _StubSession(_StubResponse(200, _ai_content_response(content)))
    analyzer = AIAnalyzer(
        Settings(
            ai_enabled=True,
            ai_api_key="test-key",
            cache_dir=str(tmp_path / "cache"),
        ),
        session=session,
    )
    with pytest.raises(ValueError, match="unexpected field types"):
        analyzer.analyze(_ai_context())
    # The type check sits after the retry loop: valid JSON is not re-posted.
    assert len(session.calls) == 1


# --- opt-in guards --------------------------------------------------------


class _NoCallSession:
    """Transport that fails loudly if an AI call is attempted."""

    def __init__(self) -> None:
        self.calls = 0

    def post(self, url: str, **kwargs: object) -> None:  # noqa: ARG002
        self.calls += 1
        raise AssertionError("AI transport must not be called when disabled")


def test_disabled_ai_never_reaches_the_transport() -> None:
    session = _NoCallSession()
    analyzer = AIAnalyzer(Settings(ai_enabled=False), session=session)
    with pytest.raises(ValueError, match="not enabled"):
        analyzer.analyze(_ai_context())
    assert session.calls == 0


def test_remote_ai_without_a_key_never_reaches_the_transport() -> None:
    session = _NoCallSession()
    analyzer = AIAnalyzer(
        Settings(
            ai_enabled=True,
            ai_api_key="",
            ai_base_url="https://api.example.com/v1",
        ),
        session=session,
    )
    with pytest.raises(ValueError, match="API key"):
        analyzer.analyze(_ai_context())
    assert session.calls == 0


def test_unavailable_model_fails_without_rule_fallback(tmp_path) -> None:
    session = _StubSession(
        _StubResponse(404, {"error": {"message": "model not found"}})
    )
    analyzer = AIAnalyzer(
        Settings(
            ai_enabled=True,
            ai_api_key="test-key",
            ai_base_url="https://api.example.com/v1",
            cache_dir=str(tmp_path / "cache"),
        ),
        session=session,
    )
    with pytest.raises(ValueError, match="status 404"):
        analyzer.analyze(_ai_context())
    # The failure is surfaced, not silently replaced by rule output.
    assert len(session.calls) == 1
