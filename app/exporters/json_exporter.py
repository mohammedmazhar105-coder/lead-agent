"""JSON export for scored leads."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def export_json(rows: list[dict[str, Any]], path: str | Path) -> Path:
    """Write rows as a pretty-printed JSON array to ``path``."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(rows, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return target


__all__ = ["export_json"]
