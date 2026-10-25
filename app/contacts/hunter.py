"""Optional external email-discovery provider (Hunter domain search).

Disabled unless explicitly configured: the registry refuses to build this
provider without ``contacts_hunter_api_key`` (env
``LEAD_AGENT_CONTACTS_HUNTER_API_KEY``), and there is no paid fallback —
without a configured provider the service stays on approved public-source
research and reports that an external provider could improve coverage.

Safety properties:

* Fixed HTTPS endpoint, request timeout, bounded retries with backoff on
  429/5xx/timeouts, one small page of results (provider quota friendliness).
* The API key never appears in raised messages or logs (redacted).
* Domain-search suggestions are unconfirmed: they are recorded INFERRED,
  never VERIFIED. VERIFICATION would require the provider's verifier (or
  observed publication), so nothing here can overclaim.
* The response is untrusted data: parsed defensively, never executed.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import requests

from app.config.settings import Settings
from app.contacts.base import ContactDiscoveryResult
from app.contacts.roles import match_role_tier
from app.database.dedup import normalize_domain
from app.models import Business, Confidence, Contact, EmailStatus
from app.outreach.compliance import is_valid_email, normalize_email

logger = logging.getLogger(__name__)

_ENDPOINT = "https://api.hunter.io/v2/domain-search"
_MAX_ATTEMPTS = 3
_BACKOFF_SECONDS = 0.5
_RESULT_LIMIT = 10


class HunterProvider:
    """Hunter domain-search integration (optional, key required)."""

    name = "hunter"

    def __init__(self, settings: Settings, *, session: Any | None = None) -> None:
        self.settings = settings
        self._session = session

    def discover(
        self, business: Business, *, force: bool = False
    ) -> ContactDiscoveryResult:
        del force
        key = self.settings.contacts_hunter_api_key
        if not key:
            return ContactDiscoveryResult(
                provider=self.name,
                reason="not_configured",
                detail=(
                    "hunter provider requires contacts_hunter_api_key "
                    "(LEAD_AGENT_CONTACTS_HUNTER_API_KEY)"
                ),
            )
        domain = normalize_domain(business.domain or business.website)
        if not domain:
            return ContactDiscoveryResult(
                provider=self.name,
                reason="no_domain",
                detail="business has no website domain to search",
            )

        payload, error = self._request(domain, key)
        if payload is None:
            logger.info(
                "contact provider failed provider=%s business=%s reason=%s",
                self.name,
                business.id,
                self._redact(error, key),
            )
            return ContactDiscoveryResult(
                provider=self.name, reason="failure", detail=self._redact(error, key)
            )

        contacts = tuple(self._parse(payload, business))
        return ContactDiscoveryResult(
            provider=self.name, contacts=contacts, reason="ok"
        )

    def _request(self, domain: str, key: str) -> tuple[dict[str, Any] | None, str]:
        session = self._session or requests
        last_error = ""
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            retryable = True
            try:
                response = session.get(
                    _ENDPOINT,
                    params={
                        "domain": domain,
                        "api_key": key,
                        "limit": str(_RESULT_LIMIT),
                    },
                    timeout=self.settings.http_timeout,
                )
            except Exception as exc:  # timeouts, DNS, connection errors
                last_error = self._redact(f"{type(exc).__name__}: {exc}", key)
            else:
                status = int(getattr(response, "status_code", 0) or 0)
                if status == 200:
                    try:
                        data = response.json()
                    except ValueError:
                        return None, "provider returned invalid JSON"
                    if isinstance(data, dict):
                        return data, ""
                    return None, "provider returned unexpected payload"
                last_error = f"HTTP {status}"
                if status in (401, 403):
                    # Credential/quota problems will not fix themselves.
                    return None, f"provider rejected the request ({last_error})"
                if status == 404 or (400 <= status < 500 and status != 429):
                    return None, f"provider rejected the request ({last_error})"
                retryable = status in (429,) or status >= 500
            if retryable and attempt < _MAX_ATTEMPTS:
                time.sleep(_BACKOFF_SECONDS * attempt)
        return None, last_error or "provider request failed"

    def _parse(self, payload: dict[str, Any], business: Business) -> list[Contact]:
        data = payload.get("data")
        records = data.get("data") if isinstance(data, dict) else None
        if not isinstance(records, list):
            return []
        contacts: list[Contact] = []
        for record in records:
            if not isinstance(record, dict):
                continue
            raw_email = str(record.get("email") or "")
            email = normalize_email(raw_email)
            if not is_valid_email(email):
                continue
            first = str(record.get("first_name") or "").strip()
            last = str(record.get("last_name") or "").strip()
            name = f"{first} {last}".strip()
            position = str(record.get("position") or "").strip()
            tier = match_role_tier(position) if position else None
            if tier is None:
                tier = 6
            confidence_score = record.get("confidence")
            source = str(record.get("source") or "")
            evidence = (
                "provider-suggested address (domain search"
                + (
                    f", confidence {int(confidence_score)}%"
                    if isinstance(confidence_score, (int, float))
                    else ""
                )
                + "); not independently verified"
            )
            contacts.append(
                Contact(
                    business_id=business.id or 0,
                    full_name=name,
                    title=position or ("General business contact" if not name else ""),
                    role_tier=tier,
                    company_affiliation=business.name,
                    email=email,
                    email_status=EmailStatus.INFERRED,
                    confidence=Confidence.INFERRED,
                    provider=self.name,
                    source_url=source,
                    evidence=evidence,
                )
            )
        return contacts

    @staticmethod
    def _redact(text: str, key: str) -> str:
        """Never let the API key surface in errors, notes or logs."""
        if key and key in text:
            return text.replace(key, "***")
        return text


__all__ = ["HunterProvider"]
