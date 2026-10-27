"""Read-only data endpoints (health, overview, businesses, config, AI status)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from app.config.defaults import load_categories, load_packages, load_scoring
from app.dashboard import services
from app.dashboard.http import Request, Response
from app.dashboard.router import Handler
from app.discovery.registry import known_providers

if TYPE_CHECKING:
    from app.dashboard.app import DashboardApp
    from app.dashboard.router import Router

_FILTER_KEYS = (
    "q",
    "classification",
    "country",
    "category",
    "has_website",
    "scored",
    "sort",
)


def health(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        with app.open_engine() as repository:
            payload = services.health(
                repository,
                app.engine_settings,
                app.dashboard_settings,
                app.job_store,
            )
        return Response.json(payload)

    return handler


def overview(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        with app.open_engine() as repository:
            payload = services.overview(
                repository, app.job_store, app.engine_settings
            )
        return Response.json(payload)

    return handler


def businesses(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        params: dict[str, Any] = {
            key: request.query_one(key) for key in _FILTER_KEYS
        }
        params["page"] = request.query_int("page", 1)
        params["page_size"] = request.query_int("page_size", 50)
        with app.open_engine() as repository:
            payload = services.business_list(repository, params)
        return Response.json(payload)

    return handler


def business_detail(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        try:
            business_id = int(request.param("id"))
        except ValueError:
            return Response.error(400, "invalid business id")
        with app.open_engine() as repository:
            payload = services.business_detail(
                repository,
                business_id,
                freshness_seconds=app.engine_settings.contacts_freshness_seconds,
            )
        if payload is None:
            return Response.error(404, "business not found")
        return Response.json(payload)

    return handler


def config_view(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        settings = app.engine_settings
        return Response.json(
            {
                "scoring": load_scoring(settings.scoring_file or None),
                "packages": load_packages(settings.packages_file or None),
                "categories": load_categories(settings.categories_file or None),
            }
        )

    return handler


def ai_status(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        return Response.json(services.probe_ai(app.engine_settings))

    return handler


def providers(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        return Response.json({"providers": known_providers()})

    return handler


def register(router: Router, app: DashboardApp) -> None:
    router.get("/api/health", app.guard(health(app)))
    router.get("/api/overview", app.guard(overview(app)))
    router.get("/api/businesses", app.guard(businesses(app)))
    router.get("/api/businesses/{id}", app.guard(business_detail(app)))
    router.get("/api/config", app.guard(config_view(app)))
    router.get("/api/ai/status", app.guard(ai_status(app)))
    router.get("/api/providers", app.guard(providers(app)))


__all__ = [
    "ai_status",
    "business_detail",
    "businesses",
    "config_view",
    "health",
    "overview",
    "providers",
    "register",
]
