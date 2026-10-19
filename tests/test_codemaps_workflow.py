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


def _make_codemaps(root, sizes):
    """Create docs/CODEMAPS under root; sizes maps filename -> byte size."""
    codemaps = root / "docs" / "CODEMAPS"
    codemaps.mkdir(parents=True)
    for name, size in sizes.items():
        (codemaps / name).write_text("x" * size, encoding="utf-8")


def test_verify_codemaps_root_argument_ok(tmp_path):
    _make_codemaps(
        tmp_path,
        {"ARCHITECTURE.md": 32, "FILES.md": 32, "MODULES.md": 32},
    )
    rc, out, err = run_script("verify-codemaps.py", [str(tmp_path)])
    assert rc == 0
    data = json.loads(out)
    assert data["ok"] is True


def test_verify_codemaps_missing_exits_nonzero(tmp_path):
    _make_codemaps(tmp_path, {"ARCHITECTURE.md": 32, "FILES.md": 32})
    rc, out, err = run_script("verify-codemaps.py", [str(tmp_path)])
    assert rc != 0
    data = json.loads(out)
    assert data["ok"] is False
    modules = next(f for f in data["files"] if f["path"].endswith("MODULES.md"))
    assert modules["exists"] is False


def test_verify_codemaps_empty_exits_nonzero(tmp_path):
    _make_codemaps(
        tmp_path,
        {"ARCHITECTURE.md": 32, "FILES.md": 32, "MODULES.md": 0},
    )
    rc, out, err = run_script("verify-codemaps.py", [str(tmp_path)])
    assert rc != 0
    data = json.loads(out)
    assert data["ok"] is False
    modules = next(f for f in data["files"] if f["path"].endswith("MODULES.md"))
    assert modules["exists"] is True
    assert modules["non_empty"] is False


def test_staleness_script_runs():
    rc, out, err = run_script("check-codemap-staleness.py")
    assert rc == 0
    data = json.loads(out)
    assert "ok" in data
    assert "codemaps_dir" in data
