# Lead Agent — Roadmap

Forward-looking plan for the local Lead Agent engine. It complements the
architecture docs in `docs/CODEMAPS/` and the invariants in
`.opencode/skills/lead-agent-invariants/SKILL.md`.

Everything here is **planned or in progress**, not a capability the tool already
has, except rows marked *Adopted* / *In use*. Two dev aids are adopted: Context7
(scoped to the `docs-lookup` subagent) and the Chrome DevTools MCP; the rest are
not installed. See `docs/TOOLING.md`.

## Current state

- Local, single-user Python/SQLite engine: `discover → research → score →
  analyze → show/export`, driven by the CLI (`main.py`) and an optional local
  dashboard (`python -m app.dashboard`).
- Gated, draft-first outreach in `app/outreach/` (sending hard-disabled by
  default; requires an explicit enable plus per-campaign approval), including a
  recorded-permission (consent) gate for marketing sends, a signed/expiring
  public unsubscribe link with a working opt-out intake route, and
  suppression-aware follow-up drafting with reply/bounce cancellation.
- Invariants enforced by `.opencode/skills/lead-agent-invariants/SKILL.md`, the
  `permission.skill` deny list, and `tests/test_project_policy.py`.

## Recently landed (unsubscribe / opt-out pass)

- **Signed, expiring unsubscribe links.** `app/outreach/tokens.py` mints a
  compact, size-bounded `v1.<payload>.<signature>` capability (HMAC-SHA256 over
  the exact body, constant-time compare) that binds a keyed digest of the
  recipient address (`h`), the originating draft (`d`), the purpose (`p`) and an
  expiry (`x`) — the plaintext address never travels in the URL, and the endpoint
  resolves it from the draft and re-derives the digest. `build_unsubscribe_url`
  emits a real `https` link only
  when a *public* base URL **and** a signing secret are configured; otherwise it
  returns `""` and `check_compliance` blocks the send — the old non-functional
  `mailto:unsubscribe@localhost` fail-open is gone. `validate_unsubscribe_url`
  rejects empty, `mailto:`, and loopback hosts.
- **Public opt-out endpoint.** `app/dashboard/handlers/unsubscribe.py` serves
  `GET/POST /unsubscribe/{token}`. `GET` renders a confirmation page only (so
  link scanners/mail prefetch cannot unsubscribe anyone); `POST` applies it. The
  route is deliberately **not** session-guarded — the signed token *is* the
  capability, so there is no ambient cookie authority to protect with CSRF. It
  returns `503` until configured, `400` for malformed/expired/forged tokens
  (never revealing whether an address exists), and never redirects.
- **Opt-out semantics.** `service.process_unsubscribe` suppresses the address,
  withdraws the matching marketing permission (never re-creating it) and cancels
  pending drafts, including scheduled follow-ups. It is idempotent; suppression
  and permission stay independent — removing a suppression does not restore the
  permission, and neither replies nor bounces ever do.
- **Log hygiene.** The dashboard access log redacts the token segment of
  `/unsubscribe/...` paths (`app/dashboard/server.py::redact_log_message`),
  with a socket-level regression test in `tests/dashboard/test_server.py`.
- **HTTPS-only opt-out links.** `validate_unsubscribe_url` now requires
  **HTTPS** for a public opt-out link: a plaintext `http://` base on a reachable
  public host is rejected exactly like a `mailto:`/loopback placeholder, so
  `build_unsubscribe_url` returns `""` and `check_compliance` blocks the send.
  The token is a bearer capability (it both proves the recipient and *is* the
  opt-out), so it must never travel unencrypted. Loopback stays rejected, so
  local development/testing behaviour is unchanged (there was never a functional
  `http://localhost` opt-out link).
- **Config.** `LEAD_AGENT_OUTREACH_UNSUBSCRIBE_SECRET`,
  `LEAD_AGENT_OUTREACH_UNSUBSCRIBE_BASE_URL` (public **HTTPS** only) and
  `LEAD_AGENT_OUTREACH_UNSUBSCRIBE_TOKEN_TTL_DAYS` (default 180).
- **Tests.** `tests/test_outreach_unsubscribe.py`,
  `tests/dashboard/test_outreach_unsubscribe_api.py`, and the log-redaction
  regression in `tests/dashboard/test_server.py`.

## Recently landed (this hardening pass)

- Project invariants skill + `permission.skill` deny list, with guard tests
  (`tests/test_project_policy.py`) and `docs/SKILL-POLICY.md`.
