# Module Codemap — Lead Agent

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
- `defaults.py` — `load_scoring/load_packages/load_categories/load_signal_rules/load_opportunities(override=None)`, `normalize_category(raw, categories_config=None)`, `load_outreach(override=None)`.
- `defaults/*.json` — `scoring.json`, `packages.json`, `categories.json`, `signal_rules.json`, `opportunities.json`, `outreach.json`.

**Notes**: All tunables are data, not code. `load_dotenv` never overrides real
environment variables. Override path can be passed per loader.

**Dependencies**: stdlib.

---

## app.database — Persistence

**Purpose**: SQLite schema, connection, dedup, and parameterized access.

**Location**: `app/database/`

**Key files**:
- `schema.py` — `SCHEMA_SQL` defining tables `businesses`, `locations`, `sources`, `signals`, `lead_scores`, `opportunities`, `research_outcomes` plus indexes, and the outreach tables `outreach_campaigns`, `outreach_drafts`, `outreach_suppression`, `outreach_permissions`, `outreach_send_attempts`, `outreach_audit`; `SCHEMA_VERSION = 3` (v3 adds `outreach_permissions` and `outreach_drafts.purpose`).
- `db.py` — `Database` (sqlite3 with `Row` factory, `PRAGMA foreign_keys=ON`, idempotent `initialize()`, and a `schema_version` ledger recorded in SQLite `user_version`; refuses a database newer than `SCHEMA_VERSION`). `_migrate()` additively rebuilds a stale `outreach_drafts` in place when a marker column is missing (`follow_up_of`, `purpose`); `outreach_permissions` is created by `CREATE TABLE IF NOT EXISTS`.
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

## app.outreach — Draft-first email outreach (Phase 2, opt-in)

**Purpose**: Turn assessed prospects into reviewed, evidence-grounded cold
emails and deliver them only through an explicitly gated, audited send path.
Consumed by the dashboard API (`handlers/outreach.py`); usable as a library
independently of the CLI, which has no outreach command. No contact harvesting:
recipients are always operator-supplied.

**Location**: `app/outreach/`

