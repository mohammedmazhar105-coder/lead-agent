"""The dashboard application: wiring, auth/CSRF guards and request dispatch.

``DashboardApp`` is transport-agnostic (it takes a :class:`Request` and returns
a :class:`Response`) so it can be exercised in tests without opening a socket.
"""

from __future__ import annotations

from app.config.settings import Settings
from app.dashboard.config import DashboardSettings
from app.dashboard.engine import open_engine as _open_engine
from app.dashboard.handlers import register_routes
from app.dashboard.http import Request, Response
from app.dashboard.jobs import JobRunner, JobStore, make_handlers
from app.dashboard.router import Handler, Router
from app.dashboard.security import (
    RateLimiter,
    Session,
    SessionStore,
    build_session_cookie,
    clear_session_cookie,
    constant_time_eq,
    hash_password,
    same_origin,
    verify_password,
)
from app.dashboard.static import StaticFiles

SESSION_COOKIE = "la_session"


class DashboardApp:
    """Owns the router, session store, job runner and engine access."""

    def __init__(
        self,
        engine_settings: Settings,
        dashboard_settings: DashboardSettings,
        *,
        store: JobStore | None = None,
        runner: JobRunner | None = None,
        static_files: StaticFiles | None = None,
    ) -> None:
        self.engine_settings = engine_settings
        self.dashboard_settings = dashboard_settings
        self.password_hash = (
            hash_password(dashboard_settings.password)
            if dashboard_settings.password
            else ""
        )
        self.sessions = SessionStore(dashboard_settings.session_ttl_seconds)
        self.login_limiter = RateLimiter(
            dashboard_settings.login_max_attempts,
            dashboard_settings.login_window_seconds,
        )
        self.api_limiter = RateLimiter(
            dashboard_settings.api_rate_limit,
            dashboard_settings.api_rate_window_seconds,
        )
        self.job_store = store if store is not None else JobStore(
            dashboard_settings.jobs_db_path
        )
        self.runner = runner if runner is not None else JobRunner(
            self.job_store,
            max_workers=dashboard_settings.max_workers,
            handlers=make_handlers(engine_settings, wal=dashboard_settings.wal),
        )
        self.static = static_files if static_files is not None else StaticFiles()
        self.router = Router()
        register_routes(self.router, self)
        self.router.set_fallback(self.static.serve)

    # --- connection helper --------------------------------------------------

    def open_engine(self):  # noqa: ANN201 - returns a context manager
        return _open_engine(
            self.engine_settings, wal=self.dashboard_settings.wal
        )

    # --- auth ---------------------------------------------------------------

    @property
    def auth_required(self) -> bool:
        return bool(self.password_hash)

    def current_session(self, request: Request) -> Session | None:
        return self.sessions.get(request.cookies.get(SESSION_COOKIE, ""))

    def ensure_session(self, request: Request) -> tuple[Session, str | None]:
        session = self.current_session(request)
        if session is not None:
            return session, None
        session = self.sessions.create()
        return session, self.session_cookie(session)

    def destroy_session(self, request: Request) -> None:
        session = self.current_session(request)
        if session is not None:
            self.sessions.destroy(session.token)

    def verify_login(self, password: str) -> bool:
        return verify_password(password, self.password_hash)

    def session_cookie(self, session: Session) -> str:
        return build_session_cookie(
            session.token,
            secure=self.dashboard_settings.secure_cookies,
            max_age=self.dashboard_settings.session_ttl_seconds,
        )

    def clearing_cookie(self) -> str:
        return clear_session_cookie(secure=self.dashboard_settings.secure_cookies)

    # --- guards -------------------------------------------------------------

    def guard(self, handler: Handler, *, csrf: bool = False) -> Handler:
        """Wrap ``handler`` so it requires a session (and optionally CSRF)."""

        def wrapped(request: Request) -> Response:
            session = self.current_session(request)
            new_cookie: str | None = None
            if session is None:
                if self.auth_required:
                    return Response.error(401, "authentication required")
                session = self.sessions.create()
                new_cookie = self.session_cookie(session)
            if csrf and not self.csrf_ok(request, session):
                return Response.error(403, "invalid or missing CSRF token")
            response = handler(request)
            if new_cookie:
                response.headers["Set-Cookie"] = new_cookie
            return response

        return wrapped

    def csrf_ok(self, request: Request, session: Session) -> bool:
        if request.method in {"GET", "HEAD", "OPTIONS"}:
            return True
        if not same_origin(request):
            return False
        token = request.header("x-csrf-token")
        return bool(token) and constant_time_eq(token, session.csrf_token)

    # --- dispatch -----------------------------------------------------------

    def handle(self, request: Request) -> Response:
        if not self.api_limiter.allow(request.client_ip or "unknown"):
            return Response.error(
                429,
                "too many requests",
                headers={
                    "Retry-After": str(
                        self.dashboard_settings.api_rate_window_seconds
                    )
                },
            )
        return self.router.dispatch(request)

    def close(self) -> None:
        self.runner.shutdown(wait=False)
        self.job_store.close()


__all__ = ["SESSION_COOKIE", "DashboardApp"]
