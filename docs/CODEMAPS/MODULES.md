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
- `EmailStatus(StrEnum)` — `VERIFIED` / `INFERRED` / `UNKNOWN` / `INVALID`; publication evidence semantics for contact discovery (never upgraded past evidence; `VALID` never becomes send-ready).
- `Contact`, `ContactDiscoveryRun` — decision-maker records (identity key `(business_id, name_norm, email_norm)`, `role_tier`, `email_status`, per-contact `confidence`, `evidence`, `source_url`) and per-run discovery audit rows.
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
- `schema.py` — `SCHEMA_SQL` defining tables `businesses`, `locations`, `sources`, `signals`, `lead_scores`, `opportunities`, `research_outcomes`, `contacts`, `contact_discoveries` plus indexes, and the outreach tables `outreach_campaigns`, `outreach_drafts`, `outreach_outcomes`, `outreach_suppression`, `outreach_permissions`, `outreach_send_attempts`, `outreach_audit`; `SCHEMA_VERSION = 7` (v3 adds `outreach_permissions` and `outreach_drafts.purpose`; v4 adds `contacts` / `contact_discoveries`; v5 adds `outreach_drafts.analysis_json`; v6 adds `outreach_drafts.approved_content_hash`; v7 adds `outreach_outcomes` for the manual meeting/outcome trail).
- `db.py` — `Database` (sqlite3 with `Row` factory, `PRAGMA foreign_keys=ON`, idempotent `initialize()`, and a `schema_version` ledger recorded in SQLite `user_version`; refuses a database newer than `SCHEMA_VERSION`). `_migrate()` additively rebuilds a stale `outreach_drafts` in place when a marker column is missing (`follow_up_of`, `purpose`, `analysis_json`, `approved_content_hash`); the check-and-rebuild runs under `BEGIN IMMEDIATE` so concurrent initializers serialize, and `outreach_permissions` / `contacts` / `contact_discoveries` / `outreach_outcomes` are created by `CREATE TABLE IF NOT EXISTS`.
- `dedup.py` — `normalize_name/normalize_domain/normalize_phone/phone_last10/normalize_address`, `match_keys(business)`, `find_existing_id(connection, keys)`.
- `repository.py` — `Repository`, `utc_now()`, and row mappers; `upsert_business` and all reads/writes use parameterized SQL. Contact access: `upsert_contact` (dedup/merge by identity key), `get_contact`, `contacts_for`, `contact_for_email`, `record_contact_run`, `latest_contact_run`.

**Dependencies**: `app.models`, stdlib `sqlite3`.

---

## app.discovery — Find businesses by area

**Purpose**: Query providers for businesses in an area and ingest them.

**Location**: `app/discovery/`

**Key files**:
- `base.py` — `DiscoveryRequest`, `DiscoveredBusiness`, `DiscoveryProvider` (Protocol), `to_business`, `ingest_discovered(...)`.
- `registry.py` — `known_providers()`, `get_provider(name, settings=None)`; built-ins `overpass`, `fixture`.
- `selection.py` — `DiscoverySelection`, `resolve_selection(provider=, fixture=, configured_fixture=)`; the single provider/fixture validation shared by the CLI and the dashboard, so explicit unknown/conflicting selections and unusable fixture files fail identically on both surfaces.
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
- `ai.py` — `AIAnalyzer`, `AiCallBudget`, `fetch_ai_json` (the **shared AI transport**), `parse_ai_json`, `is_local_endpoint`; OpenAI-compatible, **off by default**, confidence capped at `INFERRED`, citation-requiring system prompt. `fetch_ai_json` centralizes local-endpoint rules (no API key for Ollama/LM Studio, `reasoning_effort:"none"` only for local servers), the optional response cache, the hard per-run call budget, and a single retry for unusable output only — other modules (outreach drafting, sales drafting) call it instead of reimplementing transport logic.
- `grounding.py` — `validate_claims(...)`; checks citation, non-contradiction and support; flagged claims are never silently dropped.
- `packages.py` — `PackageChoice`, `select_package(...)`, `_requirements_met`, `_condition_met`; combinators `min_locations`, `min_total_score`, `min_complexity`; tiers from `packages.json` (basic / multi_location / enterprise) and `value_estimates`.

