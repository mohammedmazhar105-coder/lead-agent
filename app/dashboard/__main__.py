"""Run the dashboard: ``python -m app.dashboard`` (or ``main.py dashboard``)."""

from __future__ import annotations

import argparse
import sys
from dataclasses import replace

from app.config.settings import Settings
from app.dashboard.app import DashboardApp
from app.dashboard.config import DashboardSettings
from app.dashboard.security import BindGuardError, check_bind
from app.dashboard.server import DashboardHTTPServer
from app.logging_utils import configure_logging, get_logger

logger = get_logger("app.dashboard")


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m app.dashboard",
        description="Local Lead Agent dashboard (private network only).",
    )
    parser.add_argument("--host", default=None, help="bind address (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=None, help="bind port (default 8765)")
    parser.add_argument(
        "--any-bind",
        action="store_true",
        help="allow binding to all interfaces (requires a password)",
    )
    parser.add_argument(
        "-v", "--verbose", action="count", default=0, help="increase log verbosity"
    )
    return parser.parse_args(argv)


def build_settings(args: argparse.Namespace) -> tuple[Settings, DashboardSettings]:
    engine = Settings.from_env()
    dashboard = DashboardSettings.from_env()
    overrides = {}
    if args.host:
        overrides["host"] = args.host
    if args.port:
        overrides["port"] = args.port
    if args.any_bind:
        overrides["allow_any_bind"] = True
    if overrides:
        dashboard = replace(dashboard, **overrides)
    return engine, dashboard


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    configure_logging(args.verbose)
    engine_settings, dashboard_settings = build_settings(args)
    try:
        check_bind(
            dashboard_settings.host,
            dashboard_settings.password,
            dashboard_settings.allow_any_bind,
        )
    except BindGuardError as exc:
        logger.error("dashboard.bind_refused error=%s", exc)
        print(f"Refusing to start: {exc}", file=sys.stderr)
        return 2

    if dashboard_settings.host not in {"127.0.0.1", "localhost", "::1", "[::1]"}:
        logger.warning(
            "dashboard.exposed host=%s auth=%s",
            dashboard_settings.host,
            "password" if dashboard_settings.password else "NONE",
        )

    app = DashboardApp(engine_settings, dashboard_settings)
    server = DashboardHTTPServer(
        (dashboard_settings.host, dashboard_settings.port), app
    )
    scheme = "https" if dashboard_settings.secure_cookies else "http"
    url = f"{scheme}://{dashboard_settings.host}:{dashboard_settings.port}/"
    print(f"Lead Agent dashboard listening on {url}")
    print("Private-network use only. Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...")
    finally:
        server.shutdown()
        server.server_close()
        app.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
