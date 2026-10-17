"""Mutating endpoints: discovery, research, score, analyze, export.

Long-running operations are submitted to the job runner (202 + job id); the
single-business score/rule-analyze paths run synchronously because they are
fast. Every write endpoint requires a CSRF token (see ``DashboardApp.guard``).
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.dashboard.http import Request, Response
from app.dashboard.router import Handler
from app.discovery.registry import known_providers
from app.exporters.csv_exporter import export_csv
from app.exporters.json_exporter import export_json
from app.exporters.leads import build_lead_rows
from app.opportunities.analyze import analyze_business
from app.scoring.engine import score_business

if TYPE_CHECKING:
    from app.dashboard.app import DashboardApp
    from app.dashboard.router import Router


def _json_object(request: Request) -> dict[str, Any] | Response:
    try:
        payload = request.json()
    except ValueError:
        return Response.error(400, "invalid JSON body")
    if not isinstance(payload, dict):
        return Response.error(400, "request body must be a JSON object")
    return payload


def _int_ids(raw: Any) -> list[int]:
    if not isinstance(raw, list):
        return []
    ids: list[int] = []
    for item in raw:
        try:
            ids.append(int(item))
        except (TypeError, ValueError):
            continue
    return ids


def _selection(payload: dict[str, Any]) -> dict[str, Any] | Response:
    """Normalize an all/ids scope into job params."""
    scope = str(payload.get("scope", "all"))
    if scope == "ids":
        ids = _int_ids(payload.get("business_ids"))
        if not ids:
            return Response.error(400, "business_ids is required when scope=ids")
        return {"scope": "ids", "business_ids": ids}
    if scope != "all":
        return Response.error(400, "scope must be 'all' or 'ids'")
    return {"scope": "all"}


def discovery(app: DashboardApp) -> Handler:
    settings = app.engine_settings

    def handler(request: Request) -> Response:
        payload = _json_object(request)
        if isinstance(payload, Response):
            return payload
        country = str(payload.get("country", "")).strip()
        if not country:
            return Response.error(400, "country is required")
        params: dict[str, Any] = {"country": country}
        for key in ("region", "city", "category", "provider", "fixture"):
            value = payload.get(key)
            if value:
                params[key] = str(value)
        try:
            params["limit"] = int(payload.get("limit", 50))
        except (TypeError, ValueError):
            return Response.error(400, "limit must be an integer")

        # The provider is either named explicitly or implied by a fixture path.
        # Never resolve an omitted provider to the configured default here: a
        # fixture path must stay offline, and otherwise the background job
        # resolves the configured provider exactly as before.
        fixture = str(params.get("fixture", "") or "").strip()
        explicit = str(params.get("provider", "") or "").strip().lower()
        known = known_providers()
        if explicit:
            # Canonicalise case so validation matches the registry lookup and a
            # bad name fails here instead of in the background job.
            if explicit not in known:
                return Response.error(
                    400,
                    f"unknown discovery provider {explicit!r} "
                    f"(known: {', '.join(known)})",
                )
            provider_name = explicit
            params["provider"] = explicit
        elif fixture:
            # A fixture path with no provider must not silently fall through to
            # the configured (possibly live) default provider.
            provider_name = "fixture"
            params["provider"] = "fixture"
        else:
            # Preserve the established default: with neither supplied, the
            # background job resolves ``settings.discovery_provider``.
            provider_name = ""

        # Fixture mode reads a local JSON file and must never silently fall back
        # to a network provider. It needs an explicit path (or a configured
        # default), so validate here and return an actionable 400 instead of
        # queueing a job that only fails later with a cryptic message.
        if provider_name == "fixture" and not fixture and not settings.fixture_file:
            return Response.error(
                400,
                "fixture provider requires a fixture file path: choose a "
                "fixture file or configure LEAD_AGENT_FIXTURE_FILE",
            )
        if fixture:
            params["fixture"] = fixture
            if not Path(fixture).is_file():
                return Response.error(400, f"fixture file not found: {fixture}")

        job = app.runner.submit("discover", params)
        return Response.json({"job": job}, status=202)

    return handler


def _bulk_job(app: DashboardApp, job_type: str, *, allow_ai: bool = False) -> Handler:
    def handler(request: Request) -> Response:
        payload = _json_object(request)
        if isinstance(payload, Response):
            return payload
        params = _selection(payload)
        if isinstance(params, Response):
            return params
        if allow_ai:
            params["use_ai"] = bool(payload.get("use_ai", False))
            params["small"] = bool(payload.get("small", False))
        job = app.runner.submit(job_type, params)
        return Response.json({"job": job}, status=202)

    return handler


def score_one(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        try:
            business_id = int(request.param("id"))
        except ValueError:
            return Response.error(400, "invalid business id")
        with app.open_engine() as repository:
            if repository.get_business(business_id) is None:
                return Response.error(404, "business not found")
            score = score_business(repository, business_id, app.engine_settings)
        return Response.json(score)

    return handler


def analyze_one(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        try:
            business_id = int(request.param("id"))
        except ValueError:
            return Response.error(400, "invalid business id")
        payload = _json_object(request)
        if isinstance(payload, Response):
            return payload
        use_ai = bool(payload.get("use_ai", False))
        if use_ai:
            job = app.runner.submit(
                "analyze",
                {
                    "scope": "ids",
                    "business_ids": [business_id],
                    "use_ai": True,
                    "small": bool(payload.get("small", False)),
                },
            )
            return Response.json({"job": job}, status=202)
        with app.open_engine() as repository:
            if repository.get_business(business_id) is None:
                return Response.error(404, "business not found")
            opportunity = analyze_business(
                repository, business_id, app.engine_settings, use_ai=False
            )
        return Response.json(opportunity)

    return handler


def export_leads(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        fmt = request.query_one("format", "csv").strip().lower()
        if fmt not in {"csv", "json"}:
            return Response.error(400, "format must be 'csv' or 'json'")
        with app.open_engine() as repository:
            rows = build_lead_rows(repository)
        export_dir = Path(app.engine_settings.export_dir)
        export_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        target = export_dir / f"leads_{stamp}.{fmt}"
        if fmt == "csv":
            export_csv(rows, target)
            content_type = "text/csv; charset=utf-8"
        else:
            export_json(rows, target)
            content_type = "application/json; charset=utf-8"
        return Response.raw(
            target.read_bytes(),
            content_type=content_type,
            headers={
                "Content-Disposition": f'attachment; filename="{target.name}"',
                "X-Export-Path": str(target),
            },
        )

    return handler


def register(router: Router, app: DashboardApp) -> None:
    router.post("/api/discovery", app.guard(discovery(app), csrf=True))
    router.post(
        "/api/research", app.guard(_bulk_job(app, "research"), csrf=True)
    )
    router.post("/api/score", app.guard(_bulk_job(app, "score"), csrf=True))
    router.post(
        "/api/analyze",
        app.guard(_bulk_job(app, "analyze", allow_ai=True), csrf=True),
    )
    router.post(
        "/api/businesses/{id}/score", app.guard(score_one(app), csrf=True)
    )
    router.post(
        "/api/businesses/{id}/analyze", app.guard(analyze_one(app), csrf=True)
    )
    router.get("/api/export", app.guard(export_leads(app)))


__all__ = [
    "analyze_one",
    "discovery",
    "export_leads",
    "register",
    "score_one",
]
