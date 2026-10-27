# File Codemap — Lead Agent

Directory and file reference. Paths are relative to the repository root.

## Top Level

```
lead-agent/
├── main.py                  # Entry script → app.cli.main.main
├── pyproject.toml           # Deps + pytest / ruff / mypy config
├── README.md                # Product overview
├── AGENTS.md                # Agent working rules
├── app/                     # Application package (below)
├── tests/                   # Pytest suite
├── data/                    # SQLite DB + user output (NEVER modify)
├── docs/                    # Reports + CODEMAPS
├── skills/                  # ECC skills (not imported by app)
├── .agents/                 # Archify skill/CLI (local tooling)
└── .opencode/               # opencode config, agents, commands, plugins (V2 API)
```

## app/

```
app/
├── __init__.py
├── models.py                # Enums + dataclasses shared across layers
├── profile.py               # build_business_profile(): read-only, evidence-classified view over existing rows
├── logging_utils.py         # configure_logging(), get_logger()
├── cli/
│   ├── __init__.py
│   └── main.py              # argparse parser, dispatch, one fn per command
├── dashboard/               # Additive local web UI + JSON API (stdlib only)
│   ├── __init__.py          # __version__
│   ├── __main__.py          # python -m app.dashboard entrypoint + bind guard
│   ├── config.py            # DashboardSettings.from_env, ANY_BIND_HOSTS
│   ├── app.py               # DashboardApp: router, guards, sessions, jobs
│   ├── server.py            # DashboardHTTPServer + CSP/security headers
│   ├── http.py              # Request.build / Response
│   ├── router.py            # Router / Route (regex {param} routing)
│   ├── security.py          # password/session/CSRF/rate-limit/bind guard
│   ├── engine.py            # open_engine: per-request WAL Repository
│   ├── queries.py           # read-only parameterized SQL + MAX_PAGE_SIZE
│   ├── services.py          # overview/business_list/business_detail/health/probe_ai
│   ├── static.py            # StaticFiles, content_type_for, STATIC_DIR
│   ├── json_utils.py        # to_jsonable (dataclass/enum/path → JSON)
│   ├── jobs/
│   │   ├── __init__.py
│   │   ├── model.py         # Job, JobStatus
│   │   ├── store.py         # JobStore (SQLite data/dashboard/jobs.db)
│   │   ├── runner.py        # JobRunner, JobContext, JobFunc
│   │   └── handlers.py      # make_handlers (discover/research/score/analyze/contacts)
│   ├── handlers/
│   │   ├── __init__.py      # register_routes
│   │   ├── auth.py          # /api/auth/session|login|logout
│   │   ├── data.py          # /api/health|overview|businesses|config|ai/status|providers
│   │   ├── jobs.py          # /api/jobs, /api/jobs/{id}, /api/jobs/{id}/cancel
│   │   ├── actions.py       # /api/discovery|research|score|analyze|contacts, /api/export
│   │   ├── outreach.py      # /api/outreach/* (campaigns/drafts/suppression/permissions/config + sales-drafts)
│   │   └── unsubscribe.py   # public GET/POST /unsubscribe/{token} (signed-token opt-out)
│   └── static/
│       ├── index.html       # SPA shell, 7-item sidebar (external script/link only)
│       ├── styles.css       # design tokens (light theme, violet accent)
│       └── app.js           # zero-build hash-router SPA
├── config/
│   ├── __init__.py
│   ├── settings.py          # Settings.from_env, load_dotenv (no override)
│   ├── defaults.py          # JSON loaders + normalize_category()
│   └── defaults/
│       ├── categories.json      # Business category mapping
│       ├── opportunities.json   # Opportunity rules config
│       ├── outreach.json        # Outreach drafting/compliance config
│       ├── packages.json        # Package tiers + value_estimates
│       ├── scoring.json         # Points, weights, classification bands
│       └── signal_rules.json    # Regex extraction rules
├── database/
│   ├── __init__.py
│   ├── schema.py            # SCHEMA_SQL (9 engine tables + 7 outreach tables + indexes; SCHEMA_VERSION=7)
│   ├── db.py                # Database (connect, foreign_keys, initialize, schema_version ledger)
│   ├── dedup.py             # Normalizers + match_keys + find_existing_id
│   └── repository.py        # Repository (parameterized SQL), row mappers
├── discovery/
│   ├── __init__.py
│   ├── base.py              # DiscoveryRequest/DiscoveredBusiness/Protocol + ingest_discovered
│   ├── registry.py          # known_providers(), get_provider()
│   ├── selection.py         # resolve_selection() — shared provider/fixture validation
│   ├── overpass.py          # OverpassProvider (Nominatim + Overpass, retries)
│   ├── fixture.py           # FixtureProvider (offline)
│   └── classification.py    # OSM tag → category classification
├── research/
│   ├── __init__.py
│   ├── fetcher.py           # WebsiteFetcher + SSRF guards + robots.txt
│   ├── text.py              # html_to_text(), extract_links()
│   └── service.py           # research_business(), ResearchResult
├── extraction/
│   ├── __init__.py
│   └── extractor.py         # extract_signals(), metadata_signals()
├── scoring/
│   ├── __init__.py
│   └── engine.py            # build_facts(), compute_score(), score_business()
├── opportunities/
│   ├── __init__.py
│   ├── rules.py             # AnalysisContext, analyze_rules()
│   ├── analyze.py           # build_context(), analyze_business()
│   ├── ai.py                # shared AI transport fetch_ai_json + AIAnalyzer (optional, off by default)
│   ├── grounding.py         # validate_claims() — evidence enforcement
│   └── packages.py          # select_package(), PackageChoice
├── exporters/
│   ├── __init__.py
│   ├── leads.py             # build_lead_rows(), ROW_COLUMNS
│   ├── csv_exporter.py      # export_csv()
│   └── json_exporter.py     # export_json()
├── contacts/                # Public-source decision-maker discovery (opt-in external provider)
│   ├── __init__.py
│   ├── base.py              # ContactDiscoveryResult + ContactProvider protocol
│   ├── registry.py          # KNOWN_CONTACT_PROVIDERS (website, hunter), get_provider
│   ├── website.py           # WebsiteContactProvider — reuses research fetcher (SSRF/robots unchanged)
│   ├── hunter.py            # HunterProvider (opt-in, key-gated; suggestions INFERRED only)
│   ├── extract.py           # deterministic extraction; VERIFIED = observed publication only
│   ├── roles.py             # role tiers, effective_tier, rank_contacts
│   └── service.py           # discover_contacts() + freshness + summarize_contacts()
├── outreach/                # Draft-first email outreach (opt-in, dashboard-facing)
│   ├── __init__.py
│   ├── models.py            # enums + dataclasses (Campaign, Draft, assessment...)
│   ├── eligibility.py       # find_weaknesses(), assess_prospect(), summarize()
│   ├── drafting.py          # EmailDrafter, render_template_draft(), validate_draft()
│   ├── compliance.py        # footer, signed unsubscribe URL, normalize_email, check_compliance()
│   ├── tokens.py            # sign/parse unsubscribe tokens + keyed email digest (HMAC-SHA256, no PII in URL)
│   ├── permissions.py       # permission-evidence validation (consent, fails closed)
│   ├── integrity.py         # exact-version SHA-256 approval fingerprint
│   ├── providers.py         # Fake/SmtpEmailProvider, build_provider()
│   ├── store.py             # OutreachStore (parameterized outreach_* SQL; analysis_json; approval binding; outcomes)
│   └── service.py           # assess/campaigns/drafting/review/lifecycle/send/outcomes + process_unsubscribe()
└── sales/                   # Grounded, psychology-aware sales engine (persists via outreach gates)
    ├── __init__.py
    ├── strategy.py          # SalesBrief: OBSERVED/INFERRED/UNKNOWN claims + EvidenceRef + recipient semantics
    ├── principles.py        # PRINCIPLES catalog (guarded scarcity/social_proof), select_principles()
    ├── analysis.py          # SalesAnalysis + validate_analysis (closed schema, real evidence keys)
    ├── drafter.py           # SalesDrafter + validate_sales_draft (banned phrases/word budget/URL allowlist)
    ├── evaluation.py        # deterministic six-dimension draft-review rubric (not an outcome claim)
    └── service.py           # build_brief_for_business(), generate_sales_drafts() via OutreachStore
```

