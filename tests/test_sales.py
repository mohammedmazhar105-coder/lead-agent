"""Evidence-grounded, psychology-aware sales engine.

Everything here is deterministic and offline: no network, no AI, no send. The AI
drafter is exercised with a fake session so the OpenAI-compatible path is tested
without contacting Ollama. The central invariants are: nothing is invented, an
inference never becomes a fact, scarcity/social proof appear only when a real
documented condition exists, fabricated evidence is rejected, and a draft is
only ever a reviewable draft.
"""

from __future__ import annotations

from typing import Any

import pytest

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
from app.opportunities.ai import AiCallBudget
from app.outreach import service
from app.outreach.models import DraftStatus
from app.outreach.store import OutreachStore
from app.sales.analysis import SalesAnalysis, validate_analysis
from app.sales.drafter import (
    SalesDraft,
    SalesDrafter,
    generate_sales_draft,
    render_sales_template,
    validate_sales_draft,
    word_count,
)
from app.sales.principles import PrincipleInputs, select_principles
from app.sales.service import generate_sales_drafts
from app.sales.strategy import ClaimState, build_sales_brief

# --- fixtures ----------------------------------------------------------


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


def _settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "ai_enabled": False,
        "outreach_provider": "fake",
        "outreach_sender_name": "Alex",
        "outreach_sender_email": "founder@oppleai.com",
        "outreach_physical_address": "1 Test St, Austin, TX",
        "outreach_unsubscribe_base_url": "https://oppleai.com/u",
        "outreach_unsubscribe_secret": "test-unsubscribe-secret",
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def _seed(repository: Repository, *, signals: tuple[Signal, ...] | None = None) -> int:
    business, _ = repository.upsert_business(_business())
    assert business.id is not None
    repository.add_signal(_signal(business_id=business.id))
    for extra in signals or ():
        repository.add_signal(
            Signal(**{**_signal().__dict__, **extra.__dict__, "business_id": business.id})
        )
    return business.id


def _store_repo() -> tuple[OutreachStore, Repository]:
    database = Database(":memory:")
    database.initialize()
    return OutreachStore(database), Repository(database)


# --- evidence grounding -------------------------------------------------


def test_brief_is_grounded_in_recorded_signal() -> None:
    brief = build_sales_brief(
        _business(),
        (_signal(),),
        (),
        [_contact()],
        lead_score=70,
    )
    assert brief.observation.state is ClaimState.OBSERVED
    assert brief.observation.grounded
    assert brief.observation.evidence[0].key == "call_to_book"
    assert brief.observation.evidence[0].source_url == "https://glow.example/contact"
    assert brief.capability_evidence  # a real capability was selected


def test_brief_without_evidence_reports_unknown_and_withholds() -> None:
    brief = build_sales_brief(_business(), (), (), [], lead_score=5)
    assert brief.observation.state is ClaimState.UNKNOWN
    assert brief.problem.state is ClaimState.UNKNOWN
    assert brief.withhold_reasons  # it refuses to invent a problem
    assert not brief.observation.grounded


def test_contact_confidence_is_separate_from_business_confidence() -> None:
    brief = build_sales_brief(
        _business(),
        (_signal(confidence=Confidence.VERIFIED),),
        (),
        [_contact(confidence=Confidence.INFERRED, email_status=EmailStatus.INFERRED)],
        lead_score=70,
    )
    assert brief.analysis_confidence is Confidence.VERIFIED
    assert brief.contact_confidence is Confidence.INFERRED


def test_no_signal_means_no_capability_claim() -> None:
    brief = build_sales_brief(_business(), (), (), [_contact()], lead_score=1)
    assert not brief.capability_evidence
    assert brief.capability.state is ClaimState.UNKNOWN


def test_recorded_absence_is_inferred_never_observed() -> None:
    # A business with no website has a recorded absence, but that is an
    # interpretation of a discovery gap — it must stay INFERRED, never a fact.
    no_site = _business(website="", domain="")
    brief = build_sales_brief(no_site, (), (), [_contact()], lead_score=5)
    assert brief.observation.state is ClaimState.INFERRED
    assert brief.observation.evidence  # still carries its recorded evidence
    assert brief.observation.evidence[0].confidence is Confidence.INFERRED


# --- decision-maker / recipient ----------------------------------------


def test_recipient_uses_recorded_decision_maker() -> None:
    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    assert brief.recipient is not None
    assert brief.recipient.full_name == "Jane Roe"
    assert brief.recipient.title == "Owner"
    assert brief.recipient.email_status is EmailStatus.VERIFIED
    assert brief.recipient_state is ClaimState.OBSERVED
    assert brief.send_ready_recipient


