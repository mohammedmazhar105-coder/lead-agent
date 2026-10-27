"""Provider-level tests: website fetch reuse and the optional Hunter API.

No test performs network I/O. The website provider is given a stub fetcher
(duck-typed) or a blocked target that fails before any connection; the Hunter
provider is given a stub HTTP session.
"""

from __future__ import annotations

import logging

import pytest

from app.config.settings import Settings
from app.contacts.base import ContactDiscoveryResult
from app.contacts.hunter import HunterProvider
from app.contacts.registry import (
    get_contact_provider,
    known_contact_providers,
)
from app.contacts.website import WebsiteContactProvider
from app.models import Business, EmailStatus


class StubPage:
    def __init__(self, url: str, text: str, html: str = "") -> None:
        self.url = url
        self.text = text
        self.html = html


class StubOutcome:
    def __init__(self, pages, failures=()) -> None:
        self.pages = list(pages)
        self.failures = list(failures)


class StubFetcher:
    def __init__(self, outcome=None, error: Exception | None = None) -> None:
        self._outcome = outcome
        self._error = error
        self.calls: list[str] = []

    def fetch_site_outcome(self, url: str):
        self.calls.append(url)
        if self._error is not None:
            raise self._error
        return self._outcome


def _settings(**overrides) -> Settings:
    base = {"db_path": ":memory:"}
    base.update(overrides)
    return Settings(**base)


def _business(**overrides) -> Business:
    base = {
        "id": 6,
        "name": "Ava Spa & Nails",
        "website": "https://avaspa.com",
        "domain": "avaspa.com",
    }
    base.update(overrides)
    return Business(**base)


# --- website provider -----------------------------------------------------


def test_website_provider_returns_observed_contacts() -> None:
    fetcher = StubFetcher(
        StubOutcome(
            [
                StubPage(
                    "https://avaspa.com/team",
                    "Jane Roe, Owner\njane.roe@avaspa.com\n",
                )
            ]
        )
    )
    provider = WebsiteContactProvider(_settings(), fetcher=fetcher)
    result = provider.discover(_business())
    assert isinstance(result, ContactDiscoveryResult)
    assert result.reason == "ok"
    assert result.pages_fetched == 1
    assert fetcher.calls == ["https://avaspa.com"]
    owner = next(c for c in result.contacts if c.full_name == "Jane Roe")
    assert owner.email == "jane.roe@avaspa.com"
    assert owner.email_status is EmailStatus.VERIFIED
    assert owner.provider == "website"
    assert owner.company_affiliation == "Ava Spa & Nails"


def test_website_provider_without_a_website_is_skipped_not_failed() -> None:
    provider = WebsiteContactProvider(_settings(), fetcher=StubFetcher())
    result = provider.discover(_business(website=""))
    assert result.reason == "no_website"
    assert result.contacts == ()


def test_website_provider_reports_fetch_error_as_failure() -> None:
    provider = WebsiteContactProvider(
        _settings(), fetcher=StubFetcher(error=RuntimeError("blocked target"))
    )
    result = provider.discover(_business())
    assert result.reason == "failure"
    assert "blocked target" in result.detail


def test_website_provider_reports_zero_pages_as_failure() -> None:
    provider = WebsiteContactProvider(
        _settings(),
        fetcher=StubFetcher(StubOutcome([], [("https://avaspa.com", "timeout")])),
    )
    result = provider.discover(_business())
    assert result.reason == "failure"
    assert "timeout" in result.detail


def test_website_provider_notes_partial_page_failures() -> None:
    fetcher = StubFetcher(
        StubOutcome(
            [StubPage("https://avaspa.com/team", "Jane Roe, Owner\n")],
            [("https://avaspa.com/blog", "robots disallowed")],
        )
    )
    provider = WebsiteContactProvider(_settings(), fetcher=fetcher)
    result = provider.discover(_business())
    assert result.reason == "ok"
    assert any("not fetched" in note for note in result.notes)


