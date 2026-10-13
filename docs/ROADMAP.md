# Lead Agent — Roadmap

Forward-looking plan for the local Lead Agent engine. It complements the
architecture docs in `docs/CODEMAPS/` and the invariants in
`.opencode/skills/lead-agent-invariants/SKILL.md`.

Everything here is **planned or in progress**, not a capability the tool already
has, except rows explicitly marked *Adopted*. The Chrome DevTools MCP dev aid is
the only candidate adopted so far (see `docs/TOOLING.md`); the rest are not
installed.

## Current state

- Local, single-user Python/SQLite engine: `discover → research → score →
  analyze → show/export`, driven by the CLI (`main.py`) and an optional local
  dashboard (`python -m app.dashboard`).
- Gated, draft-first outreach in `app/outreach/` (sending hard-disabled by
  default; requires an explicit enable plus per-campaign approval).
- Invariants enforced by `.opencode/skills/lead-agent-invariants/SKILL.md`, the
  `permission.skill` deny list, and `tests/test_project_policy.py`.

## Recently landed (this hardening pass)

- Project invariants skill + `permission.skill` deny list, with guard tests
  (`tests/test_project_policy.py`) and `docs/SKILL-POLICY.md`.
- CI workflow `.github/workflows/ci.yml` (authored; not yet run on GitHub).
- Coverage floor of 80% enforced via `pyproject.toml`
  (`[tool.coverage.report] fail_under = 80`).
- Schema-version ledger: `Database` records/stamps SQLite `user_version`
  (`app/database/schema.py::SCHEMA_VERSION`) and refuses a database written by
  newer code.
- Documentation drift fixes (README title/intro, `AGENTS.md`, `docs/CODEMAPS/`)
  and this roadmap.

## Recently landed (architecture & skills pass)

- **Chrome DevTools MCP** (optional dev aid): a hardened, loopback-only,
  approval-gated local MCP server for inspecting the dashboard SPA in a
  throwaway Chrome profile. Guard tests in `tests/test_mcp_config.py`; setup,
  security posture and removal documented in `docs/TOOLING.md`.
- Corrected MCP approval gating: MCP tools are keyed as `<server>_<tool>`, so
  `"context7_*"` / `"chrome-devtools_*": "ask"` were added (a bare `"mcp_*"` rule
  does not match the prefixed tool names).
- Skills architecture reviewed (see `docs/SKILL-POLICY.md`): no new
  classifier/runtime is warranted — the existing enforced (deny list) +
  instructed (invariants skill in `instructions`) layers already cover skill
  precedence, and skills are discovered on demand rather than all loaded.

## Engineering backlog (ordered)

1. **Run CI on GitHub.** `.github/workflows/ci.yml` is authored (ruff + mypy +
   pytest/coverage, plus a separate browser E2E job) but has not yet executed on
   a GitHub runner — it needs a first push to confirm the Ubuntu/Python 3.13
   environment matches local (Windows/Python 3.14) expectations.
2. **Close leaked SQLite connections in tests.** On Python 3.14 the suite emits
   `ResourceWarning: unclosed database in <sqlite3.Connection object>`. Benign
   (GC finalises them) but noisy; ensure every test closes its `Database`/
   connection.
3. **Packaging decision.** There is no `[project]` table or console script.
   Add packaging *only* if distributing/installing the CLI is a real
   requirement — the current design is deliberately lightweight and run via
   `python main.py`.
4. **Codemap refresh automation.** Keep `docs/CODEMAPS/` and the Archify diagram
   in step with structural changes via `/update-codemaps` and `docs/TOOLING.md`.

## Candidate integrations (evaluated, not installed)

None of these are installed. Identity/purpose below was checked against vendor
docs and repositories (October 2026); compatibility, maintenance and security
still need a real evaluation before adoption. Reject outright anything that
requires a paid/managed service, contact harvesting, social-graph scraping, or
ungated sending — those conflict with the invariants regardless of convenience.

| Candidate | What it is | Fit for Lead Agent | Verdict |
|-----------|------------|--------------------|---------|
| Context7 | Docs MCP for library/API docs | Already integrated (`mcp.context7`) | In use |
| Chrome DevTools MCP | Google's Chrome debugging/automation MCP | Debugs the zero-build dashboard SPA (console/network/a11y/perf) | **Adopted** — optional, hardened, approval-gated (`docs/TOOLING.md`) |
| Graphify | On-device code knowledge-graph MCP (OSS `graphifyy` + hosted) | Small codebase; codemaps already cover structure. Hosted variant is an external service | Low priority; hosted rejected |
| Ponytail | "Lazy senior dev" YAGNI ruleset (skill/MCP, MIT, local) | Overlaps `coding-standards`; marginal for this repo | Low priority |
| AgentSkills | Skill packaging/spec concept | The repo already ships skills; nothing to add | No action |
| Memanto | Agent long-term memory MCP | Requires a Moorcheh cloud API key → external service | Rejected (external service) |
| Agent-Reach | Internet/social access CLI + MCP (Twitter/Reddit/YouTube/…, cookies, Exa) | Bypasses the checker/fetcher and touches social platforms | Rejected (harvesting/scraping) |
| Supabase MCP | MCP for Supabase projects | Project is local SQLite; no Supabase | Deferred (not applicable) |
| Vercel MCP | MCP for Vercel deployments | No hosted deployment | Deferred (not applicable) |

Adoption status: **Chrome DevTools MCP** adopted (optional dev aid). Next to
reconsider, only if justified: **Graphify (local OSS only)**. All others are
rejected or deferred for this project. The rest of the candidate list was
re-reviewed this pass and is unchanged (none met the local/free-API bar).

## Explicit non-goals

These are hard constraints from the invariants skill, not preferences:

- No paid APIs or managed external services without explicit approval.
- No contact harvesting and no social-graph scraping.
- No CAPTCHA/auth/rate-limit bypass; respect `robots.txt` and the SSRF guards in
  `app/research/fetcher.py`.
- No ungated sending: outreach stays draft-first with separate campaign
  authorization; bulk sending stays disabled until the provider is verified and
  the campaign is authorized.

## Known limitations / externally blocked

- **Email provider auth is interactive.** SMTP/OAuth setup for the sender
  address cannot be completed by the agent; real sending stays disabled until it
  is configured and verified.
- **Sending capacity is unverified.** Per-day/hour targets are goals, not
  measured provider limits.
- **Dashboard visual match is unverified.** No reference design (e.g. a Stitch
  export) was provided, so an exact theme match is unconfirmed.
