"""stdlib HTTP server adapter for the dashboard."""

from __future__ import annotations

import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from app.dashboard.http import Request, Response
from app.logging_utils import get_logger

logger = get_logger(__name__)

# Unsubscribe tokens are capabilities; never write the full token to logs.
_REDACT_TOKEN_RE = re.compile(r"(/unsubscribe/)[^?\s\"]+")


def redact_log_message(message: str) -> str:
    """Redact capability tokens from a formatted request-log line.

    The raw request target (``self.requestline``) contains the full
    ``/unsubscribe/{token}`` path, so it must be scrubbed *before* it reaches a
    log sink: the token is a bearer capability and a leak in the logs is a leak
    of the opt-out authority. Only the path segment is replaced; ordinary paths
    and query strings are left intact.
    """
    return _REDACT_TOKEN_RE.sub(r"\1<redacted>", message)


_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "X-XSS-Protection": "0",
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; style-src 'self'; "
        "script-src 'self'; connect-src 'self'; base-uri 'none'; "
        "form-action 'self'; frame-ancestors 'none'; object-src 'none'"
    ),
}


class _Handler(BaseHTTPRequestHandler):
    server_version = "LeadAgentDashboard/0.1"
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        message = redact_log_message(format % args)
        logger.debug("dashboard.http %s", message)

    def do_GET(self) -> None:  # noqa: N802 - stdlib naming
        self._handle("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._handle("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._handle("PUT")

    def do_DELETE(self) -> None:  # noqa: N802
        self._handle("DELETE")

    def do_HEAD(self) -> None:  # noqa: N802
        self._handle("GET", head=True)

    def _read_body(self) -> bytes:
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return b""
        return self.rfile.read(length)

    def _handle(self, method: str, *, head: bool = False) -> None:
        app = self.server.app  # type: ignore[attr-defined]
        headers = {str(key): str(value) for key, value in self.headers.items()}
        request = Request.build(
            method=method,
            target=self.path,
            headers=headers,
            body=self._read_body(),
            client_ip=self.client_address[0],
            scheme="https" if app.dashboard_settings.secure_cookies else "http",
        )
        try:
            response = app.handle(request)
        except Exception:  # noqa: BLE001 - never leak a stack trace to the socket
            logger.exception("dashboard.unhandled_error path=%s", request.path)
            response = Response.error(500, "internal server error")
        self._write(response, head=head)

    def _write(self, response: Response, *, head: bool) -> None:
        headers = dict(_SECURITY_HEADERS)
        headers.update(response.headers)
        body = b"" if head else response.body
        self.send_response(response.status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(response.body)))
        self.end_headers()
        if body:
            self.wfile.write(body)


class DashboardHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int], app: Any) -> None:
        super().__init__(server_address, _Handler)
        self.app = app


__all__ = ["DashboardHTTPServer", "redact_log_message"]
