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
from app.discovery.selection import resolve_selection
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


def _submit(
    app: DashboardApp, job_type: str, params: dict[str, Any]
) -> Any | Response:
    """Start a job, or explain why this dashboard may not.

    Job execution is owned by the process holding the jobs-database lock
    (see :mod:`app.dashboard.jobs.store`). A second dashboard refuses rather
    than running the same work concurrently.
    """
    try:
        return app.runner.submit(job_type, params)
    except RuntimeError as exc:
        return Response.error(409, str(exc))
    except ValueError as exc:
        return Response.error(400, str(exc))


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

        # Resolve the provider/fixture pair through the shared contract so the
        # dashboard and CLI behave identically: an explicit fixture provider (or
        # a fixture path on its own) stays offline; an explicit live provider plus
        # a fixture path is rejected as conflicting input; and an omitted provider
        # with no fixture defers to the configured default in the background job.
        try:
            selection = resolve_selection(
                provider=str(params.get("provider", "") or ""),
                fixture=str(params.get("fixture", "") or ""),
                configured_fixture=settings.fixture_file,
            )
        except ValueError as exc:
            return Response.error(400, str(exc))

        # Replace whatever the caller sent with the validated resolution so the
        # job only ever receives canonical, contract-checked params.
        params.pop("provider", None)
        params.pop("fixture", None)
        if selection.provider:
            params["provider"] = selection.provider
        if selection.fixture:
            params["fixture"] = selection.fixture

        job = _submit(app, "discover", params)
        if isinstance(job, Response):
            return job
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
        job = _submit(app, job_type, params)
        if isinstance(job, Response):
            return job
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
            job = _submit(
                app,
                "analyze",
                {
                    "scope": "ids",
                    "business_ids": [business_id],
                    "use_ai": True,
                    "small": bool(payload.get("small", False)),
                },
            )
            if isinstance(job, Response):
                return job
            return Response.json({"job": job}, status=202)
        with app.open_engine() as repository:
            if repository.get_business(business_id) is None:
                return Response.error(404, "business not found")
            opportunity = analyze_business(
                repository, business_id, app.engine_settings, use_ai=False
            )
        return Response.json(opportunity)

    return handler


def contacts_bulk(app: DashboardApp) -> Handler:
    """Batch contact discovery (scope=all or explicit ids) with progress."""

    def handler(request: Request) -> Response:
        payload = _json_object(request)
        if isinstance(payload, Response):
            return payload
        params = _selection(payload)
        if isinstance(params, Response):
            return params
        params["force"] = bool(payload.get("force", False))
        job = _submit(app, "contacts", params)
        if isinstance(job, Response):
            return job
        return Response.json({"job": job}, status=202)

    return handler


def contacts_one(app: DashboardApp) -> Handler:
    """Manual recheck for one prospect (runs through the job system)."""

    def handler(request: Request) -> Response:
        try:
            business_id = int(request.param("id"))
        except ValueError:
            return Response.error(400, "invalid business id")
        payload = _json_object(request)
        if isinstance(payload, Response):
            return payload
        with app.open_engine() as repository:
            if repository.get_business(business_id) is None:
                return Response.error(404, "business not found")
        # A manual recheck is explicit: it forces a fresh search unless the
        # caller deliberately opts out of forcing.
        force = bool(payload.get("force", True))
        job = _submit(
            app,
            "contacts",
            {"scope": "ids", "business_ids": [business_id], "force": force},
        )
        if isinstance(job, Response):
            return job
        return Response.json({"job": job}, status=202)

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
    router.post("/api/contacts", app.guard(contacts_bulk(app), csrf=True))
    router.post(
        "/api/businesses/{id}/contacts", app.guard(contacts_one(app), csrf=True)
    )
    router.get("/api/export", app.guard(export_leads(app)))


__all__ = [
    "analyze_one",
    "discovery",
    "export_leads",
    "register",
    "score_one",
]