**Key files**:
- `models.py` — enums `EligibilityStatus`, `CampaignStatus`, `DraftStatus` (`DRAFT`, `APPROVED`, `REJECTED`, `QUEUED`, `SENT`, `REPLIED`, `BOUNCED`, `FAILED`, `SUPPRESSED`), `SendStatus`, `MessagePurpose` (`MARKETING` / `TRANSACTIONAL`; conservative `MARKETING` default), `PermissionBasis` (`CONSENT`, `INBOUND_REQUEST`, `EXISTING_CUSTOMER`, `CONTRACT`), `PermissionStatus` (`ACTIVE` / `WITHDRAWN`); dataclasses `Weakness`, `ProspectAssessment`, `Campaign`, `Draft` (incl. `edited_at`/`queued_at`/`replied_at`/`bounced_at` and `purpose`), `PermissionRecord`, `SuppressionEntry`, `SendAttempt`, `AuditEvent`.
- `eligibility.py` — `find_weaknesses(...)`, `assess_prospect(...)`, `summarize(...)`; weaknesses only restate stored signals (never invented).
- `drafting.py` — `EmailDrafter` (OpenAI-compatible; local Ollama by default; off unless AI enabled), `render_template_draft` (deterministic offline), `validate_draft`, `ValidationResult`, `DraftContent`; blocks banned phrases, placeholders and ungrounded numeric claims. AI confidence capped at `INFERRED`.
- `compliance.py` — `normalize_email`, `is_valid_email`, `build_unsubscribe_url`, `validate_unsubscribe_url`, `render_footer`, `append_footer`, `check_compliance`, `footer_signature_text`; footer (postal address + signed unsubscribe link) appended at send time. `build_unsubscribe_url` signs a per-recipient, expiring token and refuses to emit anything (returns `""`) unless a *public* **HTTPS** base URL and a signing secret are configured — so `check_compliance` blocks the send instead of emitting the old non-functional `mailto:unsubscribe@localhost` fallback or a plaintext-`http:` link. `validate_unsubscribe_url` rejects placeholders, `mailto:`, non-`https` schemes (including plaintext `http:`), and loopback hosts.
- `tokens.py` — `sign_unsubscribe_token(...)`, `parse_unsubscribe_token(token, secret, now=...)`, `unsubscribe_email_digest(secret, email)`, `UnsubscribeClaims`, `MAX_TOKEN_CHARS`; an HMAC-SHA256, size-bounded, constant-time-verified `v1.<payload>.<signature>` capability binding a keyed address digest (`h`), the draft id (`d`), purpose (`p`) and expiry (`x`). The URL carries **no recipient address**: `handlers/unsubscribe.py` resolves the address from the draft and re-derives the digest (constant-time compare). Fails closed (missing secret, malformed structure, bad signature, wrong types/unknown purpose, expiry).
- `permissions.py` — `permission_evidence_problem(...)`, `MIN_EVIDENCE_CHARS`; permission-evidence quality check (a recognized basis plus a substantive evidence reference, its source, and the recording operator; a bare recipient address is rejected). Fails closed; the send-time enforcement lives in `service.py`.
- `providers.py` — `OutgoingMessage`, `SendResult` (with `retryable`), `EmailProvider` (ABC), `FakeEmailProvider` (default, no network), `SmtpEmailProvider` (STARTTLS with a verifying `ssl.create_default_context()` — server certificate and hostname are checked; classifies transient vs permanent failures; never logs body/credentials), `build_provider(settings)`.
- `store.py` — `OutreachStore`; parameterized SQL over the `outreach_*` tables (`update_draft_content`, `queue_campaign`, `has_sent_attempt`, `count_sent_hour`, multi-status `list_drafts`, plus permission CRUD `record_permission`, `get_permission`, `get_active_permission`, `withdraw_permission`, `list_permissions`).
- `service.py` — orchestration: `assess`, `create_campaign`, `approve_campaign`, `set_campaign_status`, `queue_campaign`, `generate_drafts`, `edit_draft`, `regenerate_draft`, `approve_draft`, `reject_draft`, `bulk_review`, `mark_replied`, `mark_bounced`, `import_recipient`, `record_permission`, `withdraw_permission`, `permission_active`, `has_marketing_permission`, `suppress_recipient`, `process_unsubscribe` (with `UnsubscribeResult`), `compose_outgoing`, `send_campaign`.

**Send gating** (`send_campaign`): campaign exists → approved → not
`PAUSED`/`CANCELLED`/`COMPLETED` → outside quiet hours → `LEAD_AGENT_OUTREACH_SENDING_ENABLED=true`
→ per-draft preflight (recipient present, not suppressed, not terminal, and —
for a `MARKETING` draft — an ACTIVE permission record exists) → per-day limit →
per-hour limit → footer + compliance (sender identity, postal address, and a
functional public unsubscribe link — a missing/invalid one blocks the send) →
pacing → `provider.send` with
exponential-backoff retry on transient failures. A blocked draft records a
`BLOCKED` attempt (a suppressed draft is also marked `SUPPRESSED`); every attempt
is recorded in `outreach_send_attempts`; sent drafts marked `SENT`,
duplicates/terminal drafts recorded as `SKIPPED` (idempotent re-send).

**Lifecycle**: drafts can be edited or regenerated (both revalidate and return
to `DRAFT`, clearing approval); reviewed in bulk; approved drafts queued;
`SENT` drafts marked `REPLIED`/`BOUNCED` (terminal, suppresses the address).
`outreach_drafts` gained `edited_at`/`queued_at`/`replied_at`/`bounced_at`,
`step`/`follow_up_of`/`due_at` and `purpose`; `Database._migrate()` upgrades
pre-existing databases in place (additive rebuild, idempotent).

