# Module Codemap — Lead Agent (Phase 1)

Module-by-module reference: purpose, location, key files, public API, and
dependencies. Signatures shown are the source's real entry points.

---

## app.models — Shared contracts

**Purpose**: Dataclasses and enums used across every layer.

**Location**: `app/models.py`

**Exports**:
- `Confidence(StrEnum)` — `UNKNOWN`, `INFERRED`, `VERIFIED` (ordered; never upgraded past evidence).
- `SignalCategory(StrEnum)` — signal groupings used by extraction/scoring.
- `Classification(StrEnum)` — lead classes (e.g. hot/warm/cold) from scoring.
- `AnalysisType(StrEnum)` — analysis kinds.
- `SourceRecord`, `Business`, `Location`, `Signal`, `ScoreContribution`, `LeadScore`, `Opportunity`, `ResearchOutcome` — persistence/domain records.
- `to_dict(obj)` — convert a record to a plain dict.

**Dependencies**: stdlib only.

---

## app.config — Settings and tunable defaults

**Purpose**: Load environment settings (`.env`, no override) and JSON defaults.

**Location**: `app/config/`

**Key files**:
- `settings.py` — `load_dotenv(path, environ=None)`, `Settings`, `Settings.from_env`, `_get_bool/_get_int/_get_float/_get_str`.
- `defaults.py` — `load_scoring/load_packages/load_categories/load_signal_rules/load_opportunities(override=None)`, `normalize_category(raw, categories_config=None)`.
- `defaults/*.json` — `scoring.json`, `packages.json`, `categories.json`, `signal_rules.json`, `opportunities.json`.

**Notes**: All tunables are data, not code. `load_dotenv` never overrides real
environment variables. Override path can be passed per loader.

**Dependencies**: stdlib.

---

## app.database — Persistence

**Purpose**: SQLite schema, connection, dedup, and parameterized access.

**Location**: `app/database/`

**Key files**:
- `schema.py` — `SCHEMA_SQL` defining tables `businesses`, `locations`, `sources`, `signals`, `lead_scores`, `opportunities`, `research_outcomes` plus indexes.
- `db.py` — `Database` (sqlite3 with `Row` factory, `PRAGMA foreign_keys=ON`, idempotent `initialize()`).
- `dedup.py` — `normalize_name/normalize_domain/normalize_phone/phone_last10/normalize_address`, `match_keys(business)`, `find_existing_id(connection, keys)`.
- `repository.py` — `Repository`, `utc_now()`, and row mappers; `upsert_business` and all reads/writes use parameterized SQL.

**Dependencies**: `app.models`, stdlib `sqlite3`.

---

## app.discovery — Find businesses by area

**Purpose**: Query providers for businesses in an area and ingest them.

**Location**: `app/discovery/`

**Key files**:
- `base.py` — `DiscoveryRequest`, `DiscoveredBusiness`, `DiscoveryProvider` (Protocol), `to_business`, `ingest_discovered(...)`.
- `registry.py` — `known_providers()`, `get_provider(name, settings=None)`; built-ins `overpass`, `fixture`.
- `overpass.py` — `OverpassProvider`, `resolve_area`, `build_overpass_query`, `parse_overpass`, clustering + haversine helpers. Nominatim + Overpass, retries 408/429/502/503/504.
- `fixture.py` — `FixtureProvider` for offline/deterministic runs.
- `classification.py` — `classify_osm_tags`, `is_retail`, `classify_business_type`, `classification_tags`; tunable via `categories.json`.

**Dependencies**: `app.database`, `app.config`, `app.models`.

---

## app.research — Polite website fetching

**Purpose**: Fetch a business website's pages safely and turn HTML into text.

**Location**: `app/research/`

