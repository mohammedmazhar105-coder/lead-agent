"""Static file serving for the zero-build frontend."""

from __future__ import annotations

from pathlib import Path

from app.dashboard.http import Request, Response

_MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".txt": "text/plain; charset=utf-8",
    ".map": "application/json; charset=utf-8",
}

STATIC_DIR = Path(__file__).resolve().parent / "static"


def content_type_for(path: Path) -> str:
    return _MIME.get(path.suffix.lower(), "application/octet-stream")


class StaticFiles:
    """Serves files under ``root`` with traversal protection and SPA fallback."""

    def __init__(self, root: str | Path = STATIC_DIR) -> None:
        self.root = Path(root).resolve()
        self.index = self.root / "index.html"

    def serve(self, request: Request) -> Response:
        if request.path.startswith("/api/"):
            return Response.error(404, "not found")
        relative = request.path.lstrip("/")
        candidate = (self.root / relative).resolve() if relative else self.index
        if not candidate.is_relative_to(self.root):
            return Response.error(404, "not found")
        if candidate.is_dir():
            candidate = candidate / "index.html"
        if not candidate.is_file():
            # Unknown non-API path → serve the SPA shell (hash routing).
            return self._read(self.index)
        return self._read(candidate)

    def _read(self, path: Path) -> Response:
        try:
            data = path.read_bytes()
        except OSError:
            return Response.error(404, "not found")
        return Response.raw(
            data,
            content_type=content_type_for(path),
            headers={"Cache-Control": "no-cache"},
        )


__all__ = ["STATIC_DIR", "StaticFiles", "content_type_for"]
