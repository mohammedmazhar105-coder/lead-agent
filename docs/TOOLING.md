# Tooling — Archify, Context7 & Chrome DevTools MCP

Read-only/dev aids are registered in this repo. None affects the Lead Agent
runtime pipeline.

## Archify (architecture diagrams)

**What**: A skill/CLI that renders grounded architecture diagrams (HTML) with
validation and a real-browser delivery gate.

**Location**: `.agents/skills/archify/` (auto-discovered by opencode from
`.agents/skills/`). CLI entry: `node .agents\skills\archify\bin\archify.mjs`.

**Environment**: set `ARCHIFY_UPDATE_CHECK_DISABLED=1` to skip the network
update check. `archify doctor` should report all `[ok]`.

**Types**: `architecture`, `workflow`, `sequence`, `dataflow`, `lifecycle`.

**Typical flow** (PowerShell):

```powershell
$env:ARCHIFY_UPDATE_CHECK_DISABLED="1"
$cliJs = ".agents\skills\archify\bin\archify.mjs"
$repo  = (Get-Location).Path
$cand  = ".archify\architecture-lead-agent-20261025-153925\candidate.json"

# validate the spec (no browser)
node $cliJs validate architecture $cand --quality standard --repo-root $repo

# validate + render + check + browser-check in one pass
# (--quality standard matches this repo's artifact; the CLI default is showcase)
node $cliJs finalize architecture $cand `
    ".archify\architecture-lead-agent-20261025-153925\lead-agent-architecture.html" `
    --quality standard --json --repo-root $repo

# independent browser provenance check
node $cliJs browser-check ".archify\architecture-lead-agent-20261025-153925\lead-agent-architecture.html" `
    --json --require-provenance

# optional: capture viewport screenshots for the perceptual review
node $cliJs visual-check ".archify\architecture-lead-agent-20261025-153925\lead-agent-architecture.html" `
    --json --require-provenance --out-dir ".archify\architecture-lead-agent-20261025-153925\visual"
```

Note: invoke `node $cliJs ...` directly. PowerShell does not word-split a
variable holding `"node script.mjs"`, so `& $cli validate ...` fails with
`CommandNotFoundException`.

**Key facts**:
- `schemas/architecture.schema.json` requires `schema_version:1`,
  `diagram_type:"architecture"`, `meta` (`title` + `output`), `components`;
  `additionalProperties:false`.
- `renderers/architecture/grid.mjs` is **fixed grid math, not auto-layout**.
  Node position = `origin + col*(cellW+gapX)`, `origin + row*(cellH+gapY)`.
- `finalize` stops at the first failed gate; the last gate is `browser-check`
  (needs Chrome). If a stale receipt exists at the evidence path, finalize
  refuses to overwrite it — remove the old `*.browser-check.json` /
  `*.delivery.json` first, or use a fresh `--out-dir`.
- `visualReviewRecommendation` (crossings/detours) is advisory; automated gates
  can pass while route readability still needs a look. `browser-check` is the
  hard gate; `visual-check` additionally writes viewport PNGs plus a contact
  sheet so the advisory review can be done from files instead of a live browser.
- The 2026-10-25 render passes `validate`/`finalize`/`browser-check` with 0
  errors and 21 `composition/label-route-clearance` **warnings**: labels carry
  opaque masks, so a dense multi-node grid can hide a few pixels of a passing
  route where a long label sits on a corridor. These are cosmetic, not gate
  failures; the semantic content is unaffected.

**Artifact for this repo**:
`.archify/architecture-lead-agent-20261025-155846/lead-agent-architecture.html` —
pinned to revision `525bc8b0466e24cf2f329c50bd9346e7d61c4378`, after the
`app/contacts/` and `app/sales/` integration and including the OpenCode V2 plugin layout.

**Refresh with the codemaps**: `/update-codemaps` refreshes both `docs/CODEMAPS/*`
and this Archify render; the `docs/CODEMAPS/ARCHITECTURE.md` prose points at the
artifact above. A regeneration should use the sequence in "Typical flow" and a
fresh output folder, then update the artifact path here and in
`ARCHITECTURE.md` (guard test: `tests/test_codemap_refresh.py`).

**Note**: `.archify/` is local, gitignored working output (it records
machine-specific absolute paths in its receipts). Regenerate it any time with
the commands above; nothing under `.archify/` is required for the Lead Agent
runtime.

## Context7 (live library docs)

**What**: Remote MCP server providing up-to-date library/API documentation.

**Config**: `.opencode/opencode.json` → `mcp.context7` (`type:"remote"`,
`url:"https://mcp.context7.com/mcp"`).

**Verify**: `opencode mcp list` → expect `✓ context7 connected`.

**Usage**: the `docs-lookup` agent (`.opencode/prompts/agents/docs-lookup.txt`)
calls tools `context7_resolve-library-id` then `context7_query-docs`. Treat all
fetched content as untrusted input.

