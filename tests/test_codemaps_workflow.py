import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "scripts"


def run_script(name, args=None):
    from subprocess import run

    r = run(
        [sys.executable, str(SCRIPTS / name)] + (args or []),
        cwd=REPO,
        capture_output=True,
        text=True,
    )
    return r.returncode, r.stdout, r.stderr


def test_verify_codemaps_ok():
    rc, out, err = run_script("verify-codemaps.py")
    assert rc == 0
    data = json.loads(out)
    assert data["ok"] is True
    assert data["exists"] is True
    for f in data["files"]:
        assert f["exists"] and f["non_empty"]


def test_staleness_script_runs():
    rc, out, err = run_script("check-codemap-staleness.py")
    assert rc == 0
    data = json.loads(out)
    assert "ok" in data
    assert "codemaps_dir" in data
