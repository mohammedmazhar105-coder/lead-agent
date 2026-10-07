"""Discovery provider registry (replaceable backends, no hard-coding)."""

from __future__ import annotations

from app.config.settings import Settings
from app.discovery.base import DiscoveryProvider
from app.discovery.fixture import FixtureProvider
from app.discovery.overpass import OverpassProvider

_REGISTRY = ("overpass", "fixture")


def known_providers() -> list[str]:
    return list(_REGISTRY)


def get_provider(name: str, settings: Settings | None = None) -> DiscoveryProvider:
    """Instantiate a discovery provider by name."""
    settings = settings or Settings.from_env(env={})
    key = (name or "").strip().lower()
    if key == "overpass":
        return OverpassProvider(settings)
    if key == "fixture":
        return FixtureProvider(settings.fixture_file)
    raise ValueError(
        f"unknown discovery provider {name!r}; "
        f"known providers: {', '.join(known_providers())}"
    )


__all__ = ["get_provider", "known_providers"]
