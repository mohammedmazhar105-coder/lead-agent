"""Registry for contact-discovery providers.

Mirrors :mod:`app.discovery.registry`: known names are explicit, unknown
names raise, and optional external providers refuse to build when they are
not configured (so a misconfigured provider surfaces as a clear error
instead of a silent fallback).
"""

from __future__ import annotations

from app.config.settings import Settings
from app.contacts.base import ContactProvider
from app.contacts.hunter import HunterProvider
from app.contacts.website import WebsiteContactProvider

# "website" is always available (approved public-source research); "hunter"
# is optional and stays disabled unless its API key is configured.
KNOWN_CONTACT_PROVIDERS: tuple[str, ...] = ("website", "hunter")


def known_contact_providers() -> tuple[str, ...]:
    return KNOWN_CONTACT_PROVIDERS


def get_contact_provider(name: str, settings: Settings) -> ContactProvider:
    """Build the provider called ``name``.

    Raises ``ValueError`` for unknown names or for optional providers that
    lack their configuration — never a silent fallback.
    """
    key = (name or "").strip().lower()
    if key == "website":
        return WebsiteContactProvider(settings)
    if key == "hunter":
        if not settings.contacts_hunter_api_key:
            raise ValueError(
                "hunter contact provider requires contacts_hunter_api_key "
                "(env LEAD_AGENT_CONTACTS_HUNTER_API_KEY); it stays disabled "
                "without one"
            )
        return HunterProvider(settings)
    known = ", ".join(KNOWN_CONTACT_PROVIDERS)
    raise ValueError(f"unknown contact provider {name!r} (known: {known})")


__all__ = [
    "KNOWN_CONTACT_PROVIDERS",
    "get_contact_provider",
    "known_contact_providers",
]