## tests/

```
tests/
├── __init__.py
├── conftest.py                  # Shared fixtures
├── test_cli.py
├── test_config.py
├── test_database.py
├── test_dedup.py
├── test_discovery.py
├── test_exporters.py
├── test_extraction.py
├── test_opportunities.py
├── test_outreach.py             # eligibility/drafting/providers/compliance
├── test_outreach_lifecycle.py   # edit/regen/bulk/queue/status/reply/bounce + send gates
├── test_outreach_followups.py   # follow-up scheduling/state transitions
├── test_outreach_permissions.py # permission record/withdraw/evidence + send gate
├── test_outreach_service.py     # store + send/approve/suppression/audit flows
├── test_outreach_unsubscribe.py # signed-token + opt-out (suppress/withdraw/cancel) tests
├── test_outreach_approval_integrity.py  # exact-version fingerprint lifecycle + send-time failure
├── test_outreach_outcomes.py    # manual booking/attendance/conversion order + no-outcome-on-send
├── test_overpass.py
├── test_profile.py              # derived evidence profile (confidence/gaps/provenance)
├── test_research.py
├── test_scoring.py
├── test_scoring_reachability.py
├── test_cli_contacts.py           # CLI contacts command (targets/force/failure reporting)
├── test_cli_evidence.py           # CLI evidence command (signals + per-fact contributions)
├── test_cli_sales.py              # CLI sales command (dry brief + template draft, --ai gating)
├── test_contacts.py               # extract/roles contract tests (evidence semantics, tiers)
├── test_contacts_service.py       # discover_contacts (freshness/force/providers/runs)
├── test_contacts_providers.py     # website (via fake fetcher) + hunter (key-gated, INFERRED only)
├── test_opportunities_ai_validation.py  # shared AI transport (fetch_ai_json/budget/cache/local rules)
├── test_outreach_contacts.py      # contact prefill (VERIFIED-only) + INVALID refusal + approval invalidation
├── test_sales.py                  # brief/principles/analysis/drafter/service (grounding + honesty gates)
├── test_sales_evaluation.py       # deterministic six-dimension draft-review rubric
├── test_sales_migration.py        # v4→v7 additive outreach_drafts/outcome migrations
├── test_migration_concurrency.py  # BEGIN IMMEDIATE serialization of concurrent migrations
├── test_codemap_refresh.py        # codemap/Archify doc-drift guard
├── test_codemaps_workflow.py      # verify-codemaps + staleness scripts
├── test_mcp_config.py             # MCP server/security config pins
├── test_opencode_plugin_v2.py     # OpenCode V2 plugin/tool contract
├── test_project_policy.py         # denied-skill policy + invariants guard
├── dashboard/                   # dashboard unit + HTTP integration tests
│   ├── conftest.py
│   ├── test_api.py  test_config.py  test_http.py  test_jobs.py
│   ├── test_json_utils.py  test_main.py  test_router.py  test_security.py
│   ├── test_server.py  test_services.py  test_static.py
│   ├── test_contacts_api.py       # /api/contacts + /api/businesses/{id}/contacts (job submission, CSRF)
│   ├── test_outreach_api.py     # outreach API integration tests
│   ├── test_outreach_spa.py     # SPA route/sidebar contract
│   ├── test_sales_api.py        # POST sales-drafts endpoint (grounded drafts, never sends)
│   ├── test_outreach_permissions_api.py  # permission endpoints + CSRF tests
│   └── test_outreach_unsubscribe_api.py  # public /unsubscribe/{token} endpoint tests
└── e2e/                         # Playwright browser tests
    ├── __init__.py
    ├── conftest.py
    └── test_dashboard_e2e.py
```