def test_invalid_contact_is_never_selected() -> None:
    brief = build_sales_brief(
        _business(),
        (_signal(),),
        (),
        [_contact(email="dead@glow.example", email_status=EmailStatus.INVALID)],
        lead_score=70,
    )
    assert brief.recipient is None


def test_inferred_email_is_not_send_ready_but_keeps_status() -> None:
    brief = build_sales_brief(
        _business(),
        (_signal(),),
        (),
        [
            _contact(
                email_status=EmailStatus.INFERRED,
                confidence=Confidence.INFERRED,
            )
        ],
        lead_score=70,
    )
    assert brief.recipient is not None
    # Recorded as inferred, and not silently upgraded to verified.
    assert brief.recipient.email_status is EmailStatus.INFERRED
    assert not brief.send_ready_recipient
    assert brief.recipient_requires_review


# --- psychology selection ----------------------------------------------


def test_scarcity_is_omitted_without_a_documented_limitation() -> None:
    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    keys = {p.key for p in brief.principles}
    assert "scarcity" not in keys
    assert "social_proof" not in keys


def test_scarcity_only_appears_for_a_real_documented_limitation() -> None:
    brief = build_sales_brief(
        _business(),
        (_signal(),),
        (),
        [_contact()],
        lead_score=70,
        documented_scarcity="Onboarding is capped at 3 new clients in October.",
    )
    keys = {p.key for p in brief.principles}
    assert "scarcity" in keys


def test_social_proof_only_appears_when_authorized() -> None:
    brief = build_sales_brief(
        _business(),
        (_signal(),),
        (),
        [_contact()],
        lead_score=70,
        authorized_social_proof="A published case study the client approved.",
    )
    assert "social_proof" in {p.key for p in brief.principles}


def test_selection_is_conservative_without_evidence() -> None:
    selections = select_principles(PrincipleInputs())
    keys = {s.key for s in selections}
    # The two always-safe principles remain; nothing evidence-dependent appears.
    assert keys == {"cognitive_fluency", "commitment_autonomy"}
    for selection in selections:
        assert selection.rationale  # every choice is explained


def test_loss_aversion_requires_a_supported_impact() -> None:
    # A weakness with evidence and high severity yields an INFERRED impact and
    # therefore a loss-aversion selection; no evidence means no selection.
    with_impact = select_principles(PrincipleInputs(has_impact=True))
    without = select_principles(PrincipleInputs(has_impact=False))
    assert "loss_aversion" in {s.key for s in with_impact}
    assert "loss_aversion" not in {s.key for s in without}


# --- template drafting --------------------------------------------------


def test_template_draft_is_short_and_labelled_template() -> None:
    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    draft = render_sales_template(brief)
    assert draft.model == "template"
    assert draft.is_template
    assert draft.warnings == ()
    assert 50 <= word_count(draft.body) <= 90
    assert "Jane" in draft.body  # addressed to the named decision-maker


def test_template_never_states_an_invented_loss() -> None:
    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    draft = render_sales_template(brief)
    lowered = draft.body.lower()
    assert "you are losing" not in lowered
    assert "missed bookings" not in lowered
    # The impact, when present, is phrased as a possibility.
    assert "if this is happening" in lowered or "can mean" in lowered


def test_weak_evidence_template_stays_a_question() -> None:
    brief = build_sales_brief(_business(), (), (), [], lead_score=1)
    draft = render_sales_template(brief)
    assert draft.confidence is Confidence.UNKNOWN
    assert "I wanted to reach out" in draft.body
    assert draft.warnings == ()  # still a valid, honest, short message


# --- draft validation ---------------------------------------------------


def test_banned_phrase_is_rejected() -> None:
    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    analysis = SalesAnalysis(
        subject="Hi",
        body="We guarantee results and act now to revolutionize your business today.",
        observation="x",
        problem="y",
        capability="z",
        evidence_keys=("call_to_book",),
        principle_keys=(),
        unresolved=(),
    )
    draft = SalesDraft(
        subject=analysis.subject,
        body=analysis.body,
        model="fake",
        confidence=Confidence.INFERRED,
        analysis=analysis,
    )
    problems = validate_sales_draft(draft, brief=brief)
    assert any("banned phrase" in p for p in problems)