**Key files**:
- `fetcher.py` — `WebsiteFetcher`, `FetchedPage`, `FetchOutcome`, `normalize_url`, `is_public_ip`, `BlockedTargetError`, `_SsrfGuardAdapter`. Enforces robots.txt, identifying UA, crawl delay, same-host crawl, disk cache, max 5 redirects, injectable resolver.
- `text.py` — `html_to_text(html)`, `extract_links(base_url, html)`, `_HtmlScanner` (stdlib `HTMLParser`).
- `service.py` — `research_business(...)`, `ResearchResult`, `_research_website(...)`; writes outcomes `success` / `no_extractable_text` / `failure` / `skipped_no_website`.

**Security**: SSRF protections and `robots.txt` handling here are load-bearing —
do not weaken (see `AGENTS.md`).

**Dependencies**: `app.database`, `app.models`, `app.config`, stdlib `http`.

---

## app.extraction — Evidence-grounded signals

**Purpose**: Deterministically extract signals from page text.

**Location**: `app/extraction/extractor.py`

**Exports**:
- `extract_signals(...)`, `metadata_signals(...)`, `_negation_active(prefix)`.

**Notes**: Regex-based, first match per pattern, negation-aware with a
60-character (`EVIDENCE_CONTEXT_CHARS`) context window. Every signal carries
evidence.

**Dependencies**: `app.models`, `app.config`.

---

## app.scoring — Signals → score

**Purpose**: Convert signals to facts, points, and a classification.

**Location**: `app/scoring/engine.py`

**Exports**:
- `Fact`, `build_facts(...)`, `classify(total, scoring_config)`, `compute_score(...)`, `score_business(...)`, `_round_half_up`.

**Notes**: Confidence ladder `UNKNOWN < INFERRED < VERIFIED`; scores are never
promoted beyond their supporting evidence.

**Dependencies**: `app.models`, `app.config`, `app.database`.

---

## app.opportunities — Rules, optional AI, packages

**Purpose**: Derive opportunities, optionally enrich with local AI, and pick a
package tier.

**Location**: `app/opportunities/`

**Key files**:
- `rules.py` — `AnalysisContext`, `analyze_rules(context)`.
- `analyze.py` — `build_context(...)` (re-scores stale records), `analyze_business(..., use_ai=False)`.
- `ai.py` — `AIAnalyzer`, `AiCallBudget`, `_is_local_endpoint`; OpenAI-compatible, **off by default**, confidence capped at `INFERRED`, citation-requiring system prompt.
- `grounding.py` — `validate_claims(...)`; checks citation, non-contradiction and support; flagged claims are never silently dropped.
- `packages.py` — `PackageChoice`, `select_package(...)`, `_requirements_met`, `_condition_met`; combinators `min_locations`, `min_total_score`, `min_complexity`; tiers from `packages.json` (basic / multi_location / enterprise) and `value_estimates`.

**Dependencies**: `app.scoring`, `app.database`, `app.config`, `app.models`.

---

## app.exporters — Operator output

**Purpose**: Turn stored leads into rows and write files.

**Location**: `app/exporters/`

**Key files**:
- `leads.py` — `build_lead_rows(repository, limit=None)` with `ROW_COLUMNS`.
- `csv_exporter.py` — `export_csv(rows, path)`.
- `json_exporter.py` — `export_json(rows, path)`.

**Dependencies**: `app.models`, `app.database`.

---

## app.cli — Command surface

**Purpose**: Argparse entry point wiring the pipeline together.

**Location**: `app/cli/main.py` (invoked by `main.py`)

**Exports**:
- `main(argv=None, *, settings=None) -> int` — returns exit code `0` ok, `1` failure, `2` usage error.
- `_build_parser()`, `_dispatch(args, settings)`, `_open_repository(settings)`, `_targets(args, repository)`.
- Commands: `_cmd_discover`, `_cmd_research`, `_cmd_score`, `_cmd_analyze`, `_cmd_show`, `_cmd_export`, `_cmd_packages`.

**Dependencies**: every package above.

---

## cross-cutting

- `app/logging_utils.py` — `configure_logging(verbosity=0)`, `get_logger(name)`.
