"""Deduplication: normalization and identity matching.

A business must be stored once even if discovered through several providers,
so identity is matched on combinations of normalized name/city, domain, phone
and address.
"""

from __future__ import annotations

import re
from typing import Any

from app.models import Business

_NON_ALNUM = re.compile(r"[^a-z0-9]+")
_DIGITS = re.compile(r"\D+")

_ADDRESS_TOKEN_MAP = {
    "street": "st",
    "str": "st",
    "road": "rd",
    "avenue": "ave",
    "av": "ave",
    "boulevard": "blvd",
    "lane": "ln",
    "drive": "dr",
    "court": "ct",
    "place": "pl",
    "square": "sq",
    "ste": "suite",
    "unit": "unit",
    "floor": "fl",
}


def normalize_name(value: str) -> str:
    """Lowercase, strip punctuation, collapse whitespace."""
    return _NON_ALNUM.sub(" ", value.lower()).strip()


def normalize_domain(value: str) -> str:
    """Extract a bare lowercase hostname (no scheme, www, path, port)."""
    v = value.strip().lower()
    if not v:
        return ""
    if "://" in v:
        v = v.split("://", 1)[1]
    v = v.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    if ":" in v:
        v = v.split(":", 1)[0]
    if v.startswith("www."):
        v = v[4:]
    if not v or " " in v or "." not in v:
        return ""
    return v


def normalize_phone(value: str) -> str:
    """Digits only, keeping a leading + if present."""
    v = value.strip()
    if not v:
        return ""
    prefix = "+" if v.startswith("+") else ""
    return prefix + _DIGITS.sub("", v)


def phone_last10(value: str) -> str:
    """Last 10 digits for cross-format matching (US/UK national numbers)."""
    digits = _DIGITS.sub("", value)
    return digits[-10:] if len(digits) >= 10 else ""


def normalize_address(value: str) -> str:
    """Lowercase, expand common street abbreviations, strip punctuation."""
    tokens = _NON_ALNUM.sub(" ", value.lower()).split()
    normalized = [_ADDRESS_TOKEN_MAP.get(token, token) for token in tokens]
    return " ".join(normalized)


def match_keys(business: Business) -> dict[str, str]:
    """Identity keys used to find an already-stored business."""
    name_city = ""
    if business.name and business.city:
        name_city = f"{normalize_name(business.name)}|{normalize_name(business.city)}"
    address_city = ""
    if business.address and business.city:
        address_city = (
            f"{normalize_address(business.address)}|{normalize_name(business.city)}"
        )
    return {
        "domain": normalize_domain(business.domain or business.website),
        "phone": normalize_phone(business.phone),
        "phone_last10": phone_last10(business.phone),
        "name_city": name_city,
        "address_city": address_city,
    }


def find_existing_id(connection: Any, keys: dict[str, str]) -> int | None:
    """Return the id of an existing business matching any identity key.

    Match priority: domain, phone (last 10 digits), exact phone,
    name+city, address+city.
    """
    if keys.get("domain"):
        row = connection.execute(
            "SELECT id FROM businesses WHERE domain_norm = ? LIMIT 1", (keys["domain"],)
        ).fetchone()
        if row:
            return int(row["id"])
    if keys.get("phone_last10"):
        row = connection.execute(
            "SELECT id FROM businesses WHERE phone_last10 = ? LIMIT 1",
            (keys["phone_last10"],),
        ).fetchone()
        if row:
            return int(row["id"])
    if keys.get("phone"):
        row = connection.execute(
            "SELECT id FROM businesses WHERE phone_norm = ? LIMIT 1", (keys["phone"],)
        ).fetchone()
        if row:
            return int(row["id"])
    if keys.get("name_city"):
        name_norm, _, city_norm = keys["name_city"].partition("|")
        row = connection.execute(
            "SELECT id FROM businesses WHERE name_norm = ? AND city_norm = ? LIMIT 1",
            (name_norm, city_norm),
        ).fetchone()
        if row:
            return int(row["id"])
    if keys.get("address_city"):
        address_norm, _, city_norm = keys["address_city"].partition("|")
        row = connection.execute(
            "SELECT id FROM businesses WHERE address_norm = ? AND city_norm = ? LIMIT 1",
            (address_norm, city_norm),
        ).fetchone()
        if row:
            return int(row["id"])
    return None


__all__ = [
    "find_existing_id",
    "match_keys",
    "normalize_address",
    "normalize_domain",
    "normalize_name",
    "normalize_phone",
    "phone_last10",
]
