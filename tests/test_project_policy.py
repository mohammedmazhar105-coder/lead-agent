"""Project policy guardrails.

These tests ensure the Lead Agent invariants and the skill deny list cannot be
removed or silently weakened. They read project configuration directly (no app
imports) so they stay fast and dependency-free.
"""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / ".opencode" / "opencode.json"
INVARIANTS_PATH = (
    ROOT / ".opencode" / "skills" / "lead-agent-invariants" / "SKILL.md"
)
INVARIANTS_RELPATH = ".opencode/skills/lead-agent-invariants/SKILL.md"

# Skills that would bypass the project invariants (paid APIs, contact
# harvesting, social-graph scraping, or ungated sending). Keep in sync with
# `.opencode/skills/lead-agent-invariants/SKILL.md`.
DENIED_SKILLS = frozenset(
    {
        "lead-intelligence",
        "connections-optimizer",
        "social-graph-ranker",
        "investor-outreach",
        "email-ops",
        "messages-ops",
        "mailtrap-email-integration",
        "social-publisher",
        "exa-search",
        "deep-research",
        "x-api",
        "data-scraper-agent",
    }
)


def _load_config() -> dict:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def test_opencode_config_is_valid() -> None:
    cfg = _load_config()
    assert cfg["$schema"].startswith("https://opencode.ai/config.json")


def test_conflicting_skills_are_denied_and_default_is_allow() -> None:
    skill = _load_config()["permission"]["skill"]
    assert skill["*"] == "allow"
    for name in DENIED_SKILLS:
        assert skill.get(name) == "deny", f"skill {name!r} must be denied"


def test_no_unexpected_skill_denials() -> None:
    skill = _load_config()["permission"]["skill"]
    denied = {name for name, action in skill.items() if action == "deny"}
    assert denied == DENIED_SKILLS


def test_skill_permission_actions_are_valid() -> None:
    skill = _load_config()["permission"]["skill"]
    assert all(isinstance(name, str) and name for name in skill)
    assert set(skill.values()) <= {"allow", "ask", "deny"}


def test_invariants_skill_is_registered_as_instruction() -> None:
    assert INVARIANTS_RELPATH in _load_config()["instructions"]


def test_invariants_skill_exists_and_covers_key_rules() -> None:
    assert INVARIANTS_PATH.is_file()
    text = INVARIANTS_PATH.read_text(encoding="utf-8").lower()
    for keyword in (
        "ollama",
        "no paid",
        "harvest",
        "robots.txt",
        "ssrf",
        "inferred",
        "draft-first",
        "campaign authorization",
        "app.outreach",
        "data/",
        "opt-out",
    ):
        assert keyword in text, f"invariants skill missing {keyword!r}"


def test_agents_md_points_at_invariants() -> None:
    text = (ROOT / "AGENTS.md").read_text(encoding="utf-8").lower()
    assert "lead-agent-invariants" in text
    assert "permission.skill" in text
