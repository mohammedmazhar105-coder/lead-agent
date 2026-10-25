"""Deterministic, offline rubric evaluation for sales drafts.

The examples below are reviewed by hand: the grounded template is a good
message, the weak template is honest but thin, and the rejected drafts contain
the failure modes the review step must catch. No network, no AI, no send.
"""

from __future__ import annotations

from typing import Any

from app.models import (
    Business,
    Confidence,
    Contact,
    EmailStatus,
    Signal,
    SignalCategory,
)
from app.sales.analysis import SalesAnalysis
from app.sales.drafter import SalesDraft, render_sales_template
from app.sales.evaluation import DIMENSIONS, evaluate_sales_draft
from app.sales.strategy import build_sales_brief

# --- reviewed fixtures -------------------------------------------------


def _business(**overrides: Any) -> Business:
    base: dict[str, Any] = {
        "name": "Glow Med Spa",
        "website": "https://glow.example",
        "domain": "glow.example",
        "city": "Austin",
        "country": "US",
        "category": "med spa",
        "source": "test",
    }
    base.update(overrides)
    return Business(**base)


def _signal(**overrides: Any) -> Signal:
    base: dict[str, Any] = {
        "business_id": 1,
        "category": SignalCategory.OPERATIONAL,
        "key": "call_to_book",
        "value": "yes",
        "evidence": "Please call us to book an appointment",
        "confidence": Confidence.VERIFIED,
        "source_url": "https://glow.example/contact",
        "source_type": "website",
    }
    base.update(overrides)
    return Signal(**base)


def _contact(**overrides: Any) -> Contact:
    base: dict[str, Any] = {
        "business_id": 1,
        "full_name": "Jane Roe",
        "title": "Owner",
        "role_tier": 1,
        "email": "jane@glow.example",
        "email_status": EmailStatus.VERIFIED,
        "confidence": Confidence.VERIFIED,
        "provider": "website",
        "source_url": "https://glow.example/team",
        "evidence": "Jane Roe, Owner | email observed: jane@glow.example",
    }
    base.update(overrides)
    return Contact(**base)


def _brief(*, grounded: bool = True, contact: bool = True):
    return build_sales_brief(
        _business(),
        (_signal(),) if grounded else (),
        (),
        [_contact()] if contact else [],
        lead_score=70 if grounded else 5,
    )


def _draft(
    body: str,
    *,
    subject: str = "A quick idea for Glow Med Spa",
    evidence_keys: tuple[str, ...] = ("call_to_book",),
) -> SalesDraft:
    analysis = SalesAnalysis(
        subject=subject,
        body=body,
        observation="x",
        problem="y",
        capability="z",
        evidence_keys=evidence_keys,
        principle_keys=(),
        unresolved=(),
    )
    return SalesDraft(
        subject=subject,
        body=body,
        model="reviewed-example",
        confidence=Confidence.INFERRED,
        analysis=analysis,
    )


_REJECTED_BODY = (
    "Hi [First Name],\n\n"
    "We guarantee 40% more bookings and most clinics lose $5,000 a month. "
    "Our cutting-edge platform is a game-changer. Act now. Act now."
)


# --- rubric -------------------------------------------------------------


def test_grounded_template_scores_high_and_passes() -> None:
    brief = _brief()
    draft = render_sales_template(brief)
    result = evaluate_sales_draft(draft, brief=brief)
    assert result.passed is True
    assert result.blocking == ()
    assert result.overall >= 90
    assert {item.name for item in result.dimensions} == set(DIMENSIONS)
    for item in result.dimensions:
        assert 0 <= item.score <= 100
        assert item.score >= 80, (item.name, item.reasons)


def test_honest_general_email_passes_but_scores_lower_on_grounding() -> None:
    brief = _brief(grounded=False, contact=False)
    draft = render_sales_template(brief)
    result = evaluate_sales_draft(draft, brief=brief)
    assert result.passed is True
    assert result.blocking == ()
    grounding = result.score_for("grounding")
    assert grounding is not None
    assert grounding.score < 100
    assert any("no observation" in reason for reason in grounding.reasons)


def test_unsupported_claims_fail_grounding_and_compliance() -> None:
    brief = _brief()
    result = evaluate_sales_draft(_draft(_REJECTED_BODY), brief=brief)
    assert result.passed is False
    assert any("unsupported money claim" in p for p in result.blocking)
    assert any("unsupported percentage claim" in p for p in result.blocking)
    grounding = result.score_for("grounding")
    compliance = result.score_for("compliance")
    assert grounding is not None and grounding.score < 100
    assert compliance is not None and compliance.score < 100


def test_placeholder_and_missing_cta_fail_the_review() -> None:
    brief = _brief()
    body = _REJECTED_BODY
    result = evaluate_sales_draft(_draft(body), brief=brief)
    assert result.passed is False
    assert any("placeholder" in p for p in result.blocking)
    cta = result.score_for("cta")
    assert cta is not None and cta.score < 100


def test_missing_call_to_action_scores_zero() -> None:
    brief = _brief()
    body = (
        "Hi Jane,\n\n"
        "I had a quick look at Glow Med Spa, where the site asks clients to call "
        "to book. If I have read that right, that can mean enquiries outside "
        "opening hours go unanswered. OppleAI provides an online booking flow "
        "for appointment-based businesses. I hope this is useful."
    )
    result = evaluate_sales_draft(_draft(body), brief=brief)
    assert result.passed is False
    cta = result.score_for("cta")
    assert cta is not None and cta.score == 0


def test_fabricated_evidence_key_blocks_and_lowers_grounding() -> None:
    brief = _brief()
    draft = _draft(
        "Hi Jane,\n\nI had a quick look at Glow Med Spa, where the site asks "
        "clients to call to book. Would you be open to a short call?",
        evidence_keys=("ghost_key",),
    )
    result = evaluate_sales_draft(draft, brief=brief)
    assert result.passed is False
    assert any("fabricated evidence key" in p for p in result.blocking)
    grounding = result.score_for("grounding")
    assert grounding is not None and grounding.score < 100


def test_evaluation_is_deterministic_and_serialisable() -> None:
    brief = _brief()
    draft = render_sales_template(brief)
    first = evaluate_sales_draft(draft, brief=brief)
    second = evaluate_sales_draft(draft, brief=brief)
    assert first == second
    payload = first.as_dict()
    assert payload["passed"] is True
    assert set(payload["dimensions"]) == set(DIMENSIONS)  # type: ignore[arg-type]
