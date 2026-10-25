"""Job handlers — thin wrappers over the existing engine services.

Each handler opens its own engine connection and calls the same functions the
CLI uses (``ingest_discovered``, ``research_business``, ``score_business``,
``analyze_business``). No pipeline logic is reimplemented here.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from app.config.defaults import load_categories, normalize_category
from app.config.settings import Settings
from app.contacts.service import discover_contacts
from app.dashboard.engine import open_engine
from app.dashboard.jobs.runner import JobContext, JobFunc
from app.database.repository import Repository
from app.discovery.base import DiscoveryRequest, ingest_discovered
from app.discovery.registry import get_provider
from app.discovery.selection import resolve_selection
from app.logging_utils import get_logger
from app.opportunities.ai import AiCallBudget
from app.opportunities.analyze import analyze_business
from app.research.service import research_business
from app.scoring.engine import score_business

logger = get_logger(__name__)


def _selected_ids(repository: Repository, params: dict[str, Any]) -> list[int]:
    if str(params.get("scope", "all")) == "ids":
        raw = params.get("business_ids") or []
        return [int(value) for value in raw]
    return [business.id for business in repository.list_businesses() if business.id is not None]


def make_discover_handler(settings: Settings, *, wal: bool = True) -> JobFunc:
    def handler(context: JobContext, params: dict[str, Any]) -> dict[str, Any]:
        categories = load_categories(settings.categories_file or None)
        country = str(params.get("country", "")).strip().upper()
        supported = {
            str(value).strip().upper()
            for value in categories.get("supported_countries", [])
        }
        if country not in supported:
            raise ValueError(
                f"unsupported country {country!r} "
                f"(supported: {', '.join(sorted(supported))})"
            )
        selection = resolve_selection(
            provider=str(params.get("provider", "") or ""),
            fixture=str(params.get("fixture", "") or ""),
            configured_fixture=settings.fixture_file,
        )
        provider_name = selection.provider or settings.discovery_provider
        local_settings = (
            replace(settings, fixture_file=selection.fixture)
            if selection.fixture
            else settings
        )
        provider = get_provider(provider_name, local_settings)
        request = DiscoveryRequest(
            country=country,
            region=str(params.get("region", "")),
            city=str(params.get("city", "")),
            category=normalize_category(str(params.get("category", "")), categories),
            limit=int(params.get("limit", 50) or 50),
        )
        context.message(f"discovering via {provider.name}")
        discovered = provider.discover(request)
        context.set_total(len(discovered))
        created = 0
        with open_engine(settings, wal=wal) as repository:
            for index, item in enumerate(discovered, start=1):
                if context.cancel_requested():
                    context.message("cancelled")
                    break
                _, is_new = ingest_discovered(repository, [item])[0]
                if is_new:
                    created += 1
                context.advance(message=f"{index}/{len(discovered)}")
        return {
            "provider": provider.name,
            "discovered": len(discovered),
            "new": created,
            "existing": len(discovered) - created,
        }

    return handler


def make_research_handler(settings: Settings, *, wal: bool = True) -> JobFunc:
    def handler(context: JobContext, params: dict[str, Any]) -> dict[str, Any]:
        tally: dict[str, int] = {
            "processed": 0,
            "success": 0,
            "failure": 0,
            "no_extractable_text": 0,
            "skipped_no_website": 0,
            "pages": 0,
            "signals": 0,
        }
        with open_engine(settings, wal=wal) as repository:
            ids = _selected_ids(repository, params)
            context.set_total(len(ids))
            for index, business_id in enumerate(ids, start=1):
                if context.cancel_requested():
                    context.message("cancelled")
                    break
                result = research_business(repository, business_id, settings)
                outcome = result.outcome or "failure"
                if outcome in tally:
                    tally[outcome] += 1
                tally["pages"] += result.pages_fetched
                tally["signals"] += result.signals_added
                tally["processed"] += 1
                context.advance(message=f"{index}/{len(ids)}")
        return tally

    return handler


def make_score_handler(settings: Settings, *, wal: bool = True) -> JobFunc:
    def handler(context: JobContext, params: dict[str, Any]) -> dict[str, Any]:
        scored = 0
        with open_engine(settings, wal=wal) as repository:
            ids = _selected_ids(repository, params)
            context.set_total(len(ids))
            for index, business_id in enumerate(ids, start=1):
                if context.cancel_requested():
                    context.message("cancelled")
                    break
                score_business(repository, business_id, settings)
                scored += 1
                context.advance(message=f"{index}/{len(ids)}")
        return {"scored": scored}

    return handler


def make_analyze_handler(settings: Settings, *, wal: bool = True) -> JobFunc:
    def handler(context: JobContext, params: dict[str, Any]) -> dict[str, Any]:
        use_ai = bool(params.get("use_ai", False))
        small = bool(params.get("small", False))
        if use_ai and not settings.ai_enabled:
            raise ValueError(
                "AI analysis is not enabled (set LEAD_AGENT_AI_ENABLED=true)"
            )
        local_settings = (
            replace(settings, ai_model=settings.ai_small_model)
            if use_ai and small
            else settings
        )
        budget = AiCallBudget(settings.ai_max_calls) if use_ai else None
        tally: dict[str, int] = {"analyzed": 0, "rule": 0, "ai": 0, "failed": 0}
        with open_engine(settings, wal=wal) as repository:
            ids = _selected_ids(repository, params)
            context.set_total(len(ids))
            for index, business_id in enumerate(ids, start=1):
                if context.cancel_requested():
                    context.message("cancelled")
                    break
                try:
                    opportunity = analyze_business(
                        repository,
                        business_id,
                        local_settings,
                        use_ai=use_ai,
                        budget=budget,
                    )
                except ValueError as exc:
                    tally["failed"] += 1
                    logger.warning(
                        "dashboard.analyze_failed business_id=%s error=%s",
                        business_id,
                        exc,
                    )
                else:
                    tally["analyzed"] += 1
                    kind = "ai" if str(opportunity.analysis_type) == "ai" else "rule"
                    tally[kind] += 1
                context.advance(message=f"{index}/{len(ids)}")
        return tally

    return handler


def make_contacts_handler(settings: Settings, *, wal: bool = True) -> JobFunc:
    def handler(context: JobContext, params: dict[str, Any]) -> dict[str, Any]:
        force = bool(params.get("force", False))
        tally: dict[str, int] = {
            "processed": 0,
            "ok": 0,
            "fresh": 0,
            "skipped": 0,
            "failure": 0,
            "contacts": 0,
            "emails": 0,
        }
        with open_engine(settings, wal=wal) as repository:
            ids = _selected_ids(repository, params)
            context.set_total(len(ids))
            for index, business_id in enumerate(ids, start=1):
                if context.cancel_requested():
                    context.message("cancelled")
                    break
                try:
                    outcome = discover_contacts(
                        repository, business_id, settings, force=force
                    )
                except Exception as exc:  # noqa: BLE001 - isolate per record
                    tally["failure"] += 1
                    tally["processed"] += 1
                    logger.warning(
                        "dashboard.contacts_failed business_id=%s error=%s",
                        business_id,
                        exc,
                    )
                    context.advance(message=f"{index}/{len(ids)}")
                    continue
                if outcome.skipped:
                    tally["fresh"] += 1
                elif outcome.reason in ("no_website", "no_domain", "not_configured"):
                    tally["skipped"] += 1
                elif outcome.reason == "failure":
                    tally["failure"] += 1
                else:
                    tally["ok"] += 1
                tally["contacts"] += outcome.contacts_stored
                tally["emails"] += outcome.emails_found
                tally["processed"] += 1
                context.advance(message=f"{index}/{len(ids)}")
        return tally

    return handler


def make_handlers(settings: Settings, *, wal: bool = True) -> dict[str, JobFunc]:
    return {
        "discover": make_discover_handler(settings, wal=wal),
        "research": make_research_handler(settings, wal=wal),
        "score": make_score_handler(settings, wal=wal),
        "analyze": make_analyze_handler(settings, wal=wal),
        "contacts": make_contacts_handler(settings, wal=wal),
    }


__all__ = [
    "make_analyze_handler",
    "make_contacts_handler",
    "make_discover_handler",
    "make_handlers",
    "make_research_handler",
    "make_score_handler",
]