def test_overlong_body_is_rejected() -> None:
    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    analysis = SalesAnalysis(
        subject="Hi",
        body=" ".join(["word"] * 200),
        observation="x",
        problem="y",
        capability="z",
        evidence_keys=("call_to_book",),
        principle_keys=(),
        unresolved=(),
    )
    draft = SalesDraft(
        subject=analysis.subject,
        body=analysis.body,
        model="fake",
        confidence=Confidence.INFERRED,
        analysis=analysis,
    )
    problems = validate_sales_draft(draft, brief=brief)
    assert any("words" in p for p in problems)


def test_unrecorded_url_is_rejected() -> None:
    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    analysis = SalesAnalysis(
        subject="Hi",
        body=" ".join(
            [
                "I noticed your site asks clients to call.",
                "See https://not-recorded.example/claim for the detail.",
                "Would a short call be useful?",
            ]
            * 6
        ),
        observation="x",
        problem="y",
        capability="z",
        evidence_keys=("call_to_book",),
        principle_keys=(),
        unresolved=(),
    )
    draft = SalesDraft(
        subject=analysis.subject,
        body=analysis.body,
        model="fake",
        confidence=Confidence.INFERRED,
        analysis=analysis,
    )
    problems = validate_sales_draft(draft, brief=brief)
    assert any("unrecorded URL" in p for p in problems)


def test_unknown_observation_restated_as_fact_is_rejected() -> None:
    # A draft produced from a brief with no observation must not state the
    # UNKNOWN placeholder as though it were an observed fact.
    brief = build_sales_brief(
        _business(website="https://glow.example", domain="glow.example"),
        (),
        (),
        [_contact()],
        lead_score=5,
    )
    assert brief.observation.state is ClaimState.UNKNOWN
    body = (
        f"I looked at your site. {brief.observation.text}. "
        "Would a short call be useful?"
    )
    analysis = SalesAnalysis(
        subject="Hi",
        body=body,
        observation="x",
        problem="y",
        capability="z",
        evidence_keys=(),
        principle_keys=(),
        unresolved=(),
    )
    draft = SalesDraft(
        subject=analysis.subject,
        body=analysis.body,
        model="fake",
        confidence=Confidence.INFERRED,
        analysis=analysis,
    )
    problems = validate_sales_draft(draft, brief=brief)
    assert any("UNKNOWN claim as if it were a fact" in p for p in problems)


# --- personalization, CTA and claim validation -------------------------

_VALID_BODY = (
    "Hi Jane,\n\n"
    "I had a quick look at Glow Med Spa, where the site asks clients to call to "
    "book. If I have read that right, that can mean enquiries outside opening "
    "hours go unanswered. OppleAI provides an online booking flow for "
    "appointment-based businesses. Would you be open to a short 15-minute call?\n\n"
    "No problem at all if not."
)


def _draft(
    body: str, subject: str = "A quick idea for Glow Med Spa"
) -> SalesDraft:
    analysis = SalesAnalysis(
        subject=subject,
        body=body,
        observation="x",
        problem="y",
        capability="z",
        evidence_keys=("call_to_book",),
        principle_keys=(),
        unresolved=(),
    )
    return SalesDraft(
        subject=subject,
        body=body,
        model="fake",
        confidence=Confidence.INFERRED,
        analysis=analysis,
    )


def test_complete_personalised_draft_passes() -> None:
    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    assert validate_sales_draft(_draft(_VALID_BODY), brief=brief) == ()


def test_placeholder_text_is_rejected() -> None:
    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    body = _VALID_BODY.replace("Hi Jane,", "Hi [First Name],")
    problems = validate_sales_draft(_draft(body), brief=brief)
    assert any("placeholder" in p for p in problems)


def test_missing_greeting_is_rejected() -> None:
    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    body = _VALID_BODY.replace("Hi Jane,\n\n", "")
    problems = validate_sales_draft(_draft(body), brief=brief)
    assert any("open with a greeting" in p for p in problems)


def test_named_recipient_must_be_greeted_by_name() -> None:
    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    body = _VALID_BODY.replace("Hi Jane,", "Hello,")
    problems = validate_sales_draft(_draft(body), brief=brief)
    assert any("named recipient" in p and "Jane" in p for p in problems)


def test_missing_call_to_action_is_rejected() -> None:
    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    body = _VALID_BODY.replace(
        "Would you be open to a short 15-minute call?", "I hope this is useful."
    )
    problems = validate_sales_draft(_draft(body), brief=brief)
    assert any("call to action" in p for p in problems)