**Dependencies**: `app.scoring`, `app.database`, `app.config`, `app.models`.

---

## app.profile — Derived evidence profile

**Purpose**: Present one business as a structured profile without adding tables
or fetching anything. Every field is classified `VERIFIED`, `INFERRED` or
`UNKNOWN`; a field with no recorded value stays empty and is listed in `gaps`.
No value is ever invented or upgraded, and each populated field carries its
source, evidence and an `observed_at` timestamp taken from the stored record.

**Location**: `app/profile.py`

**Exports**:
- `BusinessProfile`, `ProfileField`, `build_business_profile(repository, business_id)`.

**Coverage**: identity/contact fields from `businesses`, location count,
booking channel and page features (`appointment_model`, `staff_public`,
`services_public`, `hours_public`) from recorded signals, named decision maker
and verified contact e-mail from `contacts`, and the latest research outcome.
Contact confidence is reduced to the contact's e-mail status, so an unchecked
address is `UNKNOWN` here.

**Dependencies**: `app.models`, `app.database`.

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

## app.contacts — Public-source decision-maker discovery

**Purpose**: Identify decision-makers and publicly published contact emails for
*stored* businesses, with strict evidence semantics. No harvesting: sources are
the business's own website (via the shared research fetcher) plus one
explicitly configured external provider. This layer never sends anything and
never upgrades an inference to a fact; contact confidence is kept separate
from the business lead score.

**Location**: `app/contacts/`

