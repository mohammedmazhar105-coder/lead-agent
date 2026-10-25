# Architecture Codemap — Lead Agent

High-level overview of the Lead Agent system: a local, single-user Python/SQLite
engine for B2B lead **discovery, research, scoring, analysis and export** for
appointment-based businesses (US/UK). It is driven by a CLI and by an optional
local web dashboard over the same engine. No contact harvesting — everything
runs on the operator's machine. On top of the scored pipeline, `app/contacts/`
identifies decision-makers and publicly published emails for businesses the
operator already stores (the business's own website plus an explicitly opt-in
external provider — never social-graph scraping), and `app/sales/` turns stored
evidence into **psychology-aware, evidence-grounded sales drafts** that are
reviewed through the existing outreach approval gates. The dashboard
additionally exposes a **draft-first, opt-in outreach** workflow whose sending
path is hard-disabled unless explicitly enabled and each campaign approved (see
`app/outreach/`).

For a visual render of this system see the finalized Archify artifact at
`.archify/architecture-lead-agent-20261025-155846/lead-agent-architecture.html`
(local, gitignored generated output — refresh it together with these codemaps
via `/update-codemaps`, per `docs/TOOLING.md`).

> **Render status (2026-10-25):** this render is pinned to revision
> `525bc8b` and includes `app/contacts/` and `app/sales/` alongside the
> discovery/research/scoring/analysis pipeline, outreach, permissions and the
> dashboard, plus the OpenCode V2 plugin layout (`.opencode/index.ts`, `.opencode/plugins/ecc-hooks.ts`). Gates: `validate` pass (0 errors), `finalize` pass
> (`validate`/`deliver`/`check`/`browser-check`), `browser-check` pass with
> `provenance: current` for light theme at 1440×900, 1600×1000, 1920×1080 and
> 2048×1320, plus dark theme at 1440×900 and 2048×1320. Remaining advisories are
> `label-route-clearance` warnings and the crossing/detour hints
> (`visualReviewRecommendation`) — cosmetic density, not gate
> failures. Screenshots for the human perceptual review are in
> `.archify/architecture-lead-agent-20261025-155846/visual/`.

## System Shape

```
operator (CLI user)                    browser (operator, private network)
      │  runs:                            │  runs:
      │  python main.py <command>         │  python -m app.dashboard
      ▼           [options]               ▼  then opens the printed URL
   app/cli/main.py                  app/dashboard/  (stdlib HTTP + JSON API)
      │  argparse, exit 0 (ok) /         │  zero-build SPA over /api/*;
      │  1 (failure) / 2 (bad usage)     │  reuses the engine, no re-implementation
      ▼                                 ▼
   ┌──────────────────────────── pipeline ────────────────────────────┐
   │  discover → research → score → analyze → show/export             │
   │  contacts (public-source decision-makers) → sales briefs/drafts  │
   └──────────────────────────────────────────────────────────────────┘
      │                                 │
      ▼                                 ▼
   SQLite (data/lead_agent.db)     reports/ + exports/
```

The CLI and the dashboard are parallel operator surfaces over one pipeline and
one engine: the dashboard calls the existing services and never forks the
pipeline.

## Layers and Responsibilities

