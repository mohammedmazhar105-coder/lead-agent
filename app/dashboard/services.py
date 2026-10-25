"""View-model assembly for the dashboard API (built on the engine)."""

from __future__ import annotations

import math
import platform
from pathlib import Path
from typing import Any

from app.config.settings import Settings
from app.contacts import summarize_contacts
from app.dashboard import __version__
from app.dashboard.config import DashboardSettings
from app.dashboard.jobs.store import JobStore
from app.dashboard.queries import (
    category_distribution,
    classification_distribution,
    country_distribution,
    counts,
    list_businesses,
    research_by_outcome,
    signals_by_confidence,
)
from app.database.repository import Repository
from app.discovery.registry import known_providers
from app.models import AnalysisType
from app.opportunities.ai import is_local_endpoint
from app.profile import build_business_profile

_CLASSIFICATION_ORDER = ["HOT", "WARM", "POSSIBLE", "LOW PRIORITY"]


def overview(repository: Repository, job_store: JobStore, settings: Settings) -> dict[str, Any]:
    connection = repository.connection
    by_class = {
        row["classification"]: row["count"]
        for row in classification_distribution(connection)
    }
    classification = [
        {"classification": name, "count": int(by_class.get(name, 0))}
        for name in _CLASSIFICATION_ORDER
    ]
    return {
        "counts": counts(connection),
        "classification": classification,
        "categories": category_distribution(connection),
        "countries": country_distribution(connection),
        "signals_by_confidence": signals_by_confidence(connection),
        "research_by_outcome": research_by_outcome(connection),
        "recent_jobs": job_store.list(limit=8),
        "ai_enabled": settings.ai_enabled,
    }


def business_list(repository: Repository, params: dict[str, Any]) -> dict[str, Any]:
    page = max(1, int(params.get("page", 1) or 1))
    page_size = max(1, min(200, int(params.get("page_size", 50) or 50)))
    items, total = list_businesses(
        repository.connection,
        q=str(params.get("q", "")),
        classification=str(params.get("classification", "")),
        country=str(params.get("country", "")),
        category=str(params.get("category", "")),
        has_website=str(params.get("has_website", "")),
        scored=str(params.get("scored", "")),
        sort=str(params.get("sort", "") or "id"),
        page=page,
        page_size=page_size,
    )
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": max(1, math.ceil(total / page_size)),
    }


def business_detail(
    repository: Repository,
    business_id: int,
    *,
    freshness_seconds: int | None = None,
) -> dict[str, Any] | None:
    business = repository.get_business(business_id)
    if business is None:
        return None
    score = repository.latest_score(business_id)
    rule_analysis = repository.opportunity_for(business_id, AnalysisType.RULE)
    ai_analysis = repository.opportunity_for(business_id, AnalysisType.AI)
    contacts = repository.contacts_for(business_id)
    contact_run = repository.latest_contact_run(business_id)
    if freshness_seconds is None:
        freshness_seconds = Settings().contacts_freshness_seconds
    return {
        "business": business,
        "score": score,
        "score_stale": repository.is_score_stale(business_id),
        "signals": repository.signals_for(business_id),
        "locations": repository.locations_for(business_id),
        "sources": repository.sources_for(business_id),
        "research": repository.research_outcomes_for(business_id),
        "analysis": {"rule": rule_analysis, "ai": ai_analysis},
        # Evidence-classified profile (VERIFIED/INFERRED/UNKNOWN + gaps).
        "profile": build_business_profile(repository, business_id),
        # Decision-maker/email discovery: contacts plus the display status
        # (Found / Inferred / Not Found / Needs Review / Pending + stale).
        "contacts": contacts,
        "contact_summary": summarize_contacts(
            contacts, contact_run, freshness_seconds=freshness_seconds
        ),
    }


def health(
    repository: Repository,
    settings: Settings,
    dashboard_settings: DashboardSettings,
    job_store: JobStore,
) -> dict[str, Any]:
    counts_data = counts(repository.connection)
    db_path = Path(settings.db_path)
    return {
        "status": "ok",
        "version": __version__,
        "python": platform.python_version(),
        "engine": {
            "db_path": str(db_path),
            "db_exists": db_path.is_file(),
            "counts": counts_data,
        },
        "jobs": {
            "db_path": str(dashboard_settings.jobs_db_path),
            "recent": [
                {
                    "id": job.id,
                    "type": job.type,
                    "status": str(job.status),
                    "done": job.done,
                    "total": job.total,
                }
                for job in job_store.list(limit=5)
            ],
        },
        "fetch_policy": {
            "respect_robots": settings.respect_robots,
            "request_delay_seconds": settings.request_delay_seconds,
            "max_pages_per_site": settings.max_pages_per_site,
            "user_agent": settings.user_agent,
        },
        "ai": {
            "enabled": settings.ai_enabled,
            "base_url": settings.ai_base_url,
            # Local/free-only is the project invariant. Surface whether the
            # configured endpoint is local so an operator can spot drift.
            "local_endpoint": is_local_endpoint(settings.ai_base_url),
            "model": settings.ai_model,
            "small_model": settings.ai_small_model,
            "max_calls": settings.ai_max_calls,
        },
        "discovery": {"providers": known_providers()},
        "engine_settings": {
            "cache_dir": settings.cache_dir,
            "export_dir": settings.export_dir,
            "discovery_provider": settings.discovery_provider,
        },
    }


def probe_ai(settings: Settings) -> dict[str, Any]:
    """Best-effort reachability check for the configured AI endpoint.

    Never raises: a missing/unreachable local model is reported as data so the
    dashboard can show a status badge rather than an error page.
    """
    info: dict[str, Any] = {
        "enabled": settings.ai_enabled,
        "base_url": settings.ai_base_url,
        "local_endpoint": is_local_endpoint(settings.ai_base_url),
        "model": settings.ai_model,
        "small_model": settings.ai_small_model,
        "reachable": False,
        "models": [],
        "detail": "",
    }
    if not settings.ai_enabled:
        info["detail"] = "AI is disabled (set LEAD_AGENT_AI_ENABLED=true)"
        return info
    try:
        import requests

        response = requests.get(
            f"{settings.ai_base_url.rstrip('/')}/models", timeout=3
        )
    except Exception as exc:  # noqa: BLE001 - report, never propagate
        info["detail"] = str(exc)[:200]
        return info
    if response.status_code != 200:
        info["detail"] = f"HTTP {response.status_code}"
        return info
    info["reachable"] = True
    try:
        payload = response.json()
        data = payload.get("data", []) if isinstance(payload, dict) else []
        info["models"] = [
            str(item.get("id", "")) for item in data if isinstance(item, dict)
        ][:50]
    except ValueError:
        info["detail"] = "reachable but returned non-JSON"
    return info


__all__ = ["business_detail", "business_list", "health", "overview", "probe_ai"]
