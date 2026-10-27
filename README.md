# Lead Agent

Local B2B **lead discovery, research, scoring and export** for appointment-based
businesses (salons, med spas, wellness studios) in the US and UK.

The core is a Python/SQLite CLI. It discovers businesses, fetches their public
websites politely, extracts evidence-backed signals, scores them, recommends an
automation package and exports the results to CSV/JSON. An optional local
dashboard adds a gated, draft-first outreach workflow over the same engine.

## What it deliberately does NOT do

- **No contact harvesting** — never scrapes personal emails or phone lists for
  outreach. An outreach recipient address must be supplied explicitly by the user.
- **No bulk or automatic sending** — the core CLI has no messaging at all. The
  optional dashboard adds a *draft-first* outreach workflow (see
  [Outreach](#outreachdraft-first-optional)) that is hard-disabled by default and
  only sends after the operator both enables sending and approves each campaign.
- No CAPTCHA/paywall/auth bypass and no aggressive scraping
- No invented facts: every signal carries evidence; confidence is capped at
  `INFERRED` for AI-assisted output (`VERIFIED` / `INFERRED` / `UNKNOWN` only)

## Install

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt -r requirements-dev.txt
copy .env.example .env        # then edit values (never commit .env)
```

## Quick start (offline demo)

```powershell
# 1. Discover businesses from the bundled demo fixture (no network)
python main.py discover --country US --city Austin --fixture examples/demo_fixture.json

# 2. Fetch websites + extract signals (robots.txt respected, rate-limited, cached)
python main.py research --all

# 3. Score from recorded evidence + recommend a package
python main.py score --all
python main.py analyze --all

# 4. Inspect one business
python main.py show --business-id 1

# 5. Export
python main.py export --format both      # writes leads_<timestamp>.csv/.json

# 6. List packages
python main.py packages
```

Real discovery uses OpenStreetMap/Overpass (no API key):

```powershell
python main.py discover --country US --region TX --city Austin --category "med spa" --limit 25
```

## Commands

| Command | Purpose |
|---|---|
| `discover` | Find businesses (`--provider overpass\|fixture`, `--country`, `--city`, `--region`, `--category`, `--limit`, `--fixture`) |
| `research` | Fetch websites and extract signals (`--business-id` or `--all`) |
| `score` | Evidence-based scoring (`--business-id` or `--all`) |
| `analyze` | Rule-based opportunity analysis; `--ai` for AI analysis (opt-in); `--small` uses the smaller local model |
| `show` | Full record for one business (`--business-id`) |
| `export` | CSV/JSON lead export (`--format csv\|json\|both`) |
| `packages` | Automation packages and prices |

Exit codes: `0` success, `1` handled error (message on stderr), `2` usage error.

## How scoring works

Four components × 25 points (fit / complexity / automation / buying intent),
each scaled by evidence confidence (`VERIFIED ×1.0`, `INFERRED ×0.5`,
`UNKNOWN ×0.0`) and capped at 25, then rounded half-up per component.

| Total | Classification |
|---|---|
| 80–100 | HOT |
| 65–79 | WARM |
| 50–64 | POSSIBLE |
| 0–49 | LOW PRIORITY |

All thresholds, weights, category mappings, signal rules and package
requirements live in JSON under `app/config/defaults/` — no magic constants in
code. Override with `LEAD_AGENT_SCORING_FILE`, `LEAD_AGENT_PACKAGES_FILE`,
`LEAD_AGENT_SIGNAL_RULES_FILE`, `LEAD_AGENT_CATEGORIES_FILE`.

## AI (optional, off by default)

AI analysis only runs with **both** `--ai` on the command **and**
`LEAD_AGENT_AI_ENABLED=true`. It is **local-first**: the default endpoint is a
local Ollama server (`http://localhost:11434/v1`, model
`ibm/granite4.2:8b`), so no API key is needed and no data leaves the machine.
Point `LEAD_AGENT_AI_BASE_URL` at any OpenAI-compatible endpoint (OpenAI,
OpenRouter, LM Studio) to use a different backend. AI output is validated
against a strict schema (markdown code fences tolerated), grounded against
recorded signals, and is never allowed to exceed `INFERRED` confidence.
Details:

- `LEAD_AGENT_AI_API_KEY` is required for remote endpoints; local endpoints
  (`localhost`, `127.0.0.1`, `::1`, `.local`) work keyless
- `LEAD_AGENT_AI_MODEL` selects the model (default `ibm/granite4.2:8b`);
  `analyze --ai --small` uses `LEAD_AGENT_AI_SMALL_MODEL` (default
  `llama3.2:3b`) for faster, lower-resource runs
- `LEAD_AGENT_AI_MAX_CALLS` caps AI HTTP calls per `analyze --ai` invocation;
  cache hits do not consume budget
- `LEAD_AGENT_AI_MAX_TOKENS` (default 1024) is the output budget per attempt;
  local endpoints also receive `reasoning_effort=none` so thinking models
  (e.g. Ollama qwen3) do not burn the budget on a reasoning trace
- Unusable AI output (HTTP 200 with empty content, or non-JSON content) is
  retried **once** with the same model, token budget and timeout, then fails
  as a recoverable error; timeouts and HTTP errors are never retried
- `LEAD_AGENT_AI_TIMEOUT` (default 600 s) applies to AI generation, which can
  take minutes on local CPU models
- `LEAD_AGENT_AI_CACHE_ENABLED=true` reuses prior AI responses keyed by a hash
  of the evidence (off by default)
- A failed business logs `analyze_failed ...` to stderr, remaining businesses
  still run, and the command exits 1 — never a silent fallback to rule output

## Local dashboard (optional)

A local web dashboard wraps the same engine — it does **not** replace or modify
the CLI pipeline. It is stdlib-only (no FastAPI/Flask/uvicorn), uses a zero-build
frontend (plain HTML/CSS/JS, no npm), and reuses the exact same discovery,
research, scoring, analysis and export code paths.

```powershell
# binds to 127.0.0.1 by default and opens nothing to the public internet
python -m app.dashboard
```

Behaviour and security:

- **Loopback (default):** no password prompt; a session is created automatically,
  but every state-changing request still requires a same-origin CSRF token.
- **Non-loopback bind** (e.g. `--host 192.168.1.20`): a password must be
  configured (`LEAD_AGENT_DASHBOARD_PASSWORD`, hashed at startup), otherwise
  startup is refused.
- **`0.0.0.0` / `::`** is refused unless `LEAD_AGENT_DASHBOARD_ALLOW_ANY_BIND=true`
  **and** a password is set (loud warning otherwise). Never expose this to the
  public internet.
- Strict CSP (`default-src 'self'`); the SPA loads no inline scripts, styles or
  event handlers.
- Background jobs (bulk score/research/analyze, discovery) run in a separate
  SQLite database at `data/dashboard/jobs.db`; the lead database is untouched.
- AI analysis stays opt-in and local exactly as in the CLI (`LEAD_AGENT_AI_ENABLED`).
- The optional outreach view drafts and sends email through a draft-first,
  explicitly-approved workflow (see below).

See `docs/dashboard/ARCHITECTURE.md` for the full design (routing, security model,
API surface, job model). The default URL is <http://127.0.0.1:8765/>; pass
`--host`/`--port` to change it (a non-loopback bind requires a password).

### Operations and troubleshooting

- **Backup before maintenance.** Stop the dashboard, then copy the engine
  database (`LEAD_AGENT_DB_PATH`, default under `data/`) and
  `data/dashboard/jobs.db`. Do not copy a live WAL database alone; keep the
  `-wal`/`-shm` files together or checkpoint first. Restore by replacing the
  files while the process is stopped.
- **One job runner per jobs database.** `JobStore` takes an OS-level advisory
  lock (`jobs.db.lock`). A second dashboard can read the store but refuses to
  start or recover jobs (the API returns HTTP 409). If the lock cannot be taken,
  the second instance is read-only for jobs; stop the owning instance first.
- **Interrupted jobs.** On startup the owning process marks leftover
  `QUEUED`/`RUNNING` rows `FAILED` with `interrupted by process restart; re-run
  the job`. Terminal jobs are never rewritten. Re-run the job from the UI; do
  not hand-edit status rows.
- **Database is locked.** Connections use WAL and a busy timeout; a persistent
  lock usually means another process (or a second dashboard) is holding the
  jobs database or a long write. Stop the other process and retry; never delete
  the database to clear it.
- **Sending/outreach problems.** `GET /api/outreach/config` shows the
  non-secret effective settings. Sends are expected to block while
  `LEAD_AGENT_OUTREACH_SENDING_ENABLED=false`, the provider is `fake`, the
  campaign is not approved, the sender/postal/unsubscribe settings are missing,
  the recipient is suppressed, or the approved content fingerprint is stale.
  Fix the cause and re-approve; do not bypass the gates.
- **Local `.env` drift.** Settings come from the environment at startup. Do not
  edit `.env` from automation; change it deliberately and restart.
- **Test and quality gates.** See the commands in `AGENTS.md`:
  `python -m pytest`, `ruff check app tests`, `mypy app`, plus
  `git diff --check`. Browser E2E lives in `tests/e2e` and is dev-only.

## Evidence-backed business profiles

Every business has a read-only, derived profile (`app/profile.py`, exposed in the
dashboard business detail and in the lead export). It adds no table and fetches
nothing: it summarises recorded evidence and classifies each field:

- **VERIFIED** — stated by a retained source (with source URL/evidence and
  observation time),
- **INFERRED** — derived from a mapping or partial evidence,
- **UNKNOWN** — not recorded; the field is listed in `gaps` rather than guessed.

The profile covers identity and contact fields, booking channel, appointment
model, published staff/services/hours, the latest research outcome, and the
latest score. Completeness is the share of fields that are VERIFIED or
INFERRED; it is a data-coverage signal, not a sales score. A missing website
feature is recorded as absent evidence, not as proof of an operational problem.

## Outreach (draft-first, optional)

The dashboard adds a local **outreach** workflow for turning prospects into
reviewed, evidence-grounded cold emails. It is designed so nothing leaves your
machine until you deliberately let it.

- **Draft-first.** A campaign is created, prospects are assessed, drafts are
  generated (deterministically offline, or via local Ollama when
  `LEAD_AGENT_AI_ENABLED=true`), and each draft is reviewed and approved —
  individually or in bulk. Drafts can be edited or regenerated, and either action
  revalidates the content, returns the draft to review, and clears approval.
  Drafts only ever restate evidence-backed weaknesses; the sales brief separates
  observed evidence from inference and lists what is still unresolved.
- **Exact-version approval.** Approval stores a SHA-256 fingerprint over the
  normalized recipient, subject, body and purpose. The review card shows the full
  subject/body and the approved version. Any edit, regenerate, recipient change
  or purpose change clears the fingerprint, and a send with a missing or stale
  fingerprint fails closed. Drafts approved before this feature have no
  fingerprint and must be re-approved before they can send.
- **Sending is off by default and doubly gated.** A real send requires
  `LEAD_AGENT_OUTREACH_SENDING_ENABLED=true` **and** an explicitly approved
  campaign that is not paused/cancelled/completed. The default provider is
  `fake`, which records what *would* be sent with no network I/O.
- **No harvesting.** Recipient addresses are supplied by the operator; the tool
  never looks them up. A suppression list and CAN-SPAM style footer (postal
  address + per-recipient unsubscribe link) are appended at send time and
  re-checked on every send. Sent drafts can be marked replied/bounced, which
  suppresses the address.
- **A real opt-out path.** The unsubscribe link is a signed, expiring token that
  binds the recipient and purpose, so it cannot be forged or replayed for
  someone else. Recipients use it (no account needed) at the public
  `GET/POST /unsubscribe/{token}` route: `GET` only confirms, `POST` opts out.
  Opting out suppresses the address, withdraws the marketing permission and
  cancels pending drafts, idempotently. The link is built only when a public
  base URL **and** a signing secret are configured; otherwise the send is
  blocked (the link is never a non-functional `mailto:` placeholder).
- **Bounded, paced volume.** Real sends are capped per campaign per day
  (`LEAD_AGENT_OUTREACH_DAILY_LIMIT`, default 50) and per hour
  (`LEAD_AGENT_OUTREACH_HOURLY_LIMIT`, default off), suppressed during quiet
  hours (`LEAD_AGENT_OUTREACH_QUIET_HOURS_*` + `LEAD_AGENT_OUTREACH_TIMEZONE`),
  paced by `LEAD_AGENT_OUTREACH_MIN_SEND_INTERVAL_SECONDS`, and retried on
  transient failures only. Every attempt is recorded in an audit trail.
- **Outcomes are manual.** There is no calendar, CRM, provider webhook or
  inbound-mail integration, so bookings, attendance and conversion are recorded
  by the operator with evidence on a `SENT`/`REPLIED` draft, in order
  (`BOOKED` → `ATTENDED`/`NO_SHOW` → `CONVERTED`/`NOT_CONVERTED`). A send never
  creates a booking, `UNKNOWN` means not recorded (never "no"), and delivery is
  not tracked. Do not report bookings/opens as outcomes without recorded
  evidence.
- **Product identity.** Generated copy currently names **OppleAI**, and every
  capability claim is drawn from the capability map in
  `app/sales/strategy.py`, which the repository implements. **Dote Salon**
  capabilities are not stored in this repository; do not rename the product or
  claim Dote Salon services until verified capability facts are supplied.


Configure with the `LEAD_AGENT_OUTREACH_*` variables in `.env.example`. The
opt-out link requires `LEAD_AGENT_OUTREACH_UNSUBSCRIBE_BASE_URL` (a public
`http(s)` URL, not loopback) and `LEAD_AGENT_OUTREACH_UNSUBSCRIBE_SECRET`; making
that URL reachable from the internet is an operator hosting step, not something
this local tool does for you.

## Politeness / research ethics

- `robots.txt` honored (`LEAD_AGENT_RESPECT_ROBOTS=true`)
- Configurable delay between requests (`LEAD_AGENT_REQUEST_DELAY_SECONDS=1.0`)
- Identifying `LEAD_AGENT_USER_AGENT` (project + purpose; public OSM services
  reject generic or placeholder contacts — set a real reachable address)
- Response cache with TTL (`LEAD_AGENT_CACHE_TTL_SECONDS`), bounded pages/site
- Oversized responses rejected (`LEAD_AGENT_MAX_RESPONSE_BYTES`, default 2 MB)
- URLs are stored without embedded credentials (userinfo is stripped)
- Bounded timeouts on every request; one bad website never aborts a batch run

## Known limitations

- **US vs UK website coverage.** Discovery works for both the US and UK, but the
  share of leads with a resolvable website is much lower in the UK sample. This is
  a data-availability limitation, not a filter: OpenStreetMap `website`/`contact:*`
  tags are populated far less often for UK businesses, so more UK records fall
  back to a phone-only profile. No scraping of directory or aggregator sites is
  attempted (see Politeness above); adding another source would require a
  separately reviewed, terms-compliant integration.
- **Category precision.** A business's `category` is derived from OSM tags when
  they unambiguously identify the type (e.g. `shop=nail_salon`); otherwise it
  keeps the requested search category. `query_category` always records what was
  searched, so the two can be compared downstream.

## Development

```powershell
.\.venv\Scripts\python.exe -m pytest -q                                 # unit + integration tests
.\.venv\Scripts\python.exe -m pytest -q --cov=app                       # coverage
.\.venv\Scripts\ruff.exe check app tests                                # lint
.\.venv\Scripts\python.exe -m mypy app                                  # types
```

Browser (Playwright) E2E tests live in `tests/e2e/` and run as part of the
suite. They need the Chromium browser once:

```powershell
.\.venv\Scripts\playwright.exe install chromium
```

Development follows TDD: each feature stage commits failing tests first
(`test: ...`), then the minimal implementation (`feat: ...`).

## Layout

```
app/
  cli/            # CLI entry (thin wrappers only)
  config/         # settings + JSON defaults (scoring, packages, rules...)
  database/       # SQLite schema, repository, deduplication
  discovery/      # providers: overpass (OSM), fixture (offline)
  research/       # robots-aware fetcher, HTML→text, research service
  extraction/     # rule-based signal extraction with evidence spans
  scoring/        # evidence-based scoring engine
  opportunities/  # packages, grounding, rule + AI analyzers
  exporters/      # lead rows → CSV / JSON
  outreach/       # draft-first email outreach (eligibility, drafting, tokens, providers)
  dashboard/      # local web dashboard (stdlib server + JSON API + SPA)
examples/         # demo fixture for offline runs
tests/            # unit + integration tests (TDD suites per stage)
  dashboard/      # dashboard unit + HTTP integration tests
  e2e/            # Playwright browser tests
```