- CI workflow `.github/workflows/ci.yml` runs green on GitHub
  (Ubuntu/Python 3.13): lint+types, tests+coverage and browser E2E all pass,
  confirming parity with the local Windows/Python 3.14 environment.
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
- **Context7 least-privilege scoping**: the remote docs MCP is now disabled
  globally (`tools: {"context7_*": false}`) and re-enabled only for the
  `docs-lookup` subagent, so no other agent carries its tools in context. Guard
  tests added in `tests/test_mcp_config.py`; documented in `docs/TOOLING.md`.
- **Candidate re-review** (Graphify, AgentSkills, Memanto, Ponytail,
  Agent-Reach): verdicts below; none installed.

## Recently landed (reliability pass)

- **Unclosed-SQLite `ResourceWarning` fixed at the source.** `Database` now
  releases its connection from `__del__` when a caller drops it without calling
  `close()`, so Python 3.14's `ResourceWarning: unclosed database` no longer
  appears intermittently during the run. Explicit `close()` and the
  context-manager protocol remain the deterministic path; `close()` is
  idempotent, so the safety net never double-frees. Regression test:
  `tests/test_database.py::test_database_releases_connection_when_garbage_collected`.

## Recently landed (follow-up management pass)

- **Suppression-aware follow-up management.** Generation of follow-up drafts a
  configurable number of days after a sent parent (default 3 days, up to a max
  step count), with a due-time gate that holds a draft until `due_at` passes.
  Scheduling is idempotent per `(campaign, business, step)` and is skipped with
  an audit trail when the recipient is missing or suppressed. Replies and
  bounces cancel a recipient's pending follow-ups, and `suppress_recipient`
  cancels pending follow-ups on opt-out. Config defaults live in
  `app/config/defaults/outreach.json` (`followups` block); logic in
  `app/outreach/followups.py` and `app/outreach/service.py`; dashboard endpoints
  `POST /api/outreach/drafts/{id}/followups`,
  `POST /api/outreach/drafts/{id}/followups/cancel`, and
  `POST /api/outreach/campaigns/{id}/followups`.
- **Follow-up SPA controls.** The dashboard Outreach view now schedules and
  cancels follow-ups: a campaign-level "Schedule follow-ups" action, a
  per-sent-draft "Schedule follow-up" / "Cancel follow-ups" pair, and a
  step/due badge on follow-up drafts. All are gated on
  `config.followups.enabled`. Regression tests:
  `tests/dashboard/test_outreach_spa.py` and the browser E2E
  `tests/e2e/test_dashboard_e2e.py::test_outreach_schedule_campaign_followups`.
- **Schema v2.** `outreach_drafts` gained `step`, `follow_up_of`, and `due_at`,
  with the uniqueness key widened to `(campaign_id, business_id, step)`. The
  migration is additive and dynamic (column intersection), so databases behind
  by only the follow-up columns (or further) upgrade in place. The rename runs
  with `legacy_alter_table` enabled so it does not rewrite
  `outreach_send_attempts`'s foreign key to the temporary table name. Regression
  tests: `tests/test_outreach_followups.py`,
  `tests/test_outreach_lifecycle.py::test_schema_behind_only_by_followup_columns_is_migrated`,
  and
  `tests/test_outreach_lifecycle.py::test_migration_keeps_send_attempt_foreign_key_resolvable`.

## Recently landed (consent-safety pass)

- **Recorded-permission (consent) gate for marketing sends.** A new
  `outreach_permissions` table (**schema v3**, `SCHEMA_VERSION = 3`) stores one
  reviewable permission per `(email, purpose)`. `app/outreach/permissions.py`
  enforces evidence quality — a recognized `PermissionBasis` plus a non-trivial
  evidence reference, its source, and the recording operator; a bare recipient
  address is rejected. `service.record_permission` / `withdraw_permission` and
  the store CRUD back it, exposed at
  `GET/POST/DELETE /api/outreach/permissions` (POST/DELETE require CSRF).
- **Conservative default purpose.** `MessagePurpose` defaults to `MARKETING`
  everywhere; only an explicit `TRANSACTIONAL` draft bypasses the
  marketing-permission gate. `outreach_require_permission` defaults on and fails
  closed.