**Key files**:
- `base.py` — `ContactDiscoveryResult` (provider result with `reason`: `ok` / `no_website` / `no_domain` / `not_configured` / `failure`, advisory `notes`), `ContactProvider` (Protocol: `name`, `discover(business, *, force)`).
- `registry.py` — `KNOWN_CONTACT_PROVIDERS = ("website", "hunter")`, `known_contact_providers()`, `get_contact_provider(name, settings)`.
- `website.py` — `WebsiteContactProvider`: fetches the business's own pages through `app.research.fetcher.WebsiteFetcher`, so SSRF validation, robots handling, same-host crawling, request delays, response caps and timeouts apply unchanged; extract/merge via `extract.py`.
- `hunter.py` — `HunterProvider` (opt-in Hunter domain-search): only built when `LEAD_AGENT_CONTACTS_HUNTER_API_KEY` is configured; fixed HTTPS endpoint, bounded retries with backoff, quota-friendly single page, key never logged/reacted in messages; domain-search email suggestions are unconfirmed and are therefore recorded `INFERRED`, never `VERIFIED`.
- `extract.py` — deterministic extraction from already-fetched page text: a person is stored when a recognized decision-making title appears next to their name (evidence quotes the window) or an address is attributed to their name; an address is `VERIFIED` only when **observed published** (evidence quotes the surrounding text / mailto link — this verifies publication, not deliverability); `apply_pattern_inference` is an explicit opt-in that yields pattern-derived addresses always `INFERRED` with the observed sample as evidence. Website content is treated as untrusted text (regex-matched, never executed).
- `roles.py` — `_ROLE_PATTERNS` tier map (franchise patterns tested before generic "owner" so *Franchise Owner* → tier 4), `match_role_tier`, `iter_role_matches`, `effective_tier` (a tier-2/3 corporate title sourced off the business's own domain is demoted below local operators for franchise locations), `rank_contacts` (best-first: effective tier, same-domain source match, `VERIFIED` > `INFERRED` > `UNKNOWN` > `INVALID` for *ranking*, named person before generic mailbox, confidence; recency as stable pre-pass).
- `service.py` — `discover_contacts(repository, business_id, settings, *, force=False, providers=None)` → `ContactDiscoveryOutcome`: freshness reuse (`reason="fresh"` when a recent *successful* run exists and `contacts_freshness_seconds` has not elapsed; failed runs stay retryable; manual recheck forces), one failing provider never aborts the run, merge via `repository.upsert_contact` (identity key `(business_id, name_norm, email_norm)`), run recorded via `record_contact_run`; `summarize_contacts` →
`ContactSummary` (`Pending` / `Not Found` / `Found` (≥1 `VERIFIED` address) /
`Inferred` (only `INFERRED` addresses) / `Needs Review` (people/invalid
addresses, no verified email), stale flag, counts).

**Settings** (`app.config.settings`): `contacts_provider` (default `website`),
`contacts_hunter_api_key`, `contacts_freshness_seconds` (default 1 week),
`contacts_pattern_inference` (default off; pattern addresses stay `INFERRED`).

**Dependencies**: `app.config`, `app.database` (repository contact writes),
`app.models`, `app.research` (fetcher — SSRF/robots path shared), `app.outreach.compliance` (`normalize_email`/`is_valid_email`).

---

## app.outreach — Draft-first email outreach (Phase 2, opt-in)

**Purpose**: Turn assessed prospects into reviewed, evidence-grounded cold
emails and deliver them only through an explicitly gated, audited send path.
Consumed by the dashboard API (`handlers/outreach.py`); usable as a library
independently of the CLI, which has no outreach command. No contact harvesting:
recipients are always operator-supplied.

**Location**: `app/outreach/`

**Key files**:
- `models.py` — enums `EligibilityStatus`, `CampaignStatus`, `DraftStatus` (`DRAFT`, `APPROVED`, `REJECTED`, `QUEUED`, `SENT`, `REPLIED`, `BOUNCED`, `FAILED`, `SUPPRESSED`), `SendStatus`, `MessagePurpose` (`MARKETING` / `TRANSACTIONAL`; conservative `MARKETING` default), `PermissionBasis` (`CONSENT`, `INBOUND_REQUEST`, `EXISTING_CUSTOMER`, `CONTRACT`), `PermissionStatus` (`ACTIVE` / `WITHDRAWN`), `AttendanceStatus` (`UNKNOWN`/`ATTENDED`/`NO_SHOW`), `ConversionStatus` (`UNKNOWN`/`CONVERTED`/`NOT_CONVERTED`); dataclasses `Weakness`, `ProspectAssessment`, `Campaign`, `Draft` (incl. `edited_at`/`queued_at`/`replied_at`/`bounced_at`, `purpose`, `recipient_source`, `approved_content_hash` and `analysis` — the grounded sales strategy/analysis metadata persisted to `outreach_drafts.analysis_json`), `DraftOutcome` (manual booking/attendance/conversion with `booked`/`stage`), `PermissionRecord`, `SuppressionEntry`, `SendAttempt`, `AuditEvent`.
- `eligibility.py` — `find_weaknesses(...)`, `assess_prospect(...)`, `summarize(...)`; weaknesses only restate stored signals (never invented).
- `drafting.py` — `EmailDrafter` (OpenAI-compatible; local Ollama by default; off unless AI enabled), `render_template_draft` (deterministic offline), `validate_draft`, `ValidationResult`, `DraftContent`; blocks banned phrases, placeholders and ungrounded numeric claims. AI confidence capped at `INFERRED`.
- `compliance.py` — `normalize_email`, `is_valid_email`, `build_unsubscribe_url`, `validate_unsubscribe_url`, `render_footer`, `append_footer`, `check_compliance`, `footer_signature_text`; footer (postal address + signed unsubscribe link) appended at send time. `build_unsubscribe_url` signs a per-recipient, expiring token and refuses to emit anything (returns `""`) unless a *public* **HTTPS** base URL and a signing secret are configured — so `check_compliance` blocks the send instead of emitting the old non-functional `mailto:unsubscribe@localhost` fallback or a plaintext-`http:` link. `validate_unsubscribe_url` rejects placeholders, `mailto:`, non-`https` schemes (including plaintext `http:`), and loopback hosts.
- `tokens.py` — `sign_unsubscribe_token(...)`, `parse_unsubscribe_token(token, secret, now=...)`, `unsubscribe_email_digest(secret, email)`, `UnsubscribeClaims`, `MAX_TOKEN_CHARS`; an HMAC-SHA256, size-bounded, constant-time-verified `v1.<payload>.<signature>` capability binding a keyed address digest (`h`), the draft id (`d`), purpose (`p`) and expiry (`x`). The URL carries **no recipient address**: `handlers/unsubscribe.py` resolves the address from the draft and re-derives the digest (constant-time compare). Fails closed (missing secret, malformed structure, bad signature, wrong types/unknown purpose, expiry).
- `permissions.py` — `permission_evidence_problem(...)`, `MIN_EVIDENCE_CHARS`; permission-evidence quality check (a recognized basis plus a substantive evidence reference, its source, and the recording operator; a bare recipient address is rejected). Fails closed; the send-time enforcement lives in `service.py`.
- `integrity.py` — `draft_content_fingerprint(draft)`; SHA-256 over the canonical normalized recipient, subject, body and purpose. Approval stores it in `Draft.approved_content_hash`; the send preflight recomputes it and fails closed on a missing or stale value, so an approved draft can never send after an edit/regenerate/recipient/purpose change.
- `providers.py` — `OutgoingMessage`, `SendResult` (with `retryable`), `EmailProvider` (ABC), `FakeEmailProvider` (default, no network), `SmtpEmailProvider` (STARTTLS with a verifying `ssl.create_default_context()` — server certificate and hostname are checked; classifies transient vs permanent failures; never logs body/credentials), `build_provider(settings)`.
- `store.py` — `OutreachStore`; parameterized SQL over the `outreach_*` tables (`update_draft_content`, `update_draft_recipient`, `queue_campaign`, `has_sent_attempt`, `count_sent_hour`, multi-status `list_drafts`, `upsert_draft` (persists `analysis_json` and `approved_content_hash`), plus permission CRUD `record_permission`, `get_permission`, `get_active_permission`, `withdraw_permission`, `list_permissions`, and outcome CRUD `get_outcome`, `upsert_outcome`, `list_outcomes`). `_RECIPIENT_TERMINAL_STATUSES` (`SENT`/`REPLIED`/`BOUNCED`/`SUPPRESSED`): `update_draft_recipient` invalidates approval (resets to `DRAFT`, clears `approved_at` and `approved_content_hash`) whenever the address actually changes on a **non-terminal** draft — approval is bound to the exact recipient + subject + body + purpose — while terminal drafts keep their status/approval so a send is never replayed through a recipient edit; re-importing the same address is a no-op.
- `service.py` — orchestration: `assess`, `create_campaign`, `approve_campaign`, `set_campaign_status`, `queue_campaign`, `generate_drafts`, `edit_draft`, `regenerate_draft`, `approve_draft`, `reject_draft`, `bulk_review`, `mark_replied`, `mark_bounced`, `record_booking`, `record_attendance`, `record_conversion`, `import_recipient`, `record_permission`, `withdraw_permission`, `permission_active`, `has_marketing_permission`, `suppress_recipient`, `process_unsubscribe` (with `UnsubscribeResult`), `compose_outgoing`, `send_campaign`. `generate_drafts` pre-fills recipients from contact discovery via `_discovered_recipient` (`contacts.roles.rank_contacts` order — only a named, `VERIFIED` address is auto-used; `INFERRED` must be set explicitly by the operator; `UNKNOWN`/`INVALID` never). `import_recipient` validates the address, refuses an address recorded `INVALID` by contact discovery (when a repository is supplied) outright, and records a `recipient_imported` audit entry carrying `approval_invalidated`.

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
to `DRAFT`, clearing approval and its fingerprint); changing a non-terminal
draft's recipient or purpose also resets it to `DRAFT` (approval binding, see
`store.py`); reviewed in bulk; approved drafts queued; `SENT` drafts marked
`REPLIED`/`BOUNCED` (terminal, suppresses the address). A `SENT`/`REPLIED` draft
can additionally carry one manually recorded outcome row
(`outreach_outcomes`) with ordered booking → attendance → conversion steps; this
is operator-entered evidence only, never inferred from a send/open, and
`UNKNOWN` means not recorded. `outreach_drafts` gained
`edited_at`/`queued_at`/`replied_at`/`bounced_at`,
`step`/`follow_up_of`/`due_at`, `purpose`, `analysis_json` and
`approved_content_hash`; `Database._migrate()` upgrades pre-existing databases
in place (additive rebuild/table creation, idempotent).

