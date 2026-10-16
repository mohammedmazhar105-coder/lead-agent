"""Unit tests for outreach eligibility, drafting, providers and compliance."""

from __future__ import annotations

import ssl

from app.config.defaults import load_outreach
from app.config.settings import Settings
from app.models import Business, Confidence, LeadScore, Signal, SignalCategory
from app.outreach import providers as providers_module
from app.outreach.compliance import (
    append_footer,
    build_unsubscribe_url,
    check_compliance,
    is_valid_email,
    normalize_email,
    render_footer,
)
from app.outreach.drafting import (
    DraftContent,
    EmailDrafter,
    render_template_draft,
    validate_draft,
)
from app.outreach.eligibility import assess_prospect, find_weaknesses
from app.outreach.models import (
    Campaign,
    CampaignStatus,
    EligibilityStatus,
    ProspectAssessment,
)
from app.outreach.providers import (
    FakeEmailProvider,
    OutgoingMessage,
    SmtpEmailProvider,
    build_provider,
)


def _signal(key: str, confidence: Confidence = Confidence.VERIFIED) -> Signal:
    return Signal(
        category=SignalCategory.OPERATIONAL,
        key=key,
        value="yes",
        evidence=f"{key} observed on the website",
        confidence=confidence,
        source_url="https://acme.example",
        source_type="website",
    )


def _business(website: str = "https://acme.example") -> Business:
    return Business(id=1, name="Acme Spa", website=website, category="med spa")


# --- eligibility -----------------------------------------------------------


def test_weakness_from_operational_signal_is_verified():
    business = _business()
    weaknesses = find_weaknesses(business, [_signal("call_to_book")])
    assert len(weaknesses) == 1
    assert weaknesses[0].key == "call_to_book"
    assert weaknesses[0].confidence is Confidence.VERIFIED


def test_eligible_when_weakness_evidence_exists():
    assessment = assess_prospect(_business(), LeadScore(total=50), [_signal("call_to_book")])
    assert assessment.eligible is True
    assert assessment.status is EligibilityStatus.ELIGIBLE
    assert assessment.confidence is Confidence.VERIFIED


def test_missing_website_is_inferred_weakness_and_eligible():
    assessment = assess_prospect(_business(website=""), None, [])
    assert assessment.eligible is True
    assert any(w.key == "no_website" for w in assessment.weaknesses)


def test_ineligible_when_signals_exist_but_no_weakness():
    signals = [_signal("online_booking"), _signal("hours_detail")]
    assessment = assess_prospect(_business(), LeadScore(total=40), signals)
    assert assessment.status is EligibilityStatus.INELIGIBLE
    assert not assessment.eligible


def test_unknown_when_no_evidence_gathered():
    assessment = assess_prospect(_business(), None, [])
    assert assessment.status is EligibilityStatus.UNKNOWN


def test_ineligible_when_score_below_minimum():
    config = load_outreach()
    config["eligibility"]["min_total_score"] = 90
    assessment = assess_prospect(
        _business(), LeadScore(total=10), [_signal("call_to_book")], config=config
    )
    assert assessment.status is EligibilityStatus.INELIGIBLE


# --- drafting --------------------------------------------------------------


def _campaign() -> Campaign:
    return Campaign(
        id=1,
        name="Spring",
        goal="book more appointments",
        offer="online booking automation",
        sender_name="Alex",
        status=CampaignStatus.ACTIVE,
    )


def test_template_draft_references_business_and_weakness():
    business = _business()
    assessment = assess_prospect(business, LeadScore(total=50), [_signal("call_to_book")])
    content = render_template_draft(business, assessment, _campaign())
    assert "Acme Spa" in content.subject
    assert "Phone-only booking" in content.body
    assert content.model == "template"


def test_validate_draft_flags_banned_phrase():
    business = _business()
    assessment = assess_prospect(business, LeadScore(total=50), [_signal("call_to_book")])
    content = DraftContent(
        subject="Guaranteed results for you today and every day",
        body=(
            "We offer guaranteed results with no risk-free downside at all, "
            "and we would love to talk more about your booking process soon."
        ),
        model="xm",
        confidence=Confidence.INFERRED,
    )
    result = validate_draft(
        content, business=business, assessment=assessment, campaign=_campaign()
    )
    assert any("banned phrase" in problem for problem in result.problems)
    assert not result.ok


def test_validate_draft_flags_placeholder_and_empty_subject():
    business = _business()
    assessment = assess_prospect(business, LeadScore(total=50), [_signal("call_to_book")])
    content = DraftContent(
        subject="",
        body="Hello {{name}}, " + ("x" * 200),
        model="xm",
        confidence=Confidence.INFERRED,
    )
    result = validate_draft(
        content, business=business, assessment=assessment, campaign=_campaign()
    )
    assert any("Subject is empty" in p for p in result.problems)
    assert any("placeholder" in p for p in result.problems)