- **Send-time gate + withdrawal behavior.** `send_campaign`'s per-draft
  preflight blocks a `MARKETING` draft without an ACTIVE permission (recording a
  `BLOCKED` attempt). Withdrawal keeps the row for audit (`WITHDRAWN`), cancels
  drafts still in review (`DRAFT` → `REJECTED`), and blocks further marketing
  sends; it does **not** itself add a suppression — suppression remains a
  separate do-not-contact list checked for every purpose.
- **Migration.** The additive `outreach_drafts` rebuild gained the `purpose`
  marker column; `outreach_permissions` is created by
  `CREATE TABLE IF NOT EXISTS`. Regression tests:
  `tests/test_outreach_permissions.py`,
  `tests/dashboard/test_outreach_permissions_api.py`, and the lifecycle suite.
- **Docs.** `docs/CODEMAPS/` documents the module, table, endpoints and gate;
  the Archify render was refreshed against the current commit (its own note is
  below).

## Recently landed (transport-security pass)

- **SMTP STARTTLS now authenticates the server.** `SmtpEmailProvider` previously
  called `smtplib.SMTP.starttls()` with no context; the standard-library default
  (`ssl._create_stdlib_context()`) sets `CERT_NONE` and `check_hostname=False`, so
  the TLS handshake did not verify the server certificate. It now passes a
  verifying `ssl.create_default_context()` (`CERT_REQUIRED`, hostname checked).
  Guarded by the STARTTLS assertions in `tests/test_outreach.py`; no real socket
  or email is used in tests.
- **Migration default asserted.** `test_legacy_schema_is_migrated_additively`
  now asserts a rebuilt `outreach_drafts` row defaults to `purpose = MARKETING`.

## Engineering backlog (ordered)

1. **Run CI on GitHub — done.** `.github/workflows/ci.yml` has executed on a
   GitHub runner and passed (ruff + mypy + pytest/coverage, plus the separate
   browser E2E job), confirming the Ubuntu/Python 3.13 environment matches local
   (Windows/Python 3.14) expectations.
2. **Packaging decision — decided (not needed).** No `[project]` table or console
   script is added: the tool is deliberately lightweight and run via
   `python main.py`. Revisit only if distributing/installing the CLI on another
   machine becomes a real requirement.
3. **Codemap refresh automation — landed.** `/update-codemaps` now covers both
   `docs/CODEMAPS/` and the Archify architecture render, with the exact verified
   command sequence (`validate` → `finalize` → `browser-check`) in
   `docs/TOOLING.md` and `AGENTS.md`, and a docs-consistency guard test
   (`tests/test_codemap_refresh.py`). The `.archify/` output stays local and
   gitignored.

## Candidate integrations (evaluated, not installed)

None of these are installed. Identity/purpose below was checked against vendor
docs and repositories (October 2026); compatibility, maintenance and security
still need a real evaluation before adoption. Reject outright anything that
requires a paid/managed service, contact harvesting, social-graph scraping, or
ungated sending — those conflict with the invariants regardless of convenience.

| Candidate | What it is | Fit for Lead Agent | Verdict |
|-----------|------------|--------------------|---------|
| Context7 | Remote docs MCP for library/API docs | Free, current docs for the repo's dependencies; consumed by the `docs-lookup` subagent | **In use** — scoped to `docs-lookup` (least privilege) |
| Chrome DevTools MCP | Google's Chrome debugging/automation MCP | Debugs the zero-build dashboard SPA (console/network/a11y/perf) | **Adopted** — optional, hardened, approval-gated (`docs/TOOLING.md`) |
| Graphify | On-device code knowledge-graph MCP (OSS; the npm `graphifyy` name now re-exports `@sentropic/graphify`, hosted variant separate) | Small codebase; codemaps already cover structure. Hosted variant is an external service | Low priority; hosted rejected |
| Ponytail | "Lazy senior dev" YAGNI ruleset (skill/MCP, MIT, local) — **the npm package named `ponytail` is unrelated; the exact artifact could not be verified** | Overlaps `coding-standards`; marginal for this repo | Low priority; identity unverified |
| AgentSkills | Skill packaging/spec concept | The repo already ships skills; nothing to add | No action |
| Memanto | Agent long-term memory MCP | Requires a Moorcheh cloud API key → external service | Rejected (external service) |
| Agent-Reach | Internet/social access CLI + MCP (Twitter/Reddit/YouTube/…, cookies, Exa) | Bypasses the checker/fetcher and touches social platforms | Rejected (harvesting/scraping) |
| Supabase MCP | MCP for Supabase projects | Project is local SQLite; no Supabase | Deferred (not applicable) |
| Vercel MCP | MCP for Vercel deployments | No hosted deployment | Deferred (not applicable) |