| Layer | Package | Responsibility |
|-------|---------|----------------|
| Entry point | `main.py` → `app/cli/main.py` | Parse args, wire services, run one command, map errors to exit codes |
| Dashboard | `app/dashboard/` | Additive local web UI + JSON API over the same engine (stdlib HTTP server, sessions/CSRF, background jobs); never reimplements the pipeline |
| Config | `app/config/` | Load environment settings and JSON defaults (scoring, packages, categories, signal rules, opportunities, outreach) |
| Persistence | `app/database/` | SQLite schema, connection, dedup keys, parameterized repository |
| Discovery | `app/discovery/` | Find businesses by area (Overpass/Nominatim) or fixtures; classify categories; ingest |
| Research | `app/research/` | Polite website fetching (robots.txt, rate limit, SSRF guards), HTML text extraction |
| Extraction | `app/extraction/` | Deterministic, evidence-grounded signal extraction from page text |
| Scoring | `app/scoring/` | Turn signals into facts, points and a classification with capped confidence |
| Opportunities | `app/opportunities/` | Rules engine, optional local AI analysis, grounding validation, package selection |
| Contact discovery | `app/contacts/` | Decision-makers + publicly published emails from the business's own site (reuses the research fetcher — SSRF/robots unchanged) plus an opt-in external provider; `VERIFIED` means observed publication; never triggers sending |
| Sales intelligence | `app/sales/` | Evidence-grounded, psychology-aware sales briefs and drafts selected from a guarded principle catalog; drafts persist through the existing `OutreachStore` review/approval gates with their analysis metadata (`outreach_drafts.analysis_json`) |
| Profile view | `app/profile.py` | Read-only, evidence-classified business profile derived from existing tables; unknown fields stay gaps with no invented values |
| Exporters | `app/exporters/` | Build lead rows and write CSV/JSON |
| Outreach | `app/outreach/` | Draft-first email outreach: evidence-backed assessment, template/local-AI drafting, compliance footer with a signed unsubscribe link, token-verified public opt-out intake, recorded-permission (consent) gate, gated + audited sending (dashboard-facing) |
| Contracts | `app/models.py` | Shared dataclasses and enums (Confidence, SignalCategory, Business, …) |

## Data Flow

1. **discover** — `DiscoveryRequest` (area/provider) → provider (`overpass` or
   `fixture`) returns raw places → `classification` maps them to categories →
   `ingest_discovered` dedups via `match_keys` and `upsert_business` writes to
   `businesses` / `locations` / `sources`.
2. **research** — for each business with a website, `ResearchService` fetches
   bounded, robots-respecting pages, extracts text, and records a
   `research_outcome` (`success` / `no_extractable_text` / `failure` /
   `skipped_no_website`).
3. **score** — `extraction.extractor` produces evidence-backed signals; the
   scoring `engine` converts signals → facts → points → class. Confidence is
   `UNKNOWN < INFERRED < VERIFIED` and is never upgraded beyond its evidence.
4. **analyze** — `build_context` re-scores stale records, `rules` derive
   opportunities, optional `ai` enrichment (off by default, cites evidence,
   capped at `INFERRED`) is validated by `grounding.validate_claims`;
   `packages.select_package` chooses a package tier.
5. **contacts (evidence-only discovery)** — the `contacts` CLI command,
   `POST /api/contacts` (bulk job) and `POST /api/businesses/{id}/contacts`
   (manual recheck job) call `contacts.discover_contacts`: the website
   provider reuses `research.fetcher.WebsiteFetcher` (SSRF/robots unchanged) on
   the business's own pages, and a contact/email is recorded `VERIFIED` only
   when **observed published** there (the evidence string quotes the surrounding
   text or mailto link). Pattern-derived addresses are behind an explicit opt-in
   (`contacts_pattern_inference`, default off) and are always `INFERRED`; the
   optional Hunter provider stays unavailable without its API key. Results are
   merged by `(business_id, name_norm, email_norm)`, runs recorded in
   `contact_discoveries`, and fresh successful runs are reused until
   `contacts_freshness_seconds` elapse (manual recheck always forces).
6. **sales (grounded drafts)** — `sales` CLI (`sales --business-id [--ai]`,
   read-only, dry by default) and `POST /api/outreach/campaigns/{id}/sales-drafts`
   (CSRF) build `sales.build_sales_brief` from `build_context` + stored
   contacts: claims are tagged `OBSERVED` / `INFERRED` / `UNKNOWN` with evidence
   refs, principles are selected conservatively (`scarcity`/`social_proof` are
   guarded and only fire on documented input), and drafts pass
   `validate_sales_draft` (banned phrases, 35–130 word budget target 50–90, URL
   allowlist, no `UNKNOWN` claim restated as fact). Drafts persist through the
   existing `OutreachStore` gates with the analysis recorded in
   `outreach_drafts.analysis_json`; only a **named, `VERIFIED`** recipient is
   auto-filled (`INFERRED` requires operator review; `UNKNOWN`/`INVALID` are
   never send-ready), so nothing here can send or bypass approval.
