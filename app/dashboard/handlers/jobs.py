"""Background job endpoints: list, inspect, cancel."""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.dashboard.http import Request, Response
from app.dashboard.router import Handler

if TYPE_CHECKING:
    from app.dashboard.app import DashboardApp
    from app.dashboard.router import Router


def list_jobs(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        limit = request.query_int("limit", 50)
        return Response.json({"items": app.job_store.list(limit=limit)})

    return handler


def get_job(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        job = app.job_store.get(request.param("id"))
        if job is None:
            return Response.error(404, "job not found")
        return Response.json(job)

    return handler


def cancel_job(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        job_id = request.param("id")
        if app.job_store.get(job_id) is None:
            return Response.error(404, "job not found")
        app.job_store.request_cancel(job_id)
        return Response.json(app.job_store.get(job_id))

    return handler


def register(router: Router, app: DashboardApp) -> None:
    router.get("/api/jobs", app.guard(list_jobs(app)))
    router.get("/api/jobs/{id}", app.guard(get_job(app)))
    router.post("/api/jobs/{id}/cancel", app.guard(cancel_job(app), csrf=True))


__all__ = ["cancel_job", "get_job", "list_jobs", "register"]
