from __future__ import annotations

from pathlib import Path

from app.dashboard.http import Request
from app.dashboard.static import StaticFiles, content_type_for


def _get(path: str) -> Request:
    return Request.build(method="GET", target=path, headers={})


def _root(tmp_path: Path) -> StaticFiles:
    (tmp_path / "index.html").write_text("<html>shell</html>", encoding="utf-8")
    (tmp_path / "app.js").write_text("console.log(1)", encoding="utf-8")
    return StaticFiles(tmp_path)


def test_content_type_for_known_and_unknown():
    assert content_type_for(Path("a.css")).startswith("text/css")
    assert content_type_for(Path("a.js")).startswith("text/javascript")
    assert content_type_for(Path("a.unknown")) == "application/octet-stream"


def test_serves_index_at_root(tmp_path):
    static = _root(tmp_path)
    response = static.serve(_get("/"))
    assert response.status == 200
    assert b"shell" in response.body


def test_serves_named_asset(tmp_path):
    static = _root(tmp_path)
    response = static.serve(_get("/app.js"))
    assert response.status == 200
    assert response.headers["Content-Type"].startswith("text/javascript")


def test_unknown_path_serves_spa_shell(tmp_path):
    static = _root(tmp_path)
    response = static.serve(_get("/prospects/42"))
    assert response.status == 200
    assert b"shell" in response.body


def test_api_path_returns_404(tmp_path):
    static = _root(tmp_path)
    assert static.serve(_get("/api/whatever")).status == 404


def test_traversal_is_blocked(tmp_path):
    static = _root(tmp_path)
    outside = tmp_path.parent / "secret.txt"
    outside.write_text("secret", encoding="utf-8")
    response = static.serve(_get("/../secret.txt"))
    assert response.status == 404
    assert b"secret" not in response.body


def test_missing_index_returns_404(tmp_path):
    static = StaticFiles(tmp_path)  # no index.html written
    response = static.serve(_get("/"))
    assert response.status == 404