7. **show / export** — `leads.build_lead_rows` + `csv_exporter` / `json_exporter`
   produce operator output; `packages` writes value estimates.
8. **dashboard (parallel surface)** — the browser SPA calls `/api/*`;
   `DashboardApp` enforces session + CSRF and dispatches to read handlers
   (`open_engine` + `queries`) or submits bulk work to `JobRunner`, whose job
   handlers call the same engine services (`ingest_discovered`,
   `research_business`, `score_business`, `analyze_business`,
   `discover_contacts`, `build_lead_rows` / `export_csv` / `export_json`). It
   never reimplements pipeline logic.
9. **outreach (opt-in, dashboard)** — `handlers/outreach.py` calls
   `app.outreach.service`: `assess` derives evidence-backed weaknesses →
   `generate_drafts` writes drafts (offline template or local Ollama; capped at
   `INFERRED`), auto-filling a recipient only from a named, `VERIFIED`
   contact-discovery address (`rank_contacts` order; `INFERRED` requires the
   operator to set the recipient explicitly) → operator edits/regenerates, sets
   a recipient and approves
   (individually or in bulk), optionally queues → `send_campaign` appends the
   compliance footer and delivers only when
   `LEAD_AGENT_OUTREACH_SENDING_ENABLED=true` **and** the campaign is approved
   and not paused/cancelled/completed, outside quiet hours, respecting per-day
   and per-hour limits, pacing and suppression, with bounded retries; every
   attempt is recorded. A `MARKETING` draft is additionally blocked unless an
   ACTIVE permission (consent) record exists for the recipient
   (`app/outreach/permissions.py` validates the evidence; the requirement fails
   closed). Withdrawing a permission retains the row for audit (`WITHDRAWN`),
   cancels drafts still in review, and blocks further marketing sends — it does
   not itself add a suppression. Sent drafts can be marked replied/bounced
   (suppressing the address). Each send appends a per-recipient **signed,
   expiring** unsubscribe link that carries a keyed digest of the address (never
   the plaintext address) — no PII travels in the URL; a marketing send is blocked
   unless that link is a functional public **HTTPS** URL (a base URL **and** signing
   secret must both be configured — the old `mailto:` fallback and plaintext
   `http:` can never pass). The
   public `GET /unsubscribe/{token}` (confirmation) / `POST /unsubscribe/{token}`
   (apply) route is the one session-unguarded endpoint — the signed capability
   token is its authority; the handler resolves the address from the bound draft
   and re-derives the digest — and calls `service.process_unsubscribe`, which
   suppresses the address, withdraws the marketing permission and cancels pending
   drafts (idempotent).

## Design Invariants

- **Evidence grounding**: every signal carries evidence; AI confidence is capped
  at `INFERRED`. No invented facts. Flagged claims are never silently dropped.
- **SSRF + politeness**: `app/research/fetcher.py` enforces SSRF protections and
  `robots.txt` handling — do not weaken these.
- **No paid APIs**: AI is optional and local/free only (e.g. Ollama /
  OpenAI-compatible endpoint you host); AI is off by default and must not be run
  over the whole dataset without confirming scope and cost.
- **No contact harvesting; gated outreach**: recipients are always
  operator-supplied. Sending is off by default and requires both
  `LEAD_AGENT_OUTREACH_SENDING_ENABLED=true` and an approved campaign; the
  default provider (`fake`) performs no network I/O. **Marketing** drafts also
  require a recorded, reviewable permission (consent): `outreach_require_permission`
  defaults on and fails closed, and `MARKETING` is the conservative default
  purpose. Permission evidence is operator-attested (a recognized basis plus an
  evidence reference, its source and the recording operator) and is not
  independently verified. Every marketing send must carry a functional public
  unsubscribe link (signed, expiring, per-recipient, carrying only a keyed
  address digest — no PII): a missing/invalid base URL
  or signing secret blocks the send, and the link is never a non-functional
  `mailto:`. Do not weaken the compliance/suppression/permission/unsubscribe
  checks in `app/outreach/`.
