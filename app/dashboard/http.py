"""HTTP request/response primitives, independent of the stdlib server.

Keeping these plain objects lets handlers be unit-tested without sockets.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from http import HTTPStatus
from http.cookies import SimpleCookie
from typing import Any
from urllib.parse import parse_qs, urlsplit

from app.dashboard.json_utils import to_jsonable

_JSON_CT = "application/json; charset=utf-8"


def _phrase(status: int) -> str:
    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return "Error"


@dataclass
class Request:
    """An immutable-in-practice view of one incoming HTTP request."""

    method: str
    path: str
    query: dict[str, list[str]]
    headers: dict[str, str]
    body: bytes
    cookies: dict[str, str]
    client_ip: str
    scheme: str = "http"
    path_params: dict[str, str] = field(default_factory=dict)

    def header(self, name: str, default: str = "") -> str:
        return self.headers.get(name.lower(), default)

    def query_one(self, name: str, default: str = "") -> str:
        values = self.query.get(name)
        return values[0] if values else default

    def query_int(self, name: str, default: int) -> int:
        raw = self.query_one(name, "")
        if raw == "":
            return default
        try:
            return int(raw)
        except ValueError:
            return default

    def param(self, name: str, default: str = "") -> str:
        return self.path_params.get(name, default)

    def json(self) -> Any:
        """Parse the body as JSON (``{}`` when empty). Raises ``ValueError``."""
        if not self.body:
            return {}
        try:
            return json.loads(self.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"invalid JSON body: {exc}") from exc

    @classmethod
    def build(
        cls,
        *,
        method: str,
        target: str,
        headers: Mapping[str, str],
        body: bytes = b"",
        client_ip: str = "",
        scheme: str = "http",
    ) -> Request:
        split = urlsplit(target)
        lower_headers = {str(k).lower(): str(v) for k, v in headers.items()}
        return cls(
            method=method.upper(),
            path=split.path or "/",
            query=parse_qs(split.query, keep_blank_values=True),
            headers=lower_headers,
            body=body,
            cookies=_parse_cookies(lower_headers.get("cookie", "")),
            client_ip=client_ip,
            scheme=scheme,
        )


def _parse_cookies(header: str) -> dict[str, str]:
    if not header:
        return {}
    jar = SimpleCookie()
    try:
        jar.load(header)
    except Exception:  # noqa: BLE001 - a malformed Cookie header must not 500
        return {}
    return {key: morsel.value for key, morsel in jar.items()}


@dataclass
class Response:
    """A response ready to be written to the socket."""

    status: int = 200
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)

    @classmethod
    def json(
        cls, data: Any, *, status: int = 200, headers: Mapping[str, str] | None = None
    ) -> Response:
        payload = json.dumps(to_jsonable(data), ensure_ascii=False).encode("utf-8")
        merged = {"Content-Type": _JSON_CT}
        if headers:
            merged.update(headers)
        return cls(status=status, body=payload, headers=merged)

    @classmethod
    def text(
        cls,
        text: str,
        *,
        status: int = 200,
        content_type: str = "text/plain; charset=utf-8",
        headers: Mapping[str, str] | None = None,
    ) -> Response:
        merged = {"Content-Type": content_type}
        if headers:
            merged.update(headers)
        return cls(status=status, body=text.encode("utf-8"), headers=merged)

    @classmethod
    def html(
        cls,
        text: str,
        *,
        status: int = 200,
        headers: Mapping[str, str] | None = None,
    ) -> Response:
        return cls.text(
            text,
            status=status,
            content_type="text/html; charset=utf-8",
            headers=headers,
        )

    @classmethod
    def raw(
        cls,
        data: bytes,
        *,
        content_type: str,
        status: int = 200,
        headers: Mapping[str, str] | None = None,
    ) -> Response:
        merged = {"Content-Type": content_type}
        if headers:
            merged.update(headers)
        return cls(status=status, body=data, headers=merged)

    @classmethod
    def no_content(cls, status: int = 204) -> Response:
        return cls(status=status, body=b"", headers={})

    @classmethod
    def redirect(cls, location: str, *, status: int = 302) -> Response:
        return cls(status=status, body=b"", headers={"Location": location})

    @classmethod
    def error(
        cls,
        status: int,
        message: str,
        *,
        code: str = "",
        headers: Mapping[str, str] | None = None,
    ) -> Response:
        payload = {
            "error": {
                "code": code or _phrase(status).lower().replace(" ", "_"),
                "message": message,
            }
        }
        return cls.json(payload, status=status, headers=headers)


__all__ = ["Request", "Response"]
