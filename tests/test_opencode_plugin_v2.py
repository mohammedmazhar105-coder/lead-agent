"""OpenCode V2 plugin contract for the ECC plugin bundle.

OpenCode v2.1.3 schema-rejects any module whose default export is not a V2
plugin definition (``{ id, setup(ctx) }``); a V1-style bare function export
fails at load time with "Plugin must export a default definition with an id
and an effect or setup function.", which takes the plugin -- and every tool
it registers -- offline while the session keeps running.

Verified facts that these tests pin (see ``.opencode/tests/plugin-v2.test.ts``
for the authoritative Node.js runtime contract, which this file executes):

- ``.opencode/plugins/`` is auto-discovered and every direct ``.ts`` child
  loads as a plugin, so the directory must contain exactly one module.
- The protected ``.opencode/opencode.json`` keeps ``"plugin": ["./plugins"]``;
  that directory entry must not resolve to a barrel file that would
  double-register the plugin.
- The plugin registers hooks on the V2 domains and must NOT touch
  ``ctx.permission``: auto-approval would silently loosen the project's
  permission semantics.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
OPENCODE_DIR = ROOT / ".opencode"
PLUGINS_DIR = OPENCODE_DIR / "plugins"
TOOLS_DIR = OPENCODE_DIR / "tools"
PLUGIN_ENTRYPOINT = PLUGINS_DIR / "ecc-hooks.ts"
CONFIG_PATH = OPENCODE_DIR / "opencode.json"
PACKAGE_PATH = OPENCODE_DIR / "package.json"
NODE_TEST = OPENCODE_DIR / "tests" / "plugin-v2.test.ts"

PLUGIN_ID = "ecc-hooks"

# The eight custom tools the plugin must expose through the V2 tool API,
# mapped to the factory function the plugin imports for each of them.
TOOL_FACTORIES = {
    "run-tests": "createRunTestsTool",
    "check-coverage": "createCheckCoverageTool",
    "security-audit": "createSecurityAuditTool",
    "format-code": "createFormatCodeTool",
    "lint-check": "createLintCheckTool",
    "git-summary": "createGitSummaryTool",
    "changed-files": "createChangedFilesTool",
    "dependency-analyzer": "createDependencyAnalyzerTool",
}

# V1 SDK package that must no longer be imported or declared anywhere.
V1_SDK = "@opencode-ai/plugin"

# V2 SDK package that provides the plugin/tool contract.
V2_SDK = "@opencode/plugin"


def _ts_sources() -> list[Path]:
    """Every TypeScript source shipped in the bundle (no node_modules/dist)."""
    return [
        path
        for path in OPENCODE_DIR.rglob("*.ts")
        if "node_modules" not in path.parts and "dist" not in path.parts
    ]


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_plugin_entrypoint_exists() -> None:
    assert PLUGIN_ENTRYPOINT.is_file(), f"missing plugin entrypoint: {PLUGIN_ENTRYPOINT}"


def test_exactly_one_plugin_entrypoint() -> None:
    """`.opencode/plugins/` is auto-discovered: every top-level module loads.

    A barrel file next to the plugin registers the same plugin a second time,
    so the directory must contain exactly one plugin module.
    """
    entries = sorted(p.name for p in PLUGINS_DIR.glob("*.ts"))
    assert entries == ["ecc-hooks.ts"], (
        "expected exactly one plugin module in .opencode/plugins/, "
        f"found {entries}"
    )


def test_config_keeps_the_directory_plugin_entry() -> None:
    """The protected config points at the plugins directory.

    Verified against v2.1.3 with an isolated probe project: a configured
    directory entry resolves to ``plugins/index.ts``, which would
    double-register the plugin if a barrel file existed. With the barrel
    removed, the single auto-discovered module keeps the entry harmless.
    """
    config = json.loads(_read(CONFIG_PATH))
    assert config["plugin"] == ["./plugins"], (
        "opencode.json is a protected file and must keep its configured plugin entry"
    )


def test_plugin_uses_the_v2_definition_contract() -> None:
    source = _read(PLUGIN_ENTRYPOINT)
    assert re.search(
        r"id:\s*(ECC_PLUGIN_ID|\"ecc-hooks\")", source
    ), f"plugin must declare id {PLUGIN_ID!r}"
    assert "setup(" in source, "plugin must implement setup(ctx)"
    assert re.search(
        r"export\s+default\s+ECCPlugin", source
    ), "plugin must default-export its definition object"


def test_no_v1_sdk_imports_remain() -> None:
    offenders = [p for p in _ts_sources() if V1_SDK in _read(p)]
    assert not offenders, f"files still declare or import the V1 SDK {V1_SDK}: {offenders}"


def _code_lines(source: str) -> str:
    """Source with comment-only lines removed, so documented V1 APIs that the
    code deliberately does not use no longer trip the assertions below."""
    return "\n".join(
        line for line in source.splitlines() if not line.lstrip().startswith(("*", "//", "/*"))
    )


def test_plugin_drops_v1_only_apis() -> None:
    source = _code_lines(_read(PLUGIN_ENTRYPOINT))
    assert "client.app.log" not in source, "V1 client.app.log has no V2 equivalent"
    assert "await $" not in source, "the V1 Bun `$` shell helper must be replaced"
    assert "PluginInput" not in source, "must not use the V1 PluginInput type"


def test_plugin_registers_on_v2_hook_domains_only() -> None:
    source = _read(PLUGIN_ENTRYPOINT)
    for registration in (
        "ctx.tool.transform(",
        'ctx.tool.hook("execute.before"',
        'ctx.tool.hook("execute.after"',
        'ctx.shell.hook("create.before"',
        'ctx.session.hook("compaction"',
        "ctx.event.subscribe(",
    ):
        assert registration in source, f"plugin must register {registration}"

    # Invariant: no permission hook. Auto-approval (migrated from the V1
    # `permission.ask` hook) was never active and must never come back
    # silently through the plugin.
    assert "ctx.permission" not in source, (
        "the plugin must not register permission hooks: auto-approval would "
        "weaken the project's permission semantics"
    )


def test_all_eight_tools_are_registered() -> None:
    source = _read(PLUGIN_ENTRYPOINT)
    for name, factory in TOOL_FACTORIES.items():
        assert factory in source, f"tool {name!r} is not registered via {factory}()"


def test_every_tool_module_defines_a_v2_tool() -> None:
    for name in TOOL_FACTORIES:
        module = TOOLS_DIR / f"{name}.ts"
        assert module.is_file(), f"missing tool module {module}"
        source = _read(module)
        assert f'name: "{name}"' in source, f"{module.name} must declare name {name!r}"
        assert "description:" in source, f"{module.name} must keep a description"
        assert "input:" in source, f"{module.name} must declare a JSON Schema input"
        assert "execute(" in source, f"{module.name} must implement execute()"


def test_tool_input_schemas_are_json_schema_objects() -> None:
    """Every tool input must be a JSON Schema object with declared properties."""
    for name in TOOL_FACTORIES:
        source = _read(TOOLS_DIR / f"{name}.ts")
        assert '"object"' in source, f"{name}.ts input schema must be type object"
        assert "properties:" in source, f"{name}.ts input schema must declare properties"


def test_package_manifest_uses_the_v2_sdk() -> None:
    """The V1 SDK must be gone from the manifest; the V2 SDK stays declared."""
    manifest = json.loads(_read(PACKAGE_PATH))
    declared: dict[str, str] = {}
    for section in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
        for pkg, version in manifest.get(section, {}).items():
            declared[f"{section}:{pkg}"] = version
    offenders = [k for k in declared if f"{V1_SDK}" in k]
    assert not offenders, f"the manifest still declares the V1 SDK: {offenders}"
    assert V2_SDK in manifest.get("dependencies", {}), f"the bundle must depend on {V2_SDK}"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not installed")
def test_plugin_runtime_contract() -> None:
    """Execute the plugin against a mock V2 context and assert the contract.

    ``.opencode/tests/plugin-v2.test.ts`` registers the plugin on a recording
    fake context: it asserts the V2 definition shape, single registration, the
    eight tools with object JSON-Schema inputs and { content } results, the
    four hook domains, and the absence of a permission hook.
    """
    assert NODE_TEST.is_file(), f"missing runtime contract test: {NODE_TEST}"
    result = subprocess.run(
        ["node", "--test", str(NODE_TEST)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, (
        "runtime plugin contract failed\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )


# Windows/npm can leave behind a shim that points at a package stub instead of a
# real platform binary. Those failures say nothing about the plugin, so the
# probe moves on to the next candidate instead of failing the suite.
UNUSABLE_BINARY_MARKERS = (
    "not compatible with the version of windows",
    "not a valid application for this os platform",
    "cannot execute binary file",
    "exec format error",
)


def _opencode_candidates() -> list[str]:
    """Every place an OpenCode CLI may live, most authoritative first.

    The npm shim is listed first for normal installs; the service binary that
    OpenCode unpacks into ``~/.cache/opencode`` is the fallback when the npm
    shim is missing or unusable (which is common on Windows).
    """
    candidates = [
        shutil.which("opencode"),
        shutil.which("opencode.cmd"),
        shutil.which("opencode.exe"),
        os.path.join(os.environ.get("APPDATA", ""), "npm", "opencode.cmd"),
    ]

    cache_dir = Path.home() / ".cache" / "opencode"
    if cache_dir.is_dir():
        candidates.extend(
            sorted(str(path) for path in cache_dir.glob("opencode-service-*.exe"))
        )

    unique: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        if candidate and candidate not in seen:
            seen.add(candidate)
            unique.append(candidate)
    return unique


def test_registered_plugin_is_listed_by_the_runtime() -> None:
    """The installed OpenCode runtime itself discovers the local plugin.

    The probe is skipped only when no runnable OpenCode CLI exists on the
    machine. A runnable CLI's verdict is authoritative: any non-zero exit or
    missing plugin id fails the test.
    """
    candidates = _opencode_candidates()
    if not candidates:
        pytest.skip("no OpenCode CLI found on PATH or in ~/.cache/opencode")

    unusable: list[str] = []
    for cmd in candidates:
        try:
            result = subprocess.run(
                [cmd, "plugin", "list"],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=120,
            )
        except (FileNotFoundError, OSError) as exc:
            unusable.append(f"{cmd}: {exc}")
            continue

        stderr = (result.stderr or "").lower()
        if result.returncode != 0 and any(
            marker in stderr for marker in UNUSABLE_BINARY_MARKERS
        ):
            unusable.append(f"{cmd}: {result.stderr.strip()}")
            continue

        assert result.returncode == 0, result.stderr
        assert PLUGIN_ID in result.stdout, (
            f"opencode plugin list does not show {PLUGIN_ID!r}:\n{result.stdout}"
        )
        return

    pytest.skip("no runnable OpenCode CLI on this machine: " + "; ".join(unusable))