Run with `.\.venv\Scripts\python.exe -m pytest` (config in `pyproject.toml`,
`testpaths = ["tests"]`).

## Key / Load-Bearing Files

| File | Why it matters |
|------|----------------|
| `app/research/fetcher.py` | SSRF protections + robots.txt — security-critical |
| `app/profile.py` | Read-only profile view; never invents values, `UNKNOWN` stays a gap, timestamps from recorded evidence |
| `app/opportunities/grounding.py` | Enforces evidence grounding; no invented facts |
| `app/opportunities/ai.py` | Optional AI boundary; shared `fetch_ai_json` transport (local-only, budget, cache); capped at `INFERRED` |
| `app/sales/drafter.py` | Sales-draft honesty checks (banned phrases, word budget, URL allowlist, UNKNOWN-as-fact) — do not weaken |
| `app/sales/analysis.py` | Closed-schema AI analysis validation (no fabricated evidence keys/principles) — grounding-critical |
| `app/contacts/extract.py` | Contact evidence semantics: `VERIFIED` only for observed publication; opt-in patterns stay `INFERRED` |
| `app/contacts/website.py` | Reuses `research/fetcher.py` — the SSRF/robots path is shared, not duplicated |
| `app/outreach/store.py` | Approval binding: a recipient change invalidates approval on non-terminal drafts only (never replays a send) |
| `app/database/repository.py` | All SQL is parameterized here |
| `app/database/schema.py` | Single source of truth for the DB schema |
| `app/dashboard/security.py` | Sessions, CSRF and bind guard — dashboard auth-critical |
| `app/outreach/service.py` | Send gating (approval + env + quiet hours + hourly/daily limits + pacing/retry + compliance + marketing-permission) — safety-critical |
| `app/outreach/permissions.py` | Permission-evidence quality (consent, fails closed) — safety-critical |
| `app/outreach/tokens.py` | Unsubscribe capability tokens (HMAC-SHA256, expiring, keyed address digest — no PII in the URL, constant-time verify, fails closed) — safety-critical |
| `app/outreach/compliance.py` | Unsubscribe/footer + suppression enforcement — do not weaken; a missing/invalid public unsubscribe link blocks the send |
| `app/dashboard/handlers/unsubscribe.py` | Public (unguarded) token-authenticated opt-out intake — safety-critical |
| `app/database/db.py` | `Database._migrate()` — additive, idempotent schema upgrades (never drop user data); `schema_version` ledger via SQLite `user_version` |
| `app/config/defaults/*.json` | Tunables — edit here, not in code |

## Generated / Do Not Edit

- `data/` — SQLite database and user test output. Never stage, modify, or delete.
- `.archify/` — Generated Archify diagram + receipts (local, gitignored).
- `export` writes CSV/JSON to the path given on the command line; no fixed repo
  output directory is created by default.

## Tooling Config (`pyproject.toml`)

- **pytest**: `testpaths = ["tests"]`
- **ruff**: `line-length = 100`, target `py313`, rules `E,F,I,B,UP`, excludes `.git`, `.opencode`, `skills`, `data`
- **mypy**: python `3.13`, `files = ["app"]`
