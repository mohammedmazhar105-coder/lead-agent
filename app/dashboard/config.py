"""Dashboard-only configuration, read from the environment.

Engine configuration (database path, fetch policy, AI endpoint) still comes
from :class:`app.config.settings.Settings`. These knobs control only the web
layer: bind address, authentication, session lifetime and the job store.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from app.config.settings import load_dotenv

_TRUE = {"1", "true", "yes", "on"}

# Hosts that mean "listen on every interface". Binding these can expose the
# dashboard beyond the local machine, so they require an explicit opt-in.
ANY_BIND_HOSTS = frozenset({"0.0.0.0", "::", "*", ""})


def _get_bool(env: Mapping[str, str], key: str, default: bool) -> bool:
    raw = env.get(key)
    if raw is None or raw == "":
        return default
    return str(raw).strip().lower() in _TRUE


def _get_int(env: Mapping[str, str], key: str, default: int) -> int:
    raw = env.get(key)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _get_str(env: Mapping[str, str], key: str, default: str) -> str:
    raw = env.get(key)
    return default if raw is None or raw == "" else str(raw)


@dataclass(frozen=True)
class DashboardSettings:
    """Web-layer configuration (all values configurable via environment)."""

    host: str = "127.0.0.1"
    port: int = 8765
    password: str = ""
    allow_any_bind: bool = False

    session_ttl_seconds: int = 43200
    secure_cookies: bool = False

    jobs_db_path: str = "data/dashboard/jobs.db"
    max_workers: int = 2

    login_max_attempts: int = 5
    login_window_seconds: int = 300
    api_rate_limit: int = 600
    api_rate_window_seconds: int = 60

    wal: bool = True

    @classmethod
    def from_env(
        cls, env: Mapping[str, str] | None = None, dotenv_path: str = ".env"
    ) -> DashboardSettings:
        if env is None:
            load_dotenv(dotenv_path)
            import os

            env = dict(os.environ)
        return cls(
            host=_get_str(env, "LEAD_AGENT_DASHBOARD_HOST", "127.0.0.1"),
            port=_get_int(env, "LEAD_AGENT_DASHBOARD_PORT", 8765),
            password=_get_str(env, "LEAD_AGENT_DASHBOARD_PASSWORD", ""),
            allow_any_bind=_get_bool(
                env, "LEAD_AGENT_DASHBOARD_ALLOW_ANY_BIND", False
            ),
            session_ttl_seconds=_get_int(
                env, "LEAD_AGENT_DASHBOARD_SESSION_TTL_SECONDS", 43200
            ),
            secure_cookies=_get_bool(
                env, "LEAD_AGENT_DASHBOARD_SECURE_COOKIES", False
            ),
            jobs_db_path=_get_str(
                env, "LEAD_AGENT_DASHBOARD_JOBS_DB", "data/dashboard/jobs.db"
            ),
            max_workers=max(1, _get_int(env, "LEAD_AGENT_DASHBOARD_MAX_WORKERS", 2)),
            login_max_attempts=_get_int(
                env, "LEAD_AGENT_DASHBOARD_LOGIN_MAX_ATTEMPTS", 5
            ),
            login_window_seconds=_get_int(
                env, "LEAD_AGENT_DASHBOARD_LOGIN_WINDOW_SECONDS", 300
            ),
            api_rate_limit=_get_int(
                env, "LEAD_AGENT_DASHBOARD_API_RATE_LIMIT", 600
            ),
            api_rate_window_seconds=_get_int(
                env, "LEAD_AGENT_DASHBOARD_API_RATE_WINDOW_SECONDS", 60
            ),
            wal=_get_bool(env, "LEAD_AGENT_DASHBOARD_WAL", True),
        )


__all__ = ["ANY_BIND_HOSTS", "DashboardSettings"]
