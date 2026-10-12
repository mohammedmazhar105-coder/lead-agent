"""A minimal regex router mapping ``(method, path)`` to a handler."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from app.dashboard.http import Request, Response

Handler = Callable[[Request], Response]

_PATH_PARAM = re.compile(r"{([a-zA-Z_][a-zA-Z0-9_]*)}")


def _compile(pattern: str) -> re.Pattern[str]:
    parts: list[str] = []
    index = 0
    for match in _PATH_PARAM.finditer(pattern):
        parts.append(re.escape(pattern[index : match.start()]))
        parts.append(f"(?P<{match.group(1)}>[^/]+)")
        index = match.end()
    parts.append(re.escape(pattern[index:]))
    return re.compile("^" + "".join(parts) + "$")


@dataclass(frozen=True)
class Route:
    method: str
    pattern: str
    regex: re.Pattern[str]
    handler: Handler


class Router:
    """Registers routes and dispatches requests to them."""

    def __init__(self) -> None:
        self._routes: list[Route] = []
        self._fallback: Handler | None = None

    def add(self, method: str, pattern: str, handler: Handler) -> None:
        self._routes.append(Route(method.upper(), pattern, _compile(pattern), handler))

    def get(self, pattern: str, handler: Handler) -> None:
        self.add("GET", pattern, handler)

    def post(self, pattern: str, handler: Handler) -> None:
        self.add("POST", pattern, handler)

    def put(self, pattern: str, handler: Handler) -> None:
        self.add("PUT", pattern, handler)

    def delete(self, pattern: str, handler: Handler) -> None:
        self.add("DELETE", pattern, handler)

    def set_fallback(self, handler: Handler) -> None:
        """Handler used when no route matches (e.g. the static-file server)."""
        self._fallback = handler

    def dispatch(self, request: Request) -> Response:
        allowed: set[str] = set()
        for route in self._routes:
            match = route.regex.match(request.path)
            if match is None:
                continue
            if route.method != request.method:
                allowed.add(route.method)
                continue
            request.path_params = match.groupdict()
            return route.handler(request)
        if allowed:
            return Response.error(
                405,
                "method not allowed",
                headers={"Allow": ", ".join(sorted(allowed))},
            )
        if self._fallback is not None:
            return self._fallback(request)
        return Response.error(404, "not found")


__all__ = ["Handler", "Router", "Route"]
