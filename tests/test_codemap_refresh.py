"""Codemap + Archify refresh consistency guardrails.

These tests keep the codemap-refresh procedure in step across the three files
that document it (``AGENTS.md``, ``docs/TOOLING.md`` and
``docs/CODEMAPS/ARCHITECTURE.md``) plus the ``/update-codemaps`` command. They
read the files directly (no app imports, no subprocess) so they stay fast and
dependency-free. The Archify subcommand vocabulary is pinned to what
``node .agents/skills/archify/bin/archify.mjs --help`` actually exposes, so the
docs cannot drift into invented CLI arguments.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

AGENTS = ROOT / "AGENTS.md"
TOOLING = ROOT / "docs" / "TOOLING.md"
ARCHITECTURE = ROOT / "docs" / "CODEMAPS" / "ARCHITECTURE.md"
CODEMAPS_COMMAND = ROOT / ".opencode" / "commands" / "update-codemaps.md"
ROADMAP = ROOT / "docs" / "ROADMAP.md"
GITIGNORE = ROOT / ".gitignore"

# Real Archify subcommands, verified against `archify --help` on 2026-10-14.
KNOWN_ARCHIFY_SUBCOMMANDS = frozenset(
    {
        "render",
        "compare",
        "deliver",
        "finalize",
        "preview",
        "validate",
        "migrate",
        "inspect",
        "check",
        "browser-check",
        "visual-check",
        "guide",
        "brands",
        "examples",
        "doctor",
        "demo",
    }
)

# The canonical refresh sequence must name these subcommands.
REQUIRED_SUBCOMMANDS = ("validate", "finalize", "browser-check")

ARTIFACT_LINE_RE = re.compile(
    r"^\*\*Artifact for this repo\*\*:\s*`([^`]+\.html)`", re.MULTILINE
)
# Literal `archify <subcommand>` invocations in prose (capitalised "Archify"
# product references do not match, since the pattern is case-sensitive).
INVOCATION_RE = re.compile(r"\barchify\s+([a-z][a-z-]+)")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_tooling_declares_the_artifact_path() -> None:
    match = ARTIFACT_LINE_RE.search(_read(TOOLING))
    assert match is not None, (
        "docs/TOOLING.md must declare the render path as "
        "`**Artifact for this repo**: `<path>.html>`"
    )
    assert match.group(1).startswith(".archify/"), match.group(1)


def test_architecture_pointer_matches_tooling_artifact() -> None:
    match = ARTIFACT_LINE_RE.search(_read(TOOLING))
    assert match is not None
    artifact = match.group(1)
    assert artifact in _read(ARCHITECTURE), (
        "docs/CODEMAPS/ARCHITECTURE.md must point at the same artifact path "
        "declared in docs/TOOLING.md"
    )


def test_tooling_documents_the_verified_refresh_sequence() -> None:
    text = _read(TOOLING)
    assert "archify.mjs" in text, "TOOLING.md must name the Archify CLI entry"
    assert "ARCHIFY_UPDATE_CHECK_DISABLED" in text
    for subcommand in REQUIRED_SUBCOMMANDS:
        assert subcommand in text, f"TOOLING.md must document archify {subcommand}"


def test_documented_archify_subcommands_exist() -> None:
    for path in (TOOLING, CODEMAPS_COMMAND):
        for subcommand in INVOCATION_RE.findall(_read(path)):
            assert subcommand in KNOWN_ARCHIFY_SUBCOMMANDS, (
                f"{path.name} documents unknown archify subcommand {subcommand!r}"
            )


def test_agents_md_references_the_refresh_procedure() -> None:
    text = _read(AGENTS)
    assert "/update-codemaps" in text
    assert "docs/TOOLING.md" in text
    assert "Archify" in text
    assert "finalize" in text, "AGENTS.md must name the Archify refresh step"


def test_codemaps_command_covers_both_codemaps_and_archify() -> None:
    text = _read(CODEMAPS_COMMAND)
    assert "docs/CODEMAPS/" in text
    assert "Archify" in text
    assert "docs/TOOLING.md" in text


def test_roadmap_records_the_refresh_status() -> None:
    text = _read(ROADMAP)
    assert "Archify" in text
    assert "CODEMAPS" in text


def test_archify_output_stays_gitignored() -> None:
    assert ".archify/" in _read(GITIGNORE), (
        ".archify/ is generated local output and must stay gitignored"
    )
