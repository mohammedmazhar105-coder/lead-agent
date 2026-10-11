"""CSV export for scored leads."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any


def _serialize(value: Any) -> Any:
    """Render JSON-native values as CSV-friendly scalars."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return ""
    return value


def export_csv(rows: list[dict[str, Any]], path: str | Path) -> Path:
    """Write rows to ``path`` (parent directories are created)."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        target.write_text("", encoding="utf-8")
        return target
    fieldnames = list(rows[0].keys())
    serialized = [{key: _serialize(value) for key, value in row.items()} for row in rows]
    with target.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(serialized)
    return target


__all__ = ["export_csv"]