- **Contact evidence semantics**: `VERIFIED` means *observed published* on a
  named source (publication, not deliverability — the evidence string records
  exactly that); pattern/provider suggestions are always `INFERRED` and require
  review; `INVALID` never becomes send-ready. Discovery touches only the
  business's own website (via the shared fetcher) plus an explicitly configured
  external provider — no harvesting or social-graph scraping. Contact
  confidence is kept separate from the business lead score.
- **Grounded sales drafting**: every draft must trace to recorded evidence
  (`evidence_keys` are validated against the brief; fabricated keys are
  rejected), `UNKNOWN` claims are never restated as facts, `scarcity` /
  `social_proof` only fire on real documented input, and approval is bound to
  recipient + subject + body — editing any of them invalidates the approval
  (terminal drafts keep theirs so a send is never replayed).
- **Parameterized SQL only**: all repository access goes through
  `app/database/repository.py`.
- **Deterministic extraction**: regex-based, first match per pattern, with a
  60-character negation-aware context window.

## External Boundaries

| Boundary | Implementation | Notes |
|----------|----------------|-------|
| Geocoding / search | Nominatim + Overpass API (`discovery/overpass.py`) | Retries 408/429/502/503/504 (max 3, 8s backoff) |
| Target websites | `research/fetcher.py` | Identifying UA, crawl delay, same-host crawl, disk cache, injectable resolver |
| Optional AI | `opportunities/ai.py` (`fetch_ai_json` shared transport; `local-only`) | OpenAI-compatible, disabled unless configured, local/free; one transport for opportunities, outreach and sales drafting (budget/cache/local-endpoint rules centralized) |
| Contact external provider | `app/contacts/hunter.py` | Opt-in Hunter domain-search (`LEAD_AGENT_CONTACTS_HUNTER_API_KEY`); unavailable without a key; suggestions recorded `INFERRED` only; fixed HTTPS endpoint, bounded retries, key redacted from logs |
| Email delivery (outreach) | `app/outreach/providers.py` | Default `fake` (no network); `smtp` only when configured **and** sending enabled + campaign approved. STARTTLS uses a verifying `ssl.create_default_context()` (certificate + hostname checked). Never logs body/credentials. |
| Public unsubscribe | `app/dashboard/handlers/unsubscribe.py` | Signed `GET/POST /unsubscribe/{token}`; the token carries a keyed address digest (no PII) and resolves the recipient from the bound draft. Requires a public **HTTPS** base URL + signing secret, and public hosting/reverse-proxy in front of it (an operator prerequisite); the `/unsubscribe/{token}` path is redacted from the access log. Returns `503` until a secret is configured; never redirects. |
| Browser (dashboard SPA) | `app/dashboard/static/` served by `app/dashboard/server.py` | Same-origin only; strict CSP `default-src 'self'` — no inline scripts/styles/handlers |
| LAN clients | `app/dashboard/server.py` (`ThreadingHTTPServer`) | Loopback by default; non-loopback requires a password; `0.0.0.0`/`::` refused unless explicitly allowed |
| Filesystem | `data/` (SQLite), reports/exports, `data/dashboard/jobs.db` | `data/` is user test output — never modify; the dashboard's job DB is additive under `data/dashboard/` |

## Extension Points

- Add a discovery provider via `app/discovery/registry.py` (implement the
  `DiscoveryProvider` protocol from `base.py`).
- Add a contact provider via `app/contacts/registry.py` (implement the
  `ContactProvider` protocol from `contacts/base.py`); registry built-ins are
  `website` and `hunter`.
- Tune scoring/categories/packages by editing the JSON under
  `app/config/defaults/` — no code change required.
- Swap the AI backend by pointing `ai.py` at a different OpenAI-compatible base
  URL (still local/free).
- Add a dashboard API route by adding a module under `app/dashboard/handlers/`
  that exposes `register(router, app)`; add a background job by adding a
  `JobFunc` to `make_handlers` in `app/dashboard/jobs/handlers.py`.
