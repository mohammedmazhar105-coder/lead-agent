from __future__ import annotations

import json

import pytest

from app.dashboard.http import Request, Response


def test_request_build_parses_target_and_headers():
    request = Request.build(
        method="post",
        target="/api/businesses?page=2&q=a&q=b",
        headers={"Host": "127.0.0.1", "Cookie": "la_session=tok; other=1"},
        body=b"{}",
    )
    assert request.method == "POST"
    assert request.path == "/api/businesses"
    assert request.query_int("page", 1) == 2
    assert request.query_one("q") == "a"
    assert request.cookies["la_session"] == "tok"
    assert request.header("host") == "127.0.0.1"


def test_request_query_helpers():
    request = Request.build(method="GET", target="/x?n=bad&e=", headers={})
    assert request.query_int("n", 7) == 7
    assert request.query_one("e", "default") == ""
    assert request.query_one("missing", "def") == "def"


def test_request_json_valid_and_invalid():
    ok = Request.build(method="POST", target="/", headers={}, body=b'{"a": 1}')
    assert ok.json() == {"a": 1}
    empty = Request.build(method="POST", target="/", headers={}, body=b"")
    assert empty.json() == {}
    bad = Request.build(method="POST", target="/", headers={}, body=b"{not json")
    with pytest.raises(ValueError):
        bad.json()


def test_request_malformed_cookie_header_is_safe():
    request = Request.build(method="GET", target="/", headers={"Cookie": "\x00bad"})
    assert request.cookies == {}


def test_response_json_serializes_dataclasses():
    from app.models import Business

    response = Response.json({"business": Business(name="Acme")})
    assert response.headers["Content-Type"].startswith("application/json")
    payload = json.loads(response.body)
    assert payload["business"]["name"] == "Acme"


def test_response_helpers():
    assert Response.text("hi", status=201).status == 201
    assert Response.html("<b>").headers["Content-Type"].startswith("text/html")
    assert Response.no_content().status == 204
    assert Response.redirect("/x").headers["Location"] == "/x"
    raw = Response.raw(b"abc", content_type="text/plain")
    assert raw.body == b"abc"


def test_response_error_shape():
    response = Response.error(404, "missing")
    payload = json.loads(response.body)
    assert response.status == 404
    assert payload["error"]["message"] == "missing"
    assert payload["error"]["code"] == "not_found"


def test_response_error_custom_code():
    response = Response.error(400, "bad", code="custom_code")
    payload = json.loads(response.body)
    assert payload["error"]["code"] == "custom_code"
