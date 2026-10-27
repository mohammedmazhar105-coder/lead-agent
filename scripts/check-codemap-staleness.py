#!/usr/bin/env python3
"""Staleness check for codemap artifacts.

Checks if codemap docs or latest Archify generated artifacts appear stale
compared to a reference (repo HEAD commit time heuristic) or to source file mtimes.
Uses only filesystem metadata; does not modify protected/generated files.
"""
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def git_head_timestamp():
    try:
        r = subprocess.run(
            ["git", "log", "-1", "--format=%ct"],
            cwd=REPO,
            capture_output=True,
            text=True,
            check=False,
        )
        if r.returncode == 0 and r.stdout.strip():
            ts = int(r.stdout.strip())
            return datetime.fromtimestamp(ts, tz=UTC).isoformat()
    except Exception:
        pass
    return None


def newest_mtime(path: Path):
    if path.is_file():
        return path.stat().st_mtime
    if path.is_dir():
        mtimes = []
        for p in path.rglob("*"):
            try:
                mtimes.append(p.stat().st_mtime)
            except Exception:
                continue
        return max(mtimes) if mtimes else None
    return None


def mtime_iso(path: Path):
    m = newest_mtime(path)
    if m is None:
        return None
    return datetime.fromtimestamp(m, tz=UTC).isoformat()


def main():
    codemaps = REPO / "docs" / "CODEMAPS"
    archify = REPO / ".archify"
    report = {
        "repo": str(REPO),
        "codemaps_dir": str(codemaps.relative_to(REPO)) if codemaps.exists() else None,
        "archify_dir": str(archify.relative_to(REPO)) if archify.exists() else None,
        "head_timestamp_utc": git_head_timestamp(),
        "codemaps_mtime_utc": mtime_iso(codemaps) if codemaps.exists() else None,
        "archify_latest_mtime_utc": mtime_iso(archify) if archify.exists() else None,
        "ok": True,
        "warnings": [],
    }
    # Heuristic: if no artifacts or timestamps missing, still ok (deterministic)
    # Warn if archify latest newer than codemaps by large margin? Or just report
    try:
        def ts(m):
            return datetime.fromisoformat(m.replace("Z","")) if m else None
        cm = ts(report["codemaps_mtime_utc"])
        al = ts(report["archify_latest_mtime_utc"])
        hd = ts(report["head_timestamp_utc"])
        if al and cm and al > cm:
            report["warnings"].append("archify_latest_newer_than_codemaps")
        if hd and cm and hd > cm:
            report["warnings"].append("head_newer_than_codemaps")
        if hd and al and hd > al:
            report["warnings"].append("head_newer_than_archify_latest")
    except Exception:
        pass
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
