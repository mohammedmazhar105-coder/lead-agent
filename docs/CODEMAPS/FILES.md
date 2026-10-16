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
└── .opencode/               # opencode config, agents, commands, plugins
```

## app/

```
app/
├── __init__.py
├── models.py                # Enums + dataclasses shared across layers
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
│   │   └── handlers.py      # make_handlers (discover/research/score/analyze)
│   ├── handlers/
│   │   ├── __init__.py      # register_routes
│   │   ├── auth.py          # /api/auth/session|login|logout
│   │   ├── data.py          # /api/health|overview|businesses|config|ai/status|providers
│   │   ├── jobs.py          # /api/jobs, /api/jobs/{id}, /api/jobs/{id}/cancel
│   │   ├── actions.py       # /api/discovery|research|score|analyze, /api/export
│   │   ├── outreach.py      # /api/outreach/* (campaigns/drafts/suppression/permissions/config)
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
│   ├── schema.py            # SCHEMA_SQL (7 core tables + 6 outreach tables + indexes; SCHEMA_VERSION=3)
│   ├── db.py                # Database (connect, foreign_keys, initialize, schema_version ledger)
│   ├── dedup.py             # Normalizers + match_keys + find_existing_id
│   └── repository.py        # Repository (parameterized SQL), row mappers
├── discovery/
│   ├── __init__.py
│   ├── base.py              # DiscoveryRequest/DiscoveredBusiness/Protocol + ingest_discovered
│   ├── registry.py          # known_providers(), get_provider()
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
│   ├── ai.py                # AIAnalyzer (optional, off by default)
│   ├── grounding.py         # validate_claims() — evidence enforcement
│   └── packages.py          # select_package(), PackageChoice
├── exporters/
│   ├── __init__.py
│   ├── leads.py             # build_lead_rows(), ROW_COLUMNS
│   ├── csv_exporter.py      # export_csv()
│   └── json_exporter.py     # export_json()
└── outreach/                # Draft-first email outreach (opt-in, dashboard-facing)
    ├── __init__.py
    ├── models.py            # enums + dataclasses (Campaign, Draft, assessment...)
    ├── eligibility.py       # find_weaknesses(), assess_prospect(), summarize()
    ├── drafting.py          # EmailDrafter, render_template_draft(), validate_draft()
    ├── compliance.py        # footer, signed unsubscribe URL, normalize_email, check_compliance()
    ├── tokens.py            # sign/parse unsubscribe tokens + keyed email digest (HMAC-SHA256, no PII in URL)
    ├── permissions.py       # permission-evidence validation (consent, fails closed)
    ├── providers.py         # Fake/SmtpEmailProvider, build_provider()
    ├── store.py             # OutreachStore (parameterized outreach_* SQL)
    └── service.py           # assess/campaigns/drafting/review/lifecycle/send + process_unsubscribe()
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
├── test_outreach_permissions.py # permission record/withdraw/evidence + send gate
├── test_outreach_service.py     # store + send/approve/suppression/audit flows
├── test_outreach_unsubscribe.py # signed-token + opt-out (suppress/withdraw/cancel) tests
├── test_overpass.py
├── test_research.py
├── test_scoring.py
├── test_scoring_reachability.py
├── dashboard/                   # dashboard unit + HTTP integration tests
│   ├── conftest.py
│   ├── test_api.py  test_config.py  test_http.py  test_jobs.py
│   ├── test_json_utils.py  test_main.py  test_router.py  test_security.py
│   ├── test_server.py  test_services.py  test_static.py
│   ├── test_outreach_api.py     # outreach API integration tests
│   ├── test_outreach_permissions_api.py  # permission endpoints + CSRF tests
│   └── test_outreach_unsubscribe_api.py  # public /unsubscribe/{token} endpoint tests
└── e2e/                         # Playwright browser tests
    ├── conftest.py
    └── test_dashboard_e2e.py
```

Run with `.\.venv\Scripts\python.exe -m pytest` (config in `pyproject.toml`,
`testpaths = ["tests"]`).

## Key / Load-Bearing Files

| File | Why it matters |
|------|----------------|
| `app/research/fetcher.py` | SSRF protections + robots.txt — security-critical |
| `app/opportunities/grounding.py` | Enforces evidence grounding; no invented facts |
| `app/opportunities/ai.py` | Optional AI boundary; capped at `INFERRED` |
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
