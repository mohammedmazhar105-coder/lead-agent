#!/usr/bin/env python3
"""Verify architecture codemap documentation exists and is non-empty.

Detects missing/malformed outputs without modifying protected/generated
artifacts. Prints a JSON report and exits 0 when every required codemap
exists and is non-empty, or 1 when any is missing/empty. An optional first
argument overrides the repository root (used by tests with temp directories).
"""
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
REQUIRED = ["ARCHITECTURE.md", "FILES.md", "MODULES.md"]


def check_file(repo: Path, path: Path) -> dict:
    result = {"path": str(path.relative_to(repo)), "exists": path.exists()}
    if result["exists"]:
        try:
            size = path.stat().st_size
            result["non_empty"] = size > 0
            result["size"] = size
        except Exception as e:
            result["error"] = str(e)
    return result


def build_report(repo: Path) -> dict:
    codemaps = repo / "docs" / "CODEMAPS"
    report = {
        "codemaps_dir": str(codemaps.relative_to(repo)) if codemaps.exists() else None,
        "exists": codemaps.exists(),
        "files": [],
    }
    for name in REQUIRED:
        report["files"].append(check_file(repo, codemaps / name))
    missing = any(not f["exists"] or not f.get("non_empty", False) for f in report["files"])
    report["ok"] = codemaps.exists() and not missing
    return report


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    repo = Path(args[0]).resolve() if args else REPO
    report = build_report(repo)
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
