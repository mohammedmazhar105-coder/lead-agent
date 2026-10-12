from __future__ import annotations

from app.dashboard.http import Request, Response
from app.dashboard.router import Router


def _get(path: str, method: str = "GET") -> Request:
    return Request.build(method=method, target=path, headers={})


def test_match_static_route():
    router = Router()
    router.get("/api/x", lambda r: Response.json({"ok": True}))
    response = router.dispatch(_get("/api/x"))
    assert response.status == 200


def test_path_parameter_captured():
    router = Router()
    seen = {}

    def handler(request: Request) -> Response:
        seen["id"] = request.param("id")
        return Response.json({})

    router.get("/api/businesses/{id}", handler)
    router.dispatch(_get("/api/businesses/42"))
    assert seen["id"] == "42"


def test_method_not_allowed_lists_allow():
    router = Router()
    router.get("/api/x", lambda r: Response.json({}))
    response = router.dispatch(_get("/api/x", method="DELETE"))
    assert response.status == 405
    assert "GET" in response.headers["Allow"]


def test_fallback_used_for_unknown_path():
    router = Router()
    router.set_fallback(lambda r: Response.text("fallback"))
    response = router.dispatch(_get("/anything"))
    assert response.body == b"fallback"


def test_404_without_fallback():
    router = Router()
    response = router.dispatch(_get("/missing"))
    assert response.status == 404


def test_put_and_delete_registration():
    router = Router()
    router.put("/x", lambda r: Response.text("put"))
    router.delete("/x", lambda r: Response.text("del"))
    assert router.dispatch(_get("/x", method="PUT")).body == b"put"
    assert router.dispatch(_get("/x", method="DELETE")).body == b"del"