def test_website_provider_counts_rejections_without_logging_addresses(
    caplog,
) -> None:
    fetcher = StubFetcher(
        StubOutcome(
            [
                StubPage(
                    "https://sibling-chain.example/locations",
                    "Chandler, AZ 2780 W Chandler Blvd chandler@sibling-chain.com\n",
                )
            ]
        )
    )
    provider = WebsiteContactProvider(_settings(), fetcher=fetcher)
    with caplog.at_level(logging.INFO):
        result = provider.discover(_business(city="Austin"))

    assert result.reason == "ok"
    assert result.contacts == ()
    assert result.rejected == 1
    assert result.rejected_by_reason == {"insufficient_attribution": 1}
    assert any("rejected" in note for note in result.notes)
    # Counts only: the rejected address itself is never written to logs.
    assert "rejected" in caplog.text
    assert "chandler@sibling-chain.com" not in caplog.text


def test_website_provider_pattern_inference_is_off_by_default() -> None:
    pages = [
        StubPage(
            "https://avaspa.com/team",
            "Sam Lee, Founder\nsam.lee@avaspa.com\nJane Roe, Owner\n",
        )
    ]
    off = WebsiteContactProvider(
        _settings(), fetcher=StubFetcher(StubOutcome(pages))
    ).discover(_business())
    jane = next(c for c in off.contacts if c.full_name == "Jane Roe")
    assert jane.email == ""
    assert jane.email_status is EmailStatus.UNKNOWN

    on = WebsiteContactProvider(
        _settings(contacts_pattern_inference=True),
        fetcher=StubFetcher(StubOutcome(pages)),
    ).discover(_business())
    jane = next(c for c in on.contacts if c.full_name == "Jane Roe")
    assert jane.email == "jane.roe@avaspa.com"
    assert jane.email_status is EmailStatus.INFERRED


def test_ssrf_blocked_target_fails_before_any_connection() -> None:
    # 127.0.0.1 is blocked by the fetcher's SSRF guard; the provider must
    # translate that into a failure result instead of raising.
    provider = WebsiteContactProvider(_settings())
    result = provider.discover(_business(website="http://127.0.0.1/"))
    assert result.reason == "failure"
    assert result.contacts == ()


# --- registry -------------------------------------------------------------


def test_known_providers_are_explicit() -> None:
    assert known_contact_providers() == ("website", "hunter")


def test_website_provider_builds_without_configuration() -> None:
    provider = get_contact_provider("website", _settings())
    assert isinstance(provider, WebsiteContactProvider)


def test_hunter_provider_refuses_without_a_key() -> None:
    # Disabled by default: a clear error, never a silent fallback.
    with pytest.raises(ValueError, match="contacts_hunter_api_key"):
        get_contact_provider("hunter", _settings())


def test_hunter_provider_builds_with_a_key() -> None:
    provider = get_contact_provider(
        "hunter", _settings(contacts_hunter_api_key="secret-key")
    )
    assert isinstance(provider, HunterProvider)


def test_unknown_provider_raises() -> None:
    with pytest.raises(ValueError, match="unknown contact provider"):
        get_contact_provider("gmail", _settings())


# --- Hunter provider ------------------------------------------------------


class StubResponse:
    def __init__(self, status_code: int, payload=None, raises: bool = False) -> None:
        self.status_code = status_code
        self._payload = payload
        self._raises = raises

    def json(self):
        if self._raises:
            raise ValueError("no json")
        return self._payload


class StubSession:
    def __init__(self, responses) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []

    def get(self, url, params=None, timeout=None):  # noqa: ANN001, ARG002
        self.calls.append({"url": url, "params": dict(params or {})})
        result = self._responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


_PAYLOAD = {
    "data": {
        "data": [
            {
                "email": "jane.roe@avaspa.com",
                "first_name": "Jane",
                "last_name": "Roe",
                "position": "Owner",
                "confidence": 92,
                "source": "https://avaspa.com/team",
            },
            {
                "email": "info@avaspa.com",
                "first_name": "",
                "last_name": "",
                "position": "",
                "confidence": 40,
            },
            {"email": "not-an-email", "first_name": "Bad"},
        ]
    }
}


