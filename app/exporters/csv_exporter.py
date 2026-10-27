"""CSV export for scored leads."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

# Cells that begin (after leading whitespace) with one of these characters
# can be interpreted as a formula by spreadsheet applications. Prefixing the
# cell with an apostrophe forces text interpretation.
_DANGEROUS_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _neutralize(value: str) -> str:
    """Make a spreadsheet treat a hostile cell as text.

    Leading whitespace is considered because spreadsheet applications may
    trim it before evaluating the cell. This is a mitigation, not a
    guarantee: some import paths and non-spreadsheet consumers may still
    interpret the value, and the apostrophe becomes part of the cell for
    plain CSV readers.
    """
    if not value:
        return value
    if value.lstrip().startswith(_DANGEROUS_PREFIXES):
        return "'" + value
    return value


def _serialize(value: Any) -> Any:
    """Render JSON-native values as CSV-friendly scalars."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return ""
    if isinstance(value, str):
        return _neutralize(value)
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
