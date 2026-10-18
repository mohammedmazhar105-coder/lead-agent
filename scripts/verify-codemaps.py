#!/usr/bin/env python3
"""Verify architecture codemap documentation exists and is non-empty.
Detects missing/malformed outputs without modifying protected/generated artifacts.
"""
import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CODEMAPS = REPO / "docs" / "CODEMAPS"


def check_file(path: Path) -> dict:
    result = {"path": str(path.relative_to(REPO)), "exists": path.exists()}
    if result["exists"]:
        try:
            size = path.stat().st_size
            result["non_empty"] = size > 0
            result["size"] = size
        except Exception as e:
            result["error"] = str(e)
    return result


def main():
    required = ["ARCHITECTURE.md", "FILES.md", "MODULES.md"]
    report = {
        "codemaps_dir": str(CODEMAPS.relative_to(REPO)) if CODEMAPS.exists() else None,
        "exists": CODEMAPS.exists(),
        "files": [],
    }
    for name in required:
        report["files"].append(check_file(CODEMAPS / name))
    missing = any(not f["exists"] or not f.get("non_empty", False) for f in report["files"])
    report["ok"] = CODEMAPS.exists() and not missing
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