def test_generic_subject_is_rejected() -> None:
    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    problems = validate_sales_draft(
        _draft(_VALID_BODY, subject="Quick question"), brief=brief
    )
    assert any("not personalised" in p for p in problems)


def test_repeated_sentence_is_rejected() -> None:
    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    repeated = (
        "That can mean enquiries outside opening hours go unanswered. "
        "That can mean enquiries outside opening hours go unanswered."
    )
    body = _VALID_BODY.replace(
        "If I have read that right, that can mean enquiries outside opening "
        "hours go unanswered.",
        repeated,
    )
    problems = validate_sales_draft(_draft(body), brief=brief)
    assert any("repeats a sentence" in p for p in problems)


def test_subject_equal_to_body_is_rejected() -> None:
    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    problems = validate_sales_draft(_draft(_VALID_BODY, subject=_VALID_BODY), brief=brief)
    assert any("identical" in p for p in problems)


def test_unsupported_money_claim_is_rejected() -> None:
    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    body = _VALID_BODY.replace(
        "Would you be open to a short 15-minute call?",
        "Most clinics lose $5,000 a month. Would you be open to a short 15-minute call?",
    )
    problems = validate_sales_draft(_draft(body), brief=brief)
    assert any("unsupported money claim" in p and "$5,000" in p for p in problems)


def test_unsupported_percentage_claim_is_rejected() -> None:
    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    body = _VALID_BODY.replace(
        "Would you be open to a short 15-minute call?",
        "This lifts bookings by 40%. Would you be open to a short 15-minute call?",
    )
    problems = validate_sales_draft(_draft(body), brief=brief)
    assert any("unsupported percentage claim" in p and "40%" in p for p in problems)


def test_recorded_number_is_not_flagged() -> None:
    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    allowed = "The site states response times improved by 40%."
    body = _VALID_BODY.replace(
        "Would you be open to a short 15-minute call?",
        "The site states response times improved by 40%. Would you be open to a short call?",
    )
    problems = validate_sales_draft(_draft(body), brief=brief, allowed_text=allowed)
    assert not any("unsupported percentage" in p for p in problems)


# --- structured analysis validation ------------------------------------


def _valid_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "subject": "A quick idea for Glow Med Spa",
        "body": "Short body",
        "observation": "the site asks people to call",
        "problem": "this can mean demand is lost outside hours",
        "capability": "an online booking flow",
        "evidence_keys": ["call_to_book"],
        "principle_keys": ["cognitive_fluency"],
        "unresolved": ["Whether this affects revenue is unknown."],
    }
    payload.update(overrides)
    return payload


def test_valid_analysis_passes() -> None:
    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    analysis = validate_analysis(_valid_payload(), brief=brief)
    assert analysis.subject
    assert analysis.evidence_keys == ("call_to_book",)


def test_fabricated_evidence_reference_is_rejected() -> None:
    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    with pytest.raises(ValueError, match="fabricated evidence"):
        validate_analysis(
            _valid_payload(evidence_keys=["made_up_signal"]), brief=brief
        )


def test_unexpected_field_is_rejected() -> None:
    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    with pytest.raises(ValueError, match="unexpected fields"):
        validate_analysis(_valid_payload(secret_reasoning="..."), brief=brief)


def test_missing_field_is_rejected() -> None:
    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    payload = _valid_payload()
    del payload["unresolved"]
    with pytest.raises(ValueError, match="missing fields"):
        validate_analysis(payload, brief=brief)


def test_wrong_type_is_rejected() -> None:
    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    with pytest.raises(ValueError, match="must be a list"):
        validate_analysis(_valid_payload(evidence_keys="call_to_book"), brief=brief)


def test_unsupported_principle_is_rejected() -> None:
    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    # scarcity is a real catalog entry but was not selected for this brief.
    with pytest.raises(ValueError, match="unsupported principle"):
        validate_analysis(_valid_payload(principle_keys=["scarcity"]), brief=brief)


def test_invented_principle_is_rejected() -> None:
    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    with pytest.raises(ValueError, match="unsupported principle"):
        validate_analysis(_valid_payload(principle_keys=["mind_reading"]), brief=brief)


# --- AI drafter (mocked, no network) -----------------------------------


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict[str, Any]) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> dict[str, Any]:
        return self._payload


class _FakeSession:
    """Records requests and returns a canned, OpenAI-shaped response."""

    def __init__(self, response: _FakeResponse) -> None:
        self._response = response
        self.calls: list[dict[str, Any]] = []

    def post(self, url: str, **kwargs: Any) -> _FakeResponse:
        self.calls.append({"url": url, **kwargs})
        return self._response


