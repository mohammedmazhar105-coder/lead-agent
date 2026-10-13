"""Load JSON configuration files (defaults + optional user overrides).

Nothing about scoring, pricing, categories or signal rules is hard-coded in
Python: all of it lives in ``app/config/defaults/*.json`` and can be
overridden per deployment.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

DEFAULT_DIR = Path(__file__).resolve().parent / "defaults"


def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise FileNotFoundError(f"configuration file not found: {path}") from None
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON in configuration file {path}: {exc}") from exc


def _resolve(override: str | Path | None, filename: str) -> Path:
    if override:
        return Path(override)
    return DEFAULT_DIR / filename


def load_scoring(override: str | Path | None = None) -> dict[str, Any]:
    """Scoring bands, component rules and confidence multipliers."""
    return _load_json(_resolve(override, "scoring.json"))


def load_packages(override: str | Path | None = None) -> dict[str, Any]:
    """Automation packages, pricing and selection rules."""
    return _load_json(_resolve(override, "packages.json"))


def load_categories(override: str | Path | None = None) -> dict[str, Any]:
    """Target business categories and OSM tag mappings for discovery."""
    return _load_json(_resolve(override, "categories.json"))


def load_signal_rules(override: str | Path | None = None) -> list[dict[str, Any]]:
    """Deterministic signal extraction rules applied to fetched page text."""
    data = _load_json(_resolve(override, "signal_rules.json"))
    if not isinstance(data, list):
        raise ValueError("signal_rules.json must contain a JSON array of rules")
    return data


def normalize_category(raw: str, categories_config: Mapping[str, Any] | None = None) -> str:
    """Map a raw discovery category string to its canonical configured name.

    Matching is case-insensitive and whitespace-normalized; unknown categories
    are returned cleaned but otherwise unchanged.
    """
    text = " ".join(str(raw or "").split()).lower()
    if not text:
        return ""
    config = categories_config if categories_config is not None else load_categories()
    aliases = {
        str(k).strip().lower(): str(v).strip().lower()
        for k, v in config.get("category_aliases", {}).items()
    }
    return aliases.get(text, text)


def load_opportunities(override: str | Path | None = None) -> dict[str, Any]:
    """Rules mapping observed facts to automation opportunities."""
    data = _load_json(_resolve(override, "opportunities.json"))
    if not isinstance(data, dict) or "rules" not in data:
        raise ValueError("opportunities.json must be an object with a 'rules' array")
    return data


def load_outreach(override: str | Path | None = None) -> dict[str, Any]:
    """Weakness rules, drafting limits and compliance text for outreach."""
    data = _load_json(_resolve(override, "outreach.json"))
    if not isinstance(data, dict) or "weakness_rules" not in data:
        raise ValueError("outreach.json must be an object with a 'weakness_rules' array")
    return data


__all__ = [
    "DEFAULT_DIR",
    "load_categories",
    "load_opportunities",
    "load_outreach",
    "load_packages",
    "load_scoring",
    "load_signal_rules",
    "normalize_category",
]
