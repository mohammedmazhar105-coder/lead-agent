from __future__ import annotations

from pathlib import Path

from app.dashboard.json_utils import to_jsonable
from app.models import Business, Confidence, Signal


def test_primitives_passthrough():
    assert to_jsonable(None) is None
    assert to_jsonable("x") == "x"
    assert to_jsonable(1) == 1
    assert to_jsonable(1.5) == 1.5
    assert to_jsonable(True) is True


def test_enum_becomes_value():
    assert to_jsonable(Confidence.VERIFIED) == "VERIFIED"


def test_path_becomes_string():
    assert to_jsonable(Path("a/b")) in {"a/b", "a\\b"}


def test_dataclass_recurses():
    business = Business(name="Acme", country="US")
    data = to_jsonable(business)
    assert data["name"] == "Acme"
    assert data["country"] == "US"


def test_nested_dataclass_and_enum():
    signal = Signal(key="booking", confidence=Confidence.INFERRED)
    data = to_jsonable({"signal": signal})
    assert data["signal"]["key"] == "booking"
    assert data["signal"]["confidence"] == "INFERRED"


def test_mapping_and_sequences():
    assert to_jsonable({1: "a"}) == {"1": "a"}
    assert to_jsonable((1, 2, 3)) == [1, 2, 3]
    assert to_jsonable({1, 2}) in ([1, 2], [2, 1])


def test_unknown_falls_back_to_str():
    class Weird:
        def __str__(self) -> str:
            return "weird"

    assert to_jsonable(Weird()) == "weird"