def _ai_payload(content: str) -> _FakeResponse:
    return _FakeResponse(200, {"choices": [{"message": {"content": content}}]})


def test_ai_drafter_parses_and_validates_json() -> None:
    import json

    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    body = (
        "Hi Jane, I noticed your site asks clients to call to book. That can mean "
        "enquiries outside opening hours go unanswered. OppleAI provides an online "
        "booking flow for appointment-based businesses. Would a short call be useful?"
    )
    content = json.dumps(_valid_payload(body=body))
    settings = _settings(ai_enabled=True, ai_model="test-model")
    session = _FakeSession(_ai_payload(content))
    draft = SalesDrafter(settings, session=session).draft(brief)
    assert draft.model == "test-model"
    assert draft.analysis.evidence_keys == ("call_to_book",)
    assert session.calls  # it called the endpoint exactly through the transport


def test_ai_drafter_rejects_malformed_json() -> None:
    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    settings = _settings(ai_enabled=True)
    session = _FakeSession(_ai_payload("not json at all"))
    with pytest.raises(ValueError):
        SalesDrafter(settings, session=session).draft(brief)


def test_ai_drafter_rejects_fabricated_evidence() -> None:
    import json

    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    content = json.dumps(_valid_payload(evidence_keys=["ghost_key"]))
    session = _FakeSession(_ai_payload(content))
    with pytest.raises(ValueError, match="fabricated evidence"):
        SalesDrafter(_settings(ai_enabled=True), session=session).draft(brief)


def test_ai_drafter_raises_on_non_200() -> None:
    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    session = _FakeSession(_FakeResponse(500, {}))
    with pytest.raises(ValueError, match="status 500"):
        SalesDrafter(_settings(ai_enabled=True), session=session).draft(brief)


def test_ai_failure_is_not_silently_replaced_by_a_template() -> None:
    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    session = _FakeSession(_ai_payload("{"))
    with pytest.raises(ValueError):
        generate_sales_draft(
            brief,
            _settings(ai_enabled=True),
            drafter=SalesDrafter(_settings(ai_enabled=True), session=session),
        )


def test_disabled_ai_uses_the_offline_template() -> None:
    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    draft = generate_sales_draft(brief, _settings(ai_enabled=False))
    assert draft.model == "template"


def test_ai_enabled_without_key_or_local_endpoint_raises() -> None:
    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    settings = _settings(
        ai_enabled=True,
        ai_base_url="https://api.example.com/v1",
        ai_api_key="",
    )
    with pytest.raises(ValueError, match="API key"):
        SalesDrafter(settings).draft(brief)


def test_ai_drafter_respects_the_shared_call_budget() -> None:
    import json

    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    session = _FakeSession(_ai_payload(json.dumps(_valid_payload())))
    drafter = SalesDrafter(
        _settings(ai_enabled=True, ai_model="test-model"),
        session=session,
        budget=AiCallBudget(0),
    )
    with pytest.raises(ValueError, match="budget"):
        drafter.draft(brief)
    assert session.calls == []  # the budget stops the call before it is made


def test_ai_drafter_does_not_retry_a_transport_error() -> None:
    # A transport/config failure is never retried and never falls back to a
    # cloud endpoint or a template: one call, one controlled error.
    brief = build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    session = _FakeSession(_FakeResponse(500, {}))
    with pytest.raises(ValueError, match="status 500"):
        SalesDrafter(_settings(ai_enabled=True), session=session).draft(brief)
    assert len(session.calls) == 1


def test_local_endpoint_disables_reasoning_and_cloud_does_not() -> None:
    import json

    content = json.dumps(_valid_payload())
    local_session = _FakeSession(_ai_payload(content))
    SalesDrafter(
        _settings(ai_enabled=True, ai_base_url="http://localhost:11434/v1"),
        session=local_session,
    ).draft(
        build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    )
    assert local_session.calls[0]["json"]["reasoning_effort"] == "none"

    cloud_session = _FakeSession(_ai_payload(content))
    SalesDrafter(
        _settings(
            ai_enabled=True,
            ai_base_url="https://api.example.com/v1",
            ai_api_key="test-key",
        ),
        session=cloud_session,
    ).draft(
        build_sales_brief(_business(), (_signal(),), (), [_contact()], lead_score=70)
    )
    assert "reasoning_effort" not in cloud_session.calls[0]["json"]


# --- persistence + approval integrity ----------------------------------