Adoption status: **Context7** (in use, least-privilege scope) and **Chrome
DevTools MCP** (optional dev aid) are the adopted tools. The five named
candidates were re-reviewed this pass and are unchanged:

- **Graphify** (MIT; local tree-sitter graph — the code path never leaves the
  machine) — possible but marginal: the codemaps already cover a small codebase.
  The hosted console (`app.graphify.net`, API key) is an external service and
  stays rejected. Low priority; local OSS only if ever pursued.
- **AgentSkills** — skill packaging/spec concept: the repo already ships skills;
  nothing to add. No action.
- **Memanto** (OSS) — agent-memory MCP/CLI. The MCP path and hosted backend need
  a Moorcheh (`MOORCHEH_API_KEY`) cloud key; an on-prem Docker backend exists but
  adds infrastructure for no current need. Stays rejected/deferred (external
  service on the supported path).
- **Ponytail** (MIT; purely local ruleset, no service) — a "lazy senior dev"
  YAGNI ladder; overlaps `coding-standards` and the invariants' simplicity
  stance. Marginal → low priority.
- **Agent-Reach** (MIT) — internet/social access CLI + MCP (Twitter/X, Reddit,
  YouTube, LinkedIn … via cookies/login sessions + Exa): harvesting/scraping of
  social platforms, so it stays rejected.

None were installed.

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

### Live-marketing-send blockers (code)

- **Unsubscribe intake exists but is not publicly reachable.** A signed,
  token-authenticated opt-out route (`GET/POST /unsubscribe/{token}`,
  `app/dashboard/handlers/unsubscribe.py`) now records opt-outs into
  `outreach_suppression` and withdraws the marketing permission, and
  `build_unsubscribe_url` only produces a link when a **public HTTPS** base URL
  and signing secret are configured. The code path is complete and tested, but
  the URL must still be hosted/reverse-proxied so a recipient can reach it (see
  the external prerequisites below); until then the route returns `503` and
  sending stays blocked.
- **Permission evidence authenticity is unverified.** The system enforces a
  recognized `PermissionBasis` and a reviewable evidence reference, but the
  truthfulness of that evidence is operator-attested; it is not independently
  verified (documented in `docs/CODEMAPS/MODULES.md`).
- **Protected runbook drift (needs an authorized maintainer).** The protected
  `docs/outreach/PROVIDER_RUNBOOK.md` still describes the retired
  `mailto:unsubscribe@localhost` fallback in its §4 checklist (around the
  "Warning — the fallback is not a public unsubscribe mechanism" lines). That
  file is read-only for the agent; its reconciliation (and the exact replacement
  wording) is recorded in `docs/outreach/DEPLOYMENT_AND_OPERATIONS.md`.

### External operational prerequisites (not code)

- **The unsubscribe endpoint needs public hosting + a signing secret.** The
  `GET/POST /unsubscribe/{token}` route runs inside the local dashboard, so
  exposing it to the public internet (reverse proxy / hosting / TLS) and setting
  `LEAD_AGENT_OUTREACH_UNSUBSCRIBE_BASE_URL` + `LEAD_AGENT_OUTREACH_UNSUBSCRIBE_SECRET`
  are operator steps outside this repository. Until they are done, the link
  cannot be built and marketing sends stay blocked.
- **Email provider auth is interactive.** SMTP/OAuth setup for the sender
  address cannot be completed by the agent; real sending stays disabled until it
  is configured and verified.
- **Sender-domain authentication is an operator prerequisite.** SPF, DKIM and
  DMARC alignment for the sending domain are configured outside this codebase
  and are required before real marketing sends.
- **Sending capacity is unverified.** Per-day/hour targets are goals, not
  measured provider limits.
- **Dashboard visual match is unverified.** No reference design (e.g. a Stitch
  export) was provided, so an exact theme match is unconfirmed.

Real bulk sending is **not production-ready** and stays disabled until the
unsubscribe endpoint is publicly hosted over HTTPS with a signing secret
configured, the provider is configured and verified, and sender-domain
authentication is in place.

The deployment design, secret-management and rotation plan, monitoring and
incident-response procedures, the provider/sender-domain/compliance checklist and
the protected-runbook reconciliation wording live in
`docs/outreach/DEPLOYMENT_AND_OPERATIONS.md` (operator-facing).
