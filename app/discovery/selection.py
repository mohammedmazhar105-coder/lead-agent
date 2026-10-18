"""Shared provider/fixture selection for the discovery entry points.

Both the CLI (``app.cli.main``) and the dashboard
(``app.dashboard.handlers.actions`` and ``app.dashboard.jobs.handlers``) resolve
a discovery provider through :func:`resolve_selection`, so the provider/fixture
contract is identical everywhere:

- an explicit provider is matched case-insensitively and must be known;
- a fixture path with no provider implies the offline ``fixture`` provider;
- an explicit live provider combined with a fixture path is a conflict;
- fixture mode requires a usable, existing file (supplied or configured);
- an omitted provider with no fixture defers to the configured default.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.discovery.registry import known_providers


@dataclass(frozen=True)
class DiscoverySelection:
    """A validated discovery selection.

    ``provider`` is the canonical provider name, or ``""`` to mean "use the
    configured default provider". ``fixture`` is the *explicitly supplied* fixture
    path to forward (``""`` when none was supplied); a configured
    ``LEAD_AGENT_FIXTURE_FILE`` is validated here but stays server-side, so the
    caller never has to echo a server default back into the job params.
    """

    provider: str
    fixture: str


def resolve_selection(
    *,
    provider: str | None,
    fixture: str | None,
    configured_fixture: str | None = None,
) -> DiscoverySelection:
    """Validate and normalize a provider/fixture pair.

    Raises ``ValueError`` with an actionable message for unknown, conflicting or
    unusable input; callers translate that into their own error channel (a CLI
    ``error:`` line with exit code 1, or a dashboard ``400`` response).
    """
    requested = (provider or "").strip().lower()
    fixture_path = (fixture or "").strip()
    configured = (configured_fixture or "").strip()

    if requested:
        if requested not in known_providers():
            raise ValueError(
                f"unknown discovery provider {provider!r}; "
                f"known providers: {', '.join(known_providers())}"
            )
        if requested != "fixture" and fixture_path:
            raise ValueError(
                f"provider {requested!r} cannot be combined with a fixture file; "
                "drop the fixture path or select the 'fixture' provider to run "
                "offline"
            )
        resolved = requested
    elif fixture_path:
        resolved = "fixture"
    else:
        # Defer to the configured default provider (resolved by the caller).
        resolved = ""

    if resolved == "fixture":
        usable = fixture_path or configured
        if not usable:
            raise ValueError(
                "fixture provider requires a fixture file path: choose a "
                "fixture file or configure LEAD_AGENT_FIXTURE_FILE"
            )
        if not Path(usable).is_file():
            raise ValueError(f"fixture file not found: {usable}")

    return DiscoverySelection(provider=resolved, fixture=fixture_path)


__all__ = ["DiscoverySelection", "resolve_selection"]