def test_validate_draft_flags_unsupported_numeric_claim():
    business = _business()
    assessment = assess_prospect(business, LeadScore(total=50), [_signal("call_to_book")])
    content = DraftContent(
        subject="An idea for Acme Spa",
        body=(
            "Businesses like yours lose 37% of bookings to missed calls, which is "
            "significant. Would a short call this week make sense to explore?"
        ),
        model="xm",
        confidence=Confidence.INFERRED,
    )
    result = validate_draft(
        content, business=business, assessment=assessment, campaign=_campaign()
    )
    assert result.ungrounded
    assert any("37%" in claim for claim in result.ungrounded)


# --- providers -------------------------------------------------------------


def test_fake_provider_records_without_network():
    provider = FakeEmailProvider()
    result = provider.send(
        OutgoingMessage(
            sender_email="founder@oppleai.com",
            to_email="owner@acme.example",
            subject="Hi",
            body="Body",
        )
    )
    assert result.status.value == "SENT"
    assert len(provider.sent) == 1
    assert provider.sent[0].to_email == "owner@acme.example"


def test_smtp_provider_requires_host():
    try:
        SmtpEmailProvider(host="")
    except ValueError as exc:
        assert "SMTP host" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected ValueError")


def test_build_provider_defaults_to_fake_and_honours_smtp():
    assert isinstance(build_provider(Settings()), FakeEmailProvider)
    configured = Settings(
        outreach_provider="smtp", outreach_smtp_host="smtp.example.com"
    )
    assert isinstance(build_provider(configured), SmtpEmailProvider)


# --- compliance ------------------------------------------------------------


def test_normalize_and_validate_email():
    assert normalize_email("  Owner@Acme.Example ") == "owner@acme.example"
    assert is_valid_email("owner@acme.example")
    assert not is_valid_email("not-an-email")


def test_unsubscribe_url_and_footer_and_compliance():
    url = build_unsubscribe_url(
        "https://oppleai.com/u", "owner@acme.example", draft_id=1, secret="test-secret"
    )
    assert url.startswith("https://oppleai.com/u/")
    assert "mailto:" not in url
    footer = render_footer(
        sender_name="Alex",
        sender_email="founder@oppleai.com",
        physical_address="1 Test St, Austin, TX",
        unsubscribe_url=url,
    )
    body = append_footer("Hello there, quick question about your bookings.", footer)
    assert url in body
    assert "1 Test St" in body
    # Idempotent: appending again does not duplicate the footer.
    assert body == append_footer(body, footer)

    problems = check_compliance(
        subject="Hi",
        body=body,
        sender_email="founder@oppleai.com",
        physical_address="1 Test St, Austin, TX",
        unsubscribe_url=url,
    )
    assert problems == []


def test_compliance_blocks_missing_unsubscribe_and_address():
    problems = check_compliance(
        subject="Hi",
        body="Just a note with no opt-out link.",
        sender_email="founder@oppleai.com",
        physical_address="",
        unsubscribe_url="https://oppleai.com/u/token",
    )
    assert any("physical postal address" in p for p in problems)
    assert any("unsubscribe link is missing" in p for p in problems)


def test_template_fallback_without_weaknesses():
    business = _business()
    assessment = ProspectAssessment(
        business_id=1, status=EligibilityStatus.UNKNOWN, eligible=False,
        weaknesses=(), confidence=Confidence.UNKNOWN,
    )
    content = render_template_draft(business, assessment, _campaign())
    assert "wanted to reach out" in content.body


# --- AI drafter (offline stub) ---------------------------------------------


class _FakeResponse:
    def __init__(self, status_code: int, payload: object) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> object:
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class _FakeSession:
    def __init__(self, response=None, exc=None) -> None:
        self.response = response
        self.exc = exc
        self.calls: list[tuple[str, dict]] = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.exc is not None:
            raise self.exc
        return self.response


def _ai_settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "ai_enabled": True,
        "ai_base_url": "http://localhost:11434/v1",
        "ai_model": "llama3.2",
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def _assessment() -> ProspectAssessment:
    return assess_prospect(_business(), LeadScore(total=50), [_signal("call_to_book")])


def test_email_drafter_requires_ai_enabled():
    drafter = EmailDrafter(Settings(ai_enabled=False))
    try:
        drafter.draft(_business(), _assessment(), _campaign(), [])
    except ValueError as exc:
        assert "not enabled" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected ValueError")


def test_email_drafter_requires_key_for_remote_endpoint():
    settings = _ai_settings(ai_base_url="https://api.openai.com/v1", ai_api_key="")
    drafter = EmailDrafter(settings)
    try:
        drafter.draft(_business(), _assessment(), _campaign(), [])
    except ValueError as exc:
        assert "API key" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected ValueError")