**Permission vs suppression**: a *permission* (`outreach_permissions`) is
recorded, reviewable consent for one `(email, purpose)`; it gates `MARKETING`
sends and is retained (`WITHDRAWN`) rather than deleted. Withdrawal marks the
record `WITHDRAWN`, cancels drafts still in review (`DRAFT` → `REJECTED`), and
blocks further marketing sends — it does not itself add a suppression.
*Suppression* (`outreach_suppression`) is a separate do-not-contact list checked
for every purpose ahead of permission; it is added by `suppress_recipient`
(opt-out), reply or bounce, and cancels pending follow-ups. Re-recording a
permission reactivates a withdrawn record (fresh consent).

**Opt-out intake**: a recipient opts out through the signed link at
`GET/POST /unsubscribe/{token}` (`handlers/unsubscribe.py`).
`service.process_unsubscribe` suppresses the address, withdraws the matching
marketing permission (idempotent and never re-creating it) and cancels pending
drafts, including scheduled follow-ups. Because suppression is global and
checked ahead of permission, `send_campaign` blocks the address for every
purpose at send time; removing the suppression does **not** restore a withdrawn
permission (and neither replies nor bounces ever do).

**Evidence limitation**: permission evidence is *operator-attested* — the schema
requires a recognized basis and a reviewable evidence reference + source +
recorder (`permissions.py`), but the substance of that evidence is not
independently verified by the system.

**Dependencies**: `app.models`, `app.config`, `app.database`, `app.opportunities.ai`; stdlib `smtplib`, `email`.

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

## app.dashboard — Local web dashboard (additive operator surface)

**Purpose**: A local, stdlib-only web dashboard (HTTP server + JSON API +
zero-build SPA) over the existing engine. It reuses the engine services and
never reimplements pipeline logic.

**Location**: `app/dashboard/`

**Key files**:
- `__init__.py` — `__version__` (`"0.1.0"`).
- `config.py` — `DashboardSettings.from_env`, `ANY_BIND_HOSTS`; bind/auth/session/job settings (all env-configurable).
- `__main__.py` — `python -m app.dashboard` entrypoint: `_parse_args`, `build_settings`, `main` (bind guard → server → shutdown).
- `app.py` — `DashboardApp` wiring router/security/jobs/static; `SESSION_COOKIE = "la_session"`; `guard(handler, csrf=...)`, `csrf_ok`, `handle`.
- `server.py` — `DashboardHTTPServer` (`ThreadingHTTPServer`) + `_Handler` (`BaseHTTPRequestHandler`); sets CSP + security headers; maps unhandled errors to a generic 500.
- `http.py` — `Request` (`Request.build`, query/cookie/JSON parsing), `Response` (`json` / `text` / `html` / `raw` / `error` / …).
- `router.py` — `Router` / `Route` / `Handler`; regex `{param}` routing with 404/405 and a static-file fallback.
- `security.py` — `hash_password` / `verify_password`, `constant_time_eq`, `Session` / `SessionStore`, `RateLimiter`, `BindGuardError` / `check_bind`, session cookie build/clear, `same_origin`.
- `engine.py` — `open_engine(...)`: a fresh per-request `Repository` with WAL + `busy_timeout` (thread-safe; the engine is unchanged).
- `queries.py` — dashboard read-only, parameterized SQL + `MAX_PAGE_SIZE` (writes never happen here).
- `services.py` — view models `overview`, `business_list`, `business_detail`, `health`, `probe_ai` (lazily imports `requests` only inside `probe_ai`).
- `static.py` — `StaticFiles`, `content_type_for`, `STATIC_DIR`; SPA fallback + traversal protection.
- `json_utils.py` — `to_jsonable` (dataclass/enum/`Path` → JSON-safe).
- `jobs/` — `model.py` (`Job`, `JobStatus`), `store.py` (`JobStore`, own SQLite DB at `data/dashboard/jobs.db`), `runner.py` (`JobRunner`, `JobContext`, `JobFunc`), `handlers.py` (`make_handlers`: discover/research/score/analyze wrappers over engine services), `__init__.py`.
- `handlers/` — `auth.py` (session/login/logout), `data.py` (health/overview/businesses/business/config/ai-status/providers), `jobs.py` (list/get/cancel), `actions.py` (discovery/research/score/analyze/export), `outreach.py` (outreach campaigns/drafts/suppression/permissions/config), `unsubscribe.py` (the public, token-authenticated `/unsubscribe/{token}` opt-out page — intentionally *not* session-guarded); `__init__.py` exposes `register_routes`.
- `static/` — `index.html` (SPA shell with 7-item sidebar; external `<script>`/`<link>` only), `styles.css` (light-theme design tokens: violet accent, gray dividers, semantic status colors), `app.js` (zero-build hash-router SPA).

