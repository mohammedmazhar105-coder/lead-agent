# Architecture Codemap — Lead Agent (Phase 1)

High-level overview of the Lead Agent system: a local, single-user Python/SQLite
CLI for B2B lead **discovery, research, scoring, analysis and export** for
appointment-based businesses (US/UK). There is no server, no messaging, and no
contact harvesting — everything runs on the operator's machine.

For a visual render of this same system see the finalized Archify artifact at
`.archify/architecture-lead-agent-20261012-091403/lead-agent-architecture.html`
(local, gitignored generated output — regenerate per `docs/TOOLING.md`).

## System Shape

```
operator (CLI user)
      │  runs:  python main.py <command> [options]
      ▼
   app/cli/main.py  ──────────────────────────────────────────────┐
      │  argparse, exit 0 (ok) / 1 (failure) / 2 (bad usage)     │
      ▼                                                          │
   ┌──────────────────────── pipeline ────────────────────────┐  │
   │ discover → research → score → analyze → show/export      │  │
   └──────────────────────────────────────────────────────────┘  │
      │                                                          │
      ▼                                                          ▼
   SQLite (data/lead_agent.db)                          reports/ + exports/
```

## Layers and Responsibilities

| Layer | Package | Responsibility |
|-------|---------|----------------|
| Entry point | `main.py` → `app/cli/main.py` | Parse args, wire services, run one command, map errors to exit codes |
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
| Filesystem | `data/` (SQLite), reports/exports | `data/` is user test output — never modify |

## Extension Points

- Add a discovery provider via `app/discovery/registry.py` (implement the
  `DiscoveryProvider` protocol from `base.py`).
- Tune scoring/categories/packages by editing the JSON under
  `app/config/defaults/` — no code change required.
- Swap the AI backend by pointing `ai.py` at a different OpenAI-compatible base
  URL (still local/free).