def test_email_drafter_success_with_local_endpoint():
    payload = {
        "choices": [
            {"message": {"content": '{"subject": "Hi Acme", "body": "A short note."}'}}
        ]
    }
    session = _FakeSession(response=_FakeResponse(200, payload))
    drafter = EmailDrafter(_ai_settings(), session=session)
    content = drafter.draft(_business(), _assessment(), _campaign(), [_signal("call_to_book")])
    assert content.subject == "Hi Acme"
    assert content.body == "A short note."
    assert content.model == "llama3.2"
    assert content.confidence is Confidence.INFERRED
    # Local endpoints must not send an Authorization header.
    assert "Authorization" not in session.calls[0][1]["headers"]
    assert session.calls[0][0].endswith("/chat/completions")


def test_email_drafter_fails_on_non_200():
    session = _FakeSession(response=_FakeResponse(500, {}))
    drafter = EmailDrafter(_ai_settings(), session=session)
    try:
        drafter.draft(_business(), _assessment(), _campaign(), [])
    except ValueError as exc:
        assert "status 500" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected ValueError")


def test_email_drafter_fails_on_malformed_and_missing_fields():
    malformed = _FakeSession(response=_FakeResponse(200, {"choices": []}))
    try:
        EmailDrafter(_ai_settings(), session=malformed).draft(
            _business(), _assessment(), _campaign(), []
        )
    except ValueError as exc:
        assert "malformed" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected ValueError")

    missing = _FakeSession(
        response=_FakeResponse(200, {"choices": [{"message": {"content": "{}"}}]})
    )
    try:
        EmailDrafter(_ai_settings(), session=missing).draft(
            _business(), _assessment(), _campaign(), []
        )
    except ValueError as exc:
        assert "subject or body" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected ValueError")


def test_email_drafter_wraps_transport_errors():
    session = _FakeSession(exc=RuntimeError("connection refused"))
    drafter = EmailDrafter(_ai_settings(), session=session)
    try:
        drafter.draft(_business(), _assessment(), _campaign(), [])
    except ValueError as exc:
        assert "request failed" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected ValueError")


def test_validate_draft_flags_length_problems():
    business = _business()
    assessment = _assessment()
    too_short = DraftContent(
        subject="Hi", body="Too short.", model="x", confidence=Confidence.INFERRED
    )
    result = validate_draft(
        too_short, business=business, assessment=assessment, campaign=_campaign()
    )
    assert any("shorter than" in p for p in result.problems)

    too_long = DraftContent(
        subject="Hi", body="x" * 4000, model="x", confidence=Confidence.INFERRED
    )
    result2 = validate_draft(
        too_long, business=business, assessment=assessment, campaign=_campaign()
    )
    assert any("exceeds" in p for p in result2.problems)


# --- SMTP provider (offline stub) ------------------------------------------


class _StubSMTP:
    def __init__(self, host: str, port: int, timeout: int | None = None) -> None:
        self.host = host
        self.port = port
        self.started = False
        self.tls_context: ssl.SSLContext | None = None
        self.login_args: tuple[str, str] | None = None
        self.message = None

    def __enter__(self) -> _StubSMTP:
        return self

    def __exit__(self, *args: object) -> bool:
        return False

    def starttls(self, *, context: ssl.SSLContext | None = None) -> None:
        self.started = True
        self.tls_context = context

    def login(self, username: str, password: str) -> None:
        self.login_args = (username, password)

    def send_message(self, message: object) -> None:
        self.message = message


def test_smtp_provider_sends_with_tls_and_login(monkeypatch):
    created: list[_StubSMTP] = []

    def factory(host, port, timeout=None):
        instance = _StubSMTP(host, port, timeout)
        created.append(instance)
        return instance

    monkeypatch.setattr(providers_module.smtplib, "SMTP", factory)
    provider = SmtpEmailProvider(
        host="smtp.example.com", port=587, username="user", password="secret", use_tls=True
    )
    result = provider.send(
        OutgoingMessage(
            sender_email="founder@oppleai.com",
            sender_name="Alex",
            to_email="owner@acme.example",
            subject="Hi",
            body="Body text",
        )
    )
    assert result.status.value == "SENT"
    assert result.message_id.startswith("<")
    server = created[0]
    assert server.started is True
    # STARTTLS must verify the server certificate and hostname; the stdlib
    # default context would silently disable both checks.
    assert server.tls_context is not None
    assert server.tls_context.verify_mode == ssl.CERT_REQUIRED
    assert server.tls_context.check_hostname is True
    assert server.login_args == ("user", "secret")
    assert server.message["To"] == "owner@acme.example"
    assert "secret" not in result.error


def test_smtp_provider_reports_failure_without_leaking_body(monkeypatch):
    def factory(host, port, timeout=None):
        raise OSError("connection refused")

    monkeypatch.setattr(providers_module.smtplib, "SMTP", factory)
    provider = SmtpEmailProvider(host="smtp.example.com")
    result = provider.send(
        OutgoingMessage(
            sender_email="founder@oppleai.com",
            to_email="owner@acme.example",
            subject="Hi",
            body="SECRET BODY TEXT",
        )
    )
    assert result.status.value == "FAILED"
    assert "SECRET BODY TEXT" not in result.error