**API routes** (all JSON unless noted):
- Auth — `GET /api/auth/session`, `POST /api/auth/login`, `POST /api/auth/logout`.
- Data (GET, protected, no CSRF) — `/api/health`, `/api/overview`, `/api/businesses`, `/api/businesses/{id}`, `/api/config`, `/api/ai/status`, `/api/providers`.
- Jobs — `GET /api/jobs`, `GET /api/jobs/{id}`, `POST /api/jobs/{id}/cancel`.
- Actions (POST, protected + CSRF + same-origin) — `/api/discovery`, `/api/research`, `/api/score`, `/api/analyze`, `/api/businesses/{id}/score`, `/api/businesses/{id}/analyze`; plus `GET /api/export`.
- Outreach — `GET /api/outreach/config`, `GET/POST /api/outreach/campaigns`, `GET /api/outreach/campaigns/{id}`, `POST /api/outreach/campaigns/{id}/approve`, `POST /api/outreach/campaigns/{id}/status`, `POST /api/outreach/campaigns/{id}/queue`, `POST /api/outreach/campaigns/{id}/drafts`, `POST /api/outreach/campaigns/{id}/send`, `GET /api/outreach/drafts/{id}`, `POST /api/outreach/drafts/{id}/recipient`, `POST /api/outreach/drafts/{id}/edit`, `POST /api/outreach/drafts/{id}/regenerate`, `POST /api/outreach/drafts/{id}/approve`, `POST /api/outreach/drafts/{id}/reject`, `POST /api/outreach/drafts/{id}/reply`, `POST /api/outreach/drafts/{id}/bounce`, `POST /api/outreach/drafts/bulk`, `GET/POST/DELETE /api/outreach/suppression`, `GET/POST/DELETE /api/outreach/permissions`. Adapter over `app.outreach.service`; sending gated by env + campaign approval + quiet hours + hourly/daily limits + a functional unsubscribe link + (for marketing) a recorded permission.
- Unsubscribe (public, **no session, no CSRF**) — `GET /unsubscribe/{token}` renders a confirmation page only; `POST /unsubscribe/{token}` applies the opt-out (`service.process_unsubscribe`). The signed, expiring token is the capability; the route returns `503` until a signing secret is configured and never redirects.

**Security**: stdlib session cookies + per-session CSRF. Loopback binds get a
no-password auto-session (CSRF still enforced); non-loopback requires a
password; `0.0.0.0`/`::` is refused unless explicitly allowed **and** a password
is set. Strict CSP (`default-src 'self'`) means the frontend has no inline
scripts/styles/handlers. GET is protected and needs no CSRF; POST needs CSRF +
same-origin. The single exception is the public `GET/POST /unsubscribe/{token}`
route, which is capability-token authenticated (not cookie/session) by design.
Otherwise, do not expose the dashboard on the public internet.

**Notes**: Single-business score and rule-analyze run synchronously; AI analyze
and all bulk operations submit background jobs (HTTP 202). Jobs persist in a
separate SQLite DB (`data/dashboard/jobs.db`) so the engine schema is untouched.

**Dependencies**: `app.config`, `app.database`, `app.discovery`, `app.research`,
`app.scoring`, `app.opportunities`, `app.outreach`, `app.exporters`, `app.models`,
`app.logging_utils`; stdlib `http.server`, `sqlite3`, `threading`. `requests` is
imported lazily inside `probe_ai` only.

---

## cross-cutting

- `app/logging_utils.py` — `configure_logging(verbosity=0)`, `get_logger(name)`.
