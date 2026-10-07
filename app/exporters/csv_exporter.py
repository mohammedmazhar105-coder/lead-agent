"""CSV export for scored leads."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any


def export_csv(rows: list[dict[str, Any]], path: str | Path) -> Path:
    """Write rows to ``path`` (parent directories are created)."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        target.write_text("", encoding="utf-8")
        return target
    fieldnames = list(rows[0].keys())
    with target.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    return target


__all__ = ["export_csv"]
