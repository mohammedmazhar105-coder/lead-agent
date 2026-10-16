"""Route registration for the dashboard API.

Handlers are grouped by concern; each module exposes ``register(router, app)``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.dashboard.handlers import actions, auth, data, jobs, outreach, unsubscribe

if TYPE_CHECKING:
    from app.dashboard.app import DashboardApp
    from app.dashboard.router import Router


def register_routes(router: Router, app: DashboardApp) -> None:
    auth.register(router, app)
    data.register(router, app)
    jobs.register(router, app)
    actions.register(router, app)
    outreach.register(router, app)
    unsubscribe.register(router, app)


__all__ = ["register_routes"]