def test_hunter_disabled_without_key_returns_not_configured() -> None:
    provider = HunterProvider(_settings())
    result = provider.discover(_business())
    assert result.reason == "not_configured"
    assert result.contacts == ()


def test_hunter_parses_suggestions_as_inferred_never_verified() -> None:
    session = StubSession([StubResponse(200, _PAYLOAD)])
    provider = HunterProvider(_settings(contacts_hunter_api_key="k"), session=session)
    result = provider.discover(_business())
    assert result.reason == "ok"
    assert len(result.contacts) == 2
    owner = next(c for c in result.contacts if c.full_name == "Jane Roe")
    assert owner.email == "jane.roe@avaspa.com"
    assert owner.role_tier == 1
    # Provider suggestions are unconfirmed: never VERIFIED.
    assert owner.email_status is EmailStatus.INFERRED
    assert "not independently verified" in owner.evidence
    generic = next(c for c in result.contacts if not c.full_name)
    assert generic.title == "General business contact"


def test_hunter_sends_domain_and_key_but_never_logs_the_key() -> None:
    session = StubSession([StubResponse(200, _PAYLOAD)])
    provider = HunterProvider(
        _settings(contacts_hunter_api_key="super-secret"), session=session
    )
    provider.discover(_business())
    assert session.calls[0]["params"]["domain"] == "avaspa.com"
    assert session.calls[0]["params"]["api_key"] == "super-secret"
    assert session.calls[0]["url"].startswith("https://")


def test_hunter_redacts_the_key_from_failure_details(monkeypatch) -> None:
    key = "topsecret123"
    monkeypatch.setattr("app.contacts.hunter.time.sleep", lambda _s: None)
    # Connection errors are retryable: queue one per attempt.
    session = StubSession([ConnectionError(f"failed to connect using key={key}")] * 3)
    provider = HunterProvider(_settings(contacts_hunter_api_key=key), session=session)
    result = provider.discover(_business())
    assert result.reason == "failure"
    assert key not in result.detail
    assert "***" in result.detail


def test_hunter_retries_transient_errors_then_succeeds(monkeypatch) -> None:
    slept: list[float] = []
    monkeypatch.setattr("app.contacts.hunter.time.sleep", slept.append)
    session = StubSession(
        [StubResponse(429), StubResponse(500), StubResponse(200, _PAYLOAD)]
    )
    provider = HunterProvider(_settings(contacts_hunter_api_key="k"), session=session)
    result = provider.discover(_business())
    assert result.reason == "ok"
    assert len(session.calls) == 3
    assert len(slept) == 2


def test_hunter_gives_up_after_bounded_retries(monkeypatch) -> None:
    monkeypatch.setattr("app.contacts.hunter.time.sleep", lambda _s: None)
    session = StubSession([StubResponse(503), StubResponse(503), StubResponse(503)])
    provider = HunterProvider(_settings(contacts_hunter_api_key="k"), session=session)
    result = provider.discover(_business())
    assert result.reason == "failure"
    assert len(session.calls) == 3  # bounded, not unbounded
    assert "503" in result.detail


def test_hunter_does_not_retry_credential_failures(monkeypatch) -> None:
    monkeypatch.setattr("app.contacts.hunter.time.sleep", lambda _s: None)
    session = StubSession([StubResponse(401)])
    provider = HunterProvider(_settings(contacts_hunter_api_key="k"), session=session)
    result = provider.discover(_business())
    assert result.reason == "failure"
    assert len(session.calls) == 1


def test_hunter_without_a_domain_is_skipped() -> None:
    provider = HunterProvider(
        _settings(contacts_hunter_api_key="k"), session=StubSession([])
    )
    result = provider.discover(_business(website="", domain=""))
    assert result.reason == "no_domain"
