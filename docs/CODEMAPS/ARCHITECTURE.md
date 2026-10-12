# Architecture Codemap — Lead Agent (Phase 1)

High-level overview of the Lead Agent system: a local, single-user Python/SQLite
engine for B2B lead **discovery, research, scoring, analysis and export** for
appointment-based businesses (US/UK). It is driven by a CLI and by an optional
local web dashboard over the same engine. No messaging and no contact
harvesting — everything runs on the operator's machine.

For a visual render of this same system see the finalized Archify artifact at
`.archify/architecture-lead-agent-20261012-091403/lead-agent-architecture.html`
(local, gitignored generated output — regenerate per `docs/TOOLING.md`).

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
| Config | `app/config/` | Load environment settings and JSON defaults (scoring, packages, categories, signal rules, opportunities) |
| Persistence | `app/database/` | SQLite schema, connection, dedup keys, parameterized repository |
| Discovery | `app/discovery/` | Find businesses by area (Overpass/Nominatim) or fixtures; classify categories; ingest |
| Research | `app/research/` | Polite website fetching (robots.txt, rate limit, SSRF guards), HTML text extraction |
| Extraction | `app/extraction/` | Deterministic, evidence-grounded signal extraction from page text |
| Scoring | `app/scoring/` | Turn signals into facts, points and a classification with capped confidence |
| Opportunities | `app/opportunities/` | Rules engine, optional local AI analysis, grounding validation, package selection |
| Exporters | `app/exporters/` | Build lead rows and write CSV/JSON |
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
5. **show / export** — `leads.build_lead_rows` + `csv_exporter` / `json_exporter`
   produce operator output; `packages` writes value estimates.
6. **dashboard (parallel surface)** — the browser SPA calls `/api/*`;
   `DashboardApp` enforces session + CSRF and dispatches to read handlers
   (`open_engine` + `queries`) or submits bulk work to `JobRunner`, whose job
   handlers call the same engine services (`ingest_discovered`,
   `research_business`, `score_business`, `analyze_business`, `build_lead_rows`
   / `export_csv` / `export_json`). It never reimplements pipeline logic.

## Design Invariants

- **Evidence grounding**: every signal carries evidence; AI confidence is capped
  at `INFERRED`. No invented facts. Flagged claims are never silently dropped.
- **SSRF + politeness**: `app/research/fetcher.py` enforces SSRF protections and
  `robots.txt` handling — do not weaken these.
- **No paid APIs / no outreach**: AI is optional and local/free only (e.g.
  Ollama / OpenAI-compatible endpoint you host); AI is off by default and must
  not be run over the whole dataset without confirming scope and cost.
- **Parameterized SQL only**: all repository access goes through
  `app/database/repository.py`.
- **Deterministic extraction**: regex-based, first match per pattern, with a
  60-character negation-aware context window.

## External Boundaries

| Boundary | Implementation | Notes |
|----------|----------------|-------|
| Geocoding / search | Nominatim + Overpass API (`discovery/overpass.py`) | Retries 408/429/502/503/504 (max 3, 8s backoff) |
| Target websites | `research/fetcher.py` | Identifying UA, crawl delay, same-host crawl, disk cache, injectable resolver |
| Optional AI | `opportunities/ai.py` | OpenAI-compatible, disabled unless configured, local/free |
| Browser (dashboard SPA) | `app/dashboard/static/` served by `app/dashboard/server.py` | Same-origin only; strict CSP `default-src 'self'` — no inline scripts/styles/handlers |
| LAN clients | `app/dashboard/server.py` (`ThreadingHTTPServer`) | Loopback by default; non-loopback requires a password; `0.0.0.0`/`::` refused unless explicitly allowed |
| Filesystem | `data/` (SQLite), reports/exports, `data/dashboard/jobs.db` | `data/` is user test output — never modify; the dashboard's job DB is additive under `data/dashboard/` |

## Extension Points

- Add a discovery provider via `app/discovery/registry.py` (implement the
  `DiscoveryProvider` protocol from `base.py`).
- Tune scoring/categories/packages by editing the JSON under
  `app/config/defaults/` — no code change required.
- Swap the AI backend by pointing `ai.py` at a different OpenAI-compatible base
  URL (still local/free).
- Add a dashboard API route by adding a module under `app/dashboard/handlers/`
  that exposes `register(router, app)`; add a background job by adding a
  `JobFunc` to `make_handlers` in `app/dashboard/jobs/handlers.py`.
