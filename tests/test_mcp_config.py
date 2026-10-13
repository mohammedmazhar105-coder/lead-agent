"""Guardrails for the optional MCP dev tools (Chrome DevTools + Context7).

These tests pin the security posture of the project-local MCP integrations so
they cannot be silently weakened: telemetry re-enabled, browser navigation
widened beyond loopback, the package version floated, the approval gate removed,
or Context7 (a remote docs service) widened beyond its least-privilege scope.
They read configuration directly (no app imports, no network) so they stay fast
and dependency-free.
"""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / ".opencode" / "opencode.json"

SERVER = "chrome-devtools"
PINNED_PACKAGE = "chrome-devtools-mcp@1.10.1"
LOOPBACK_PATTERN_PREFIXES = ("http://127.0.0.1:", "http://localhost:")
CONTEXT7 = "context7"


def _config() -> dict:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def _entry() -> dict:
    return _config()["mcp"][SERVER]


def _command() -> list[str]:
    return _entry()["command"]


def test_server_is_local_and_pins_the_package_version():
    entry = _entry()
    assert entry["type"] == "local"

    command = entry["command"]
    assert command[0] == "npx"
    assert "-y" in command

    package = next(arg for arg in command if arg.startswith("chrome-devtools-mcp"))
    assert package == PINNED_PACKAGE
    assert "latest" not in " ".join(command)


def test_privacy_and_isolation_flags_are_set():
    command = _command()
    for flag in (
        "--isolated",
        "--headless",
        "--no-usage-statistics",
        "--no-performance-crux",
        "--no-javascript-evaluation",
        "--redactNetworkHeaders",
    ):
        assert flag in command, f"missing hardening flag {flag}"


def test_navigation_is_restricted_to_loopback():
    command = _command()
    patterns = [
        command[index + 1]
        for index, arg in enumerate(command)
        if arg == "--allowedUrlPattern"
    ]
    assert patterns, "no --allowedUrlPattern restriction configured"
    for pattern in patterns:
        assert pattern.startswith(LOOPBACK_PATTERN_PREFIXES), pattern
    assert not any(
        pattern.startswith("http://*") or pattern.startswith("https://*")
        for pattern in patterns
    )


def test_dangerous_opt_outs_are_absent():
    command = _command()
    for flag in (
        "--allow-unrestricted-paths",
        "--allowUnrestrictedPaths",
        "--accept-insecure-certs",
        "--acceptInsecureCerts",
    ):
        assert flag not in command, f"unsafe flag present: {flag}"


def test_telemetry_is_disabled_via_environment():
    environment = _entry()["environment"]
    assert environment["CHROME_DEVTOOLS_MCP_NO_UPDATE_CHECKS"] == "1"
    assert environment["CHROME_DEVTOOLS_MCP_NO_USAGE_STATISTICS"] == "1"


def test_known_mcp_servers_are_approval_gated():
    permission = _config()["permission"]
    for server in (CONTEXT7, SERVER):
        assert permission.get(f"{server}_*") in {"ask", "deny"}, server


def _context7() -> dict:
    return _config()["mcp"][CONTEXT7]


def test_context7_is_remote_over_https():
    entry = _context7()
    assert entry["type"] == "remote"
    url = entry["url"]
    assert url.startswith("https://"), url
    assert not url.startswith("http://"), url


def test_context7_tools_are_disabled_globally():
    assert _config().get("tools", {}).get(f"{CONTEXT7}_*") is False


def test_context7_is_scoped_to_the_docs_lookup_agent_only():
    enabled = [
        name
        for name, agent in _config()["agent"].items()
        if agent.get("tools", {}).get(f"{CONTEXT7}_*") is True
    ]
    assert enabled == ["docs-lookup"], enabled


def test_context7_credentials_are_not_hardcoded():
    for key, value in _context7().get("headers", {}).items():
        assert "{env:" in value, f"{key} must use env interpolation, not a literal"