**Grounded sales + contact integration**: the `app.sales` path (separate
dashboard endpoint, see `app.sales` below) persists drafts through this same
store — same approvals, same audits (`sales_draft_generated`), same review
lifecycle — recording its business analysis in `analysis_json`; contact
discovery only ever *prefills* a recipient (named + `VERIFIED`), never approves
or sends. Recipients remain operator-supplied for everything else.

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

**Dependencies**: `app.models`, `app.config`, `app.database`, `app.opportunities.ai`, `app.contacts.roles` (recipient ranking); stdlib `smtplib`, `email`.

---

## app.sales — Grounded, psychology-aware sales engine

**Purpose**: Turn *recorded* evidence and contact-discovery results into an
auditable sales brief and a short, honest outreach draft — then persist that
draft through the existing `app.outreach` store, so all review/approval/send
gates are inherited unchanged. Nothing invents facts, upgrades an inference, or
sends email. Reuses `app.opportunities.build_context` for scored context, the
shared AI transport for optional local drafting, and `OutreachStore` for
persistence. Independent of the CLI's `sales` command being a dry preview:
persistence happens only via the outreach campaign path (CLI `sales` never
persists).

**Location**: `app/sales/`

**Key files**:
- `strategy.py` — the brief: `ClaimState` (`OBSERVED` — directly supported by a recorded signal; `INFERRED` — plausible interpretation, never a fact; `UNKNOWN` — must not be claimed), `EvidenceRef` (key + confidence + evidence quote + source URL), `Claim` (`.grounded` = has evidence and is not `UNKNOWN`), `RecipientIdentity` (contact record reference; `.named`), `SalesBrief` (observation/problem/impact/capability claims, recipient + `recipient_state`, selected principles, `unresolved` and `withhold_reasons`, separate `analysis_confidence` vs `contact_confidence`; properties `addressable` (named recipient), `send_ready_recipient` (named + `VERIFIED` + non-empty address — the only auto-fill case), `recipient_requires_review` (`INFERRED`)). `build_sales_brief(business, signals, locations, contacts, *, lead_score, documented_scarcity, authorized_social_proof, outreach_config)` assembles claims via `find_weaknesses` (restates recorded signals only), picks the recipient via `contacts.roles.rank_contacts`, selects principles, and assesses eligibility; `summarize_brief`. The capability claim maps weaknesses to OppleAI capabilities (`_CAPABILITY_BY_WEAKNESS`) so a claim never outruns what the product does.
- `principles.py` — the psychology layer as a *strategy-selection* catalog, never a bag of buzzwords: `PRINCIPLES` with 9 `Principle` entries (`halo_effect`, `authority`, `loss_aversion`, `scarcity` (guarded), `curiosity`, `cognitive_fluency`, `framing`, `social_proof` (guarded), `commitment_autonomy`), `get_principle`, `Selection` (key + auditable rationale), `PrincipleInputs` (`documented_scarcity` / `authorized_social_proof` must be real, operator/config-supplied — never inferred from the prospect's silence), `select_principles(inputs)` (conservative: `cognitive_fluency`/`commitment_autonomy` always; `curiosity`/`framing`/`authority`/`halo_effect`/`loss_aversion` need grounded observation/capability/evidence; guarded ones only on documented input).
- `analysis.py` — structured analysis validation: `SalesAnalysis` (subject/body/observation/problem/capability/evidence_keys/principle_keys/unresolved + confidence capped at `INFERRED`), `validate_analysis(payload, *, brief)` rejects a non-object, unknown or missing fields, empty subject/body, fabricated evidence keys (must exist in the brief), principles outside the controlled catalog or not selected for this brief (a model cannot invent a principle or smuggle in `scarcity`), and an unsupported observation; `analysis_payload(analysis, brief)` (persisted form), `analysis_evidence_text`, `states_for_analysis`.
- `drafter.py` — `SalesDraft` (subject/body/model/confidence/analysis/warnings; `.is_template`), `validate_sales_draft(draft, *, brief, allowed_text)` returning blocking problems: banned manipulative phrases (`_BANNED_PHRASES` — fabricated urgency/losses/competitor claims like "missed bookings", "today only"), body length within the 35–130 word budget (target 50–90), any URL in the body must appear in recorded evidence (no invented sources), and an `UNKNOWN` observation/capability claim must not be restated as a fact. `SalesDrafter` (OpenAI-compatible via the shared `fetch_ai_json` transport, budget-capable, local-only; strict JSON-only system prompt), `generate_sales_draft(brief, settings, *, drafter=None)` (template unless AI enabled; a **failed AI call raises** and is never silently substituted with a template), `choose_drafter(settings) -> str` (model-name chooser), `render_sales_template(brief)` (deterministic offline draft), `word_count`.
- `service.py` — orchestration: `build_brief_for_business(repository, business, settings)` (build_context + `contacts_for` + `load_outreach`), `generate_sales_drafts(store, repository, settings, campaign_id, business_ids, *, drafter=None, budget=None) -> list[SalesDraftResult]` (skips ineligible businesses exactly like the pipeline, records `sales_draft_skipped` audits, builds the brief per business, generates + validates, then `_persist`s through `OutreachStore` — same approval semantics, recipient auto-filled only when `brief.send_ready_recipient`, `analysis` payload stored (→ `outreach_drafts.analysis_json`), `sales_draft_generated` audit), `SalesDraftResult`, `brief_confidence` (the business-analysis confidence, never contact or lead confidence).

**Honesty gates** (enforced here, cannot be bypassed by a model output):
fabricated evidence keys, invented principles, banned phrases, invented URLs,
`UNKNOWN`-as-fact, and word-budget violations all block the draft before it is
offered for review; `documented_scarcity` / `authorized_social_proof` start
empty and are only ever operator/config-supplied.

**Dependencies**: `app.opportunities` (`build_context`, `ai` — shared transport
+ budget), `app.contacts.roles` (`rank_contacts`, `effective_tier`),
`app.outreach` (`store` persistence + approval binding, `drafting.validate_draft`,
`eligibility`, `models`, `service.summarize`), `app.config` (`load_outreach`),
`app.models`, `app.database`.

---

## app.cli — Command surface

**Purpose**: Argparse entry point wiring the pipeline together.

**Location**: `app/cli/main.py` (invoked by `main.py`)

**Exports**:
- `main(argv=None, *, settings=None) -> int` — returns exit code `0` ok, `1` failure, `2` usage error.
- `_build_parser()`, `_dispatch(args, settings)`, `_open_repository(settings)`, `_targets(args, repository)`, `_excerpt(text, limit=120)`, `_target_args(parser)` (`--business-id` / `--all` mutually exclusive).
- Commands: `_cmd_discover`, `_cmd_research`, `_cmd_score`, `_cmd_analyze`, `_cmd_show`, `_cmd_evidence` (`evidence --business-id` — read-only signals + per-fact score contributions), `_cmd_contacts` (`contacts [--business-id|--all] [--force]` — runs `discover_contacts`, one truthful key=value line per business, per-record failures never abort the batch, exit 1 if any failed), `_cmd_sales` (`sales [--business-id|--all] [--ai]` — prints the grounded brief (observation/problem/recipient/principles/withhold reasons) plus a **dry** draft; read-only, nothing persisted or sent; `--ai` uses the local model only when AI is enabled, otherwise notes `ai_disabled` and uses the offline template), `_cmd_export` (`export --format csv|json|both`), `_cmd_packages`.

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
- `jobs/` — `model.py` (`Job`, `JobStatus`), `store.py` (`JobStore`, own SQLite DB at `data/dashboard/jobs.db`), `runner.py` (`JobRunner`, `JobContext`, `JobFunc`), `handlers.py` (`make_handlers`: discover/research/score/analyze/**contacts** wrappers over engine services; the contacts job tallies processed/ok/fresh/skipped/failure/contacts/emails and isolates per-record failures), `__init__.py`.
- `handlers/` — `auth.py` (session/login/logout), `data.py` (health/overview/businesses/business incl. contact-discovery freshness summary/config/ai-status/providers), `jobs.py` (list/get/cancel), `actions.py` (discovery/research/score/analyze/export/**contacts**: `POST /api/contacts` bulk discovery job + `POST /api/businesses/{id}/contacts` manual recheck job, both 202 with a job envelope), `outreach.py` (outreach campaigns/drafts/suppression/permissions/config + the grounded **sales-drafts** endpoint), `unsubscribe.py` (the public, token-authenticated `/unsubscribe/{token}` opt-out page — intentionally *not* session-guarded); `__init__.py` exposes `register_routes`.
- `static/` — `index.html` (SPA shell with 7-item sidebar; external `<script>`/`<link>` only), `styles.css` (light-theme design tokens: violet accent, gray dividers, semantic status colors), `app.js` (zero-build hash-router SPA).

**API routes** (all JSON unless noted):
- Auth — `GET /api/auth/session`, `POST /api/auth/login`, `POST /api/auth/logout`.
- Data (GET, protected, no CSRF) — `/api/health`, `/api/overview`, `/api/businesses`, `/api/businesses/{id}`, `/api/config`, `/api/ai/status`, `/api/providers`.
- Jobs — `GET /api/jobs`, `GET /api/jobs/{id}`, `POST /api/jobs/{id}/cancel`.
- Actions (POST, protected + CSRF + same-origin) — `/api/discovery`, `/api/research`, `/api/score`, `/api/analyze`, `/api/businesses/{id}/score`, `/api/businesses/{id}/analyze`, `/api/contacts` (bulk contact-discovery job), `/api/businesses/{id}/contacts` (manual recheck job, forces unless told otherwise); plus `GET /api/export`.
- Outreach — `GET /api/outreach/config`, `GET/POST /api/outreach/campaigns`, `GET /api/outreach/campaigns/{id}`, `POST /api/outreach/campaigns/{id}/approve`, `POST /api/outreach/campaigns/{id}/status`, `POST /api/outreach/campaigns/{id}/queue`, `POST /api/outreach/campaigns/{id}/drafts`, `POST /api/outreach/campaigns/{id}/send`, `GET /api/outreach/drafts/{id}`, `POST /api/outreach/drafts/{id}/recipient`, `POST /api/outreach/drafts/{id}/edit`, `POST /api/outreach/drafts/{id}/regenerate`, `POST /api/outreach/drafts/{id}/approve`, `POST /api/outreach/drafts/{id}/reject`, `POST /api/outreach/drafts/{id}/reply`, `POST /api/outreach/drafts/{id}/bounce`, `POST /api/outreach/drafts/bulk`, `GET/POST/DELETE /api/outreach/suppression`, `GET/POST/DELETE /api/outreach/permissions`, `POST /api/outreach/campaigns/{id}/sales-drafts` (grounded `app.sales` drafts: builds the evidence brief, validates, persists via `OutreachStore` with the analysis in `analysis_json`; **never sends**; 409 on invalid drafter/payload). Adapter over `app.outreach.service`; sending gated by env + campaign approval + quiet hours + hourly/daily limits + a functional unsubscribe link + (for marketing) a recorded permission.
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
`app.scoring`, `app.opportunities`, `app.contacts` (discovery service for jobs),
`app.sales` (sales-drafts endpoint), `app.outreach`, `app.exporters`,
`app.models`, `app.logging_utils`; stdlib `http.server`, `sqlite3`,
`threading`. `requests` is imported lazily inside `probe_ai` only.

---

## cross-cutting

- `app/logging_utils.py` — `configure_logging(verbosity=0)`, `get_logger(name)`.
