# Tooling — Archify & Context7

Two read-only/dev aids are registered in this repo. Neither affects the Lead
Agent runtime pipeline.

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
$cand  = ".archify\architecture-lead-agent-20261012-091403\candidate.json"

# validate the spec (no browser)
node $cliJs validate architecture $cand --repo-root $repo

# validate + render + check + browser-check in one pass
node $cliJs finalize architecture $cand `
    ".archify\architecture-lead-agent-20261012-091403\lead-agent-architecture.html" `
    --json --repo-root $repo

# independent browser provenance check
node $cliJs browser-check ".archify\architecture-lead-agent-20261012-091403\lead-agent-architecture.html" `
    --json --require-provenance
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
  can pass while route readability still needs a look.

**Artifact for this repo**:
`.archify/architecture-lead-agent-20261012-091403/lead-agent-architecture.html`.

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

**Auth (optional)**: works unauthenticated with lower rate limits. For higher
limits either run `opencode mcp auth context7` (OAuth) or add an API-key header
using env interpolation — never hardcode the key:

```json
"headers": { "CONTEXT7_API_KEY": "{env:CONTEXT7_API_KEY}" }
```

**Restart required**: opencode loads config once at startup. After changing
`.opencode/opencode.json`, quit and restart opencode for the MCP server to load.