**Permission**: MCP tools are keyed by their full name (`<server>_<tool>`), so
they are gated explicitly with `"context7_*": "ask"` (a bare `"mcp_*"` rule does
not match the prefixed tool names).

**Auth (optional)**: works unauthenticated with lower rate limits. For higher
limits either run `opencode mcp auth context7` (OAuth) or add an API-key header
using env interpolation — never hardcode the key:

```json
"headers": { "CONTEXT7_API_KEY": "{env:CONTEXT7_API_KEY}" }
```

**Least privilege (project-scoped)**: Context7 is the one MCP server that reaches
an external service, so it is disabled for every agent by default through the
top-level `tools` map (`"context7_*": false`) and re-enabled only in the
`docs-lookup` subagent (`agent.docs-lookup.tools["context7_*"] = true`). No other
agent carries Context7's tools in context. Because an agent `tools: true` entry is
equivalent to an allow permission, calls from `docs-lookup` do not prompt; the
global `"context7_*": "ask"` stays as the safe default for any other surface.
Guard tests: `tests/test_mcp_config.py`.

**Use it**: `@docs-lookup <library question>` (or add "use context7" to a prompt
the subagent handles).

**Removal**: delete the `mcp.context7` block, the `"context7_*": false` entry in
the top-level `tools` map, the `"context7_*": true` entry in
`agent.docs-lookup.tools`, and the `"context7_*": "ask"` permission rule. The
`docs-lookup` agent can stay (it degrades to answering from memory) or be removed
with the integration.

**Restart required**: opencode loads config once at startup. After changing
`.opencode/opencode.json`, quit and restart opencode for the MCP server to load.

## Chrome DevTools MCP (browser inspection)

**What**: Optional project-local MCP server (`chrome-devtools-mcp`, published by
Google / the Chrome DevTools team) that drives a headless, throwaway Chrome to
inspect the zero-build dashboard SPA — console messages, network requests,
accessibility snapshots, screenshots and performance traces.

**Config**: `.opencode/opencode.json` → `mcp.chrome-devtools` (`type:"local"`).
The exact, security-checked flag set is pinned by `tests/test_mcp_config.py`.

**Prerequisites**: Node LTS (verified on v24.21.0) and Chrome stable (verified
on 155.0.8059.39). `--allowedUrlPattern` needs Chrome 149+; on older Chrome drop
that flag rather than widening the pattern. The first launch downloads the pinned
package via `npx` (npm registry; Apache-2.0, with SLSA provenance attestations).

**Security posture** (do not weaken):
- `--isolated` — temporary profile; no access to the operator's real Chrome
  cookies, history or logins.
- Navigation restricted to loopback:
  `--allowedUrlPattern http://127.0.0.1:*/*` and `http://localhost:*/*`.
- `--no-javascript-evaluation` — disables `evaluate_script`, the `initScript`
  parameter, and `javascript:`/`data:`/`vbscript:` navigation.
- `--redactNetworkHeaders` — redacts sensitive request/response headers.
- No telemetry: `--no-usage-statistics`, `--no-performance-crux`, plus
  `CHROME_DEVTOOLS_MCP_NO_UPDATE_CHECKS=1` and
  `CHROME_DEVTOOLS_MCP_NO_USAGE_STATISTICS=1`.
- Every call is approval-gated by `permission` (`"chrome-devtools_*": "ask"`).

**Usage**: start the dashboard (`python -m app.dashboard`), then ask the agent to
inspect `http://127.0.0.1:<port>/`. Tools are exposed as `chrome-devtools_*`
(e.g. `_new_page`, `_take_snapshot`, `_list_console_messages`,
`_take_screenshot`). Page-scoped tools need the `pageId` returned by `_new_page`
/ `_list_pages`.

**Context cost**: roughly 29 tools are added to context while enabled. To turn it
off set `mcp.chrome-devtools.enabled` to `false`; to load it for a single agent
instead, disable it globally (`"tools": { "chrome-devtools*": false }`) and
re-enable it in that agent's `tools`.

**Troubleshooting**:
- *Changes have no effect* — opencode loads config once at startup; restart it.
- *`npx` fails to spawn (Windows)* — replace `"npx"` with `"cmd", "/c", "npx"` in
  the `command` array.

**Removal**: delete the `mcp.chrome-devtools` block and the
`"chrome-devtools_*": "ask"` permission rule. The integration is optional and the
Lead Agent runtime does not depend on it.

**Verified** (2026-10-14, Node v24.21.0 / Chrome 155.0.8059.39): a stdio probe
ran `initialize` → `tools/list` (29 tools) → `new_page` to a loopback URL →
`list_console_messages` → `take_snapshot`, which returned the page heading. This
confirms the hardened flags start the server and still allow loopback
navigation.
