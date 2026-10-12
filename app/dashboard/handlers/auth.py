"""Authentication endpoints: session info, login, logout."""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.dashboard.http import Request, Response
from app.dashboard.router import Handler

if TYPE_CHECKING:
    from app.dashboard.app import DashboardApp
    from app.dashboard.router import Router


def _session_payload(app: DashboardApp, request: Request) -> Response:
    session = app.current_session(request)
    if session is not None:
        return Response.json(
            {"authenticated": True, "csrf_token": session.csrf_token}
        )
    if app.auth_required:
        return Response.json({"authenticated": False})
    session, cookie = app.ensure_session(request)
    response = Response.json(
        {"authenticated": True, "csrf_token": session.csrf_token}
    )
    if cookie:
        response.headers["Set-Cookie"] = cookie
    return response


def session_info(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        return _session_payload(app, request)

    return handler


def login(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        if not app.auth_required:
            return _session_payload(app, request)
        if not app.login_limiter.allow(request.client_ip or "unknown"):
            return Response.error(429, "too many login attempts")
        try:
            payload = request.json()
        except ValueError:
            return Response.error(400, "invalid JSON body")
        password = payload.get("password", "") if isinstance(payload, dict) else ""
        if not isinstance(password, str) or not app.verify_login(password):
            return Response.error(401, "invalid password")
        app.login_limiter.reset(request.client_ip or "unknown")
        session = app.sessions.create()
        response = Response.json(
            {"authenticated": True, "csrf_token": session.csrf_token}
        )
        response.headers["Set-Cookie"] = app.session_cookie(session)
        return response

    return handler


def logout(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        app.destroy_session(request)
        response = Response.json({"authenticated": False})
        response.headers["Set-Cookie"] = app.clearing_cookie()
        return response

    return handler


def register(router: Router, app: DashboardApp) -> None:
    router.get("/api/auth/session", session_info(app))
    router.post("/api/auth/login", login(app))
    router.post("/api/auth/logout", app.guard(logout(app), csrf=True))


__all__ = ["login", "logout", "register", "session_info"]