def _campaign(store: OutreachStore):  # noqa: ANN202
    return service.create_campaign(
        store, name="Sales", goal="win clients", offer="booking automation"
    )


def test_sales_drafts_persist_analysis_and_stay_drafts() -> None:
    store, repository = _store_repo()
    business_id = _seed(repository)
    repository.upsert_contact(_contact(business_id=business_id))
    campaign = _campaign(store)

    results = generate_sales_drafts(
        store, repository, _settings(), campaign.id, [business_id]
    )
    assert len(results) == 1
    draft = results[0].draft
    assert draft.status is DraftStatus.DRAFT
    assert draft.analysis  # persisted analysis metadata
    assert draft.analysis["evidence_keys"]
    assert draft.recipient_email == "jane@glow.example"
    assert draft.recipient_source == "contact_discovery"
    # Nothing was approved or sent.
    assert draft.approved_at == ""


def test_regenerating_sales_draft_keeps_approval_semantics() -> None:
    store, repository = _store_repo()
    business_id = _seed(repository)
    repository.upsert_contact(_contact(business_id=business_id))
    campaign = _campaign(store)
    draft = generate_sales_drafts(
        store, repository, _settings(), campaign.id, [business_id]
    )[0].draft

    service.approve_draft(store, _settings(), draft.id)
    assert store.get_draft(draft.id).status is DraftStatus.APPROVED

    # Regenerating resets to DRAFT and clears approval.
    generate_sales_drafts(store, repository, _settings(), campaign.id, [business_id])
    refreshed = store.get_draft(draft.id)
    assert refreshed.status is DraftStatus.DRAFT
    assert refreshed.approved_at == ""


def test_changing_recipient_invalidates_approval() -> None:
    store, repository = _store_repo()
    business_id = _seed(repository)
    repository.upsert_contact(_contact(business_id=business_id))
    campaign = _campaign(store)
    draft = generate_sales_drafts(
        store, repository, _settings(), campaign.id, [business_id]
    )[0].draft
    service.approve_draft(store, _settings(), draft.id)
    assert store.get_draft(draft.id).status is DraftStatus.APPROVED

    service.import_recipient(store, draft.id, "other@glow.example")
    updated = store.get_draft(draft.id)
    assert updated.recipient_email == "other@glow.example"
    assert updated.status is DraftStatus.DRAFT
    assert updated.approved_at == ""


def test_reimporting_the_same_recipient_keeps_approval() -> None:
    store, repository = _store_repo()
    business_id = _seed(repository)
    repository.upsert_contact(_contact(business_id=business_id))
    campaign = _campaign(store)
    draft = generate_sales_drafts(
        store, repository, _settings(), campaign.id, [business_id]
    )[0].draft
    service.approve_draft(store, _settings(), draft.id)

    service.import_recipient(store, draft.id, draft.recipient_email)
    assert store.get_draft(draft.id).status is DraftStatus.APPROVED


def test_editing_sales_draft_invalidates_approval() -> None:
    store, repository = _store_repo()
    business_id = _seed(repository)
    repository.upsert_contact(_contact(business_id=business_id))
    campaign = _campaign(store)
    draft = generate_sales_drafts(
        store, repository, _settings(), campaign.id, [business_id]
    )[0].draft
    service.approve_draft(store, _settings(), draft.id)

    service.edit_draft(
        store, repository, _settings(), draft.id, subject="New", body=draft.body
    )
    refreshed = store.get_draft(draft.id)
    assert refreshed.status is DraftStatus.DRAFT
    assert refreshed.approved_at == ""


def test_sales_generation_skips_ineligible_businesses() -> None:
    store, repository = _store_repo()
    # A business with no score/evidence is not eligible for outreach.
    business, _ = repository.upsert_business(_business())
    assert business.id is not None
    campaign = _campaign(store)
    results = generate_sales_drafts(
        store, repository, _settings(), campaign.id, [business.id]
    )
    assert results == []


def test_sales_draft_approval_does_not_send() -> None:
    store, repository = _store_repo()
    business_id = _seed(repository)
    repository.upsert_contact(_contact(business_id=business_id))
    campaign = _campaign(store)
    draft = generate_sales_drafts(
        store, repository, _settings(), campaign.id, [business_id]
    )[0].draft
    approved = service.approve_draft(store, _settings(), draft.id)
    assert approved.status is DraftStatus.APPROVED
    # Approval is not authorization and never a send.
    assert store.attempts_for_draft(draft.id) == []
