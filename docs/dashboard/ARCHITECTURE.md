# Lead Agent Dashboard — Architecture & Integration Spec

Status: **Implemented** (Phase 2 design, later built as an additive package).
No engine code is modified by this work; the dashboard is additive. The
**as-built** route surface is the one in `app/dashboard/handlers/` — see the
codemaps in `docs/CODEMAPS/` for the authoritative file/route listing. Where
this design doc names an illustrative endpoint (e.g. `/api/settings`), the
implementation uses the concrete names in the handlers.

## 1. Goal

A local, private-LAN, authenticated dashboard over the existing Lead Agent
engine. It must let one operator:

- see discovery/research/score/analysis status at a glance,
- explore prospects with their evidence and provenance,
- launch long-running discovery/research/analysis work as cancellable jobs,
- optionally run local (Ollama) AI analysis, opt-in and off by default,
- export CSV/JSON through the existing exporters,
- inspect engine health and effective configuration.

## 2. Non-negotiables (inherited)

1. **Reuse the engine, never fork it.** Discovery, research, scoring,
   opportunity analysis and export must call the existing functions
   (`ingest_discovered`, `research_business`, `score_business`,
   `analyze_business`, `build_lead_rows`, `export_csv`, `export_json`).
2. **No engine rewrites, no competing pipeline.** `app/*` engine modules are
   read-only from the dashboard's perspective.
3. Preserve scoring thresholds, confidence multipliers, SSRF protections and
   robots handling. The dashboard does not compute scores itself.
4. Preserve historical `data/` output. The dashboard only writes to
   `data/dashboard/` (its own job store) and `data/exports/` (via the existing
   exporter).
5. No invented facts. Every signal/analysis shown carries its stored evidence
   and confidence; AI output stays capped at `INFERRED`.
6. No mandatory paid services, no cloud AI. AI is local Ollama, opt-in.
7. No new runtime dependencies. Backend is Python stdlib only; frontend is
   plain HTML/CSS/JS with no build step. Playwright is a **dev-only** dep.
8. Outreach is **draft-first and opt-in**. The original Phase-1 rule was "no
   outreach"; Phase 2 adds a local outreach module with hard guardrails: no
   contact harvesting (recipients are supplied by the operator), sending is
   disabled unless `LEAD_AGENT_OUTREACH_SENDING_ENABLED=true` **and** a campaign
   is explicitly approved, the default provider is offline (`fake`), and every
   send is bounded, compliance-checked and audited. See section 4.8.
9. Never expose on the public internet. Default bind is loopback; LAN bind
   requires an explicit password and a clear startup warning.
10. Never claim a phase complete without command evidence.

## 3. Package layout

New package `app/dashboard/` (covered by existing pytest/ruff/mypy config):

```
app/dashboard/
  __init__.py
  __main__.py        python -m app.dashboard  (CLI entry, --host/--port)
  config.py          DashboardSettings.from_env (dashboard-only env knobs)
  app.py             DashboardApp: wires settings, router, jobs, security
  server.py          ThreadingHTTPServer + BaseHTTPRequestHandler adapter
  http.py            Request / Response objects, query + cookie parsing
  router.py          regex router with {param} path capture
  security.py        password check, sessions, CSRF, rate limit, bind guard
  engine.py          per-request engine connection (WAL + busy_timeout)
  queries.py         dashboard read-only SQL (parameterized)
  services.py        overview stats + view models, built on the engine
  jobs/
    __init__.py
    model.py         Job / JobStatus
    store.py         JobStore (SQLite, data/dashboard/jobs.db)
    runner.py        JobRunner (thread pool) + job registry
    handlers.py      discover / research / analyze / score job functions
  handlers/
    __init__.py
    auth.py  overview.py  businesses.py  discovery.py  research.py
    analyze.py  jobs.py  exports.py  health.py  settings.py  ai.py
    outreach.py       draft-first outreach API (section 4.8)
    unsubscribe.py    public, token-authenticated opt-out intake (section 4.8)
  static/
    index.html  styles.css  app.js  (zero build step)
```

Outreach core lives in a separate engine-side package (reused by CLI and
dashboard, same pattern as the other engine modules):

```
app/outreach/
  __init__.py
  models.py          enums + dataclasses (Campaign, Draft, assessment...)
  eligibility.py     evidence-backed weakness analysis (never invents facts)
  drafting.py        template draft + optional local-Ollama drafter + validation
  compliance.py      email normalization, footer, signed unsubscribe URL, checks
  tokens.py          HMAC-SHA256 unsubscribe tokens (expiring, fails closed)
  permissions.py     permission-evidence validation (consent, fails closed)
  providers.py       FakeEmailProvider (default) / SmtpEmailProvider
  store.py           parameterized SQL for outreach_* tables
  service.py         orchestration: assess/campaigns/drafting/approve/send/opt-out
```

The six `outreach_*` tables (`outreach_campaigns`, `outreach_drafts`,
`outreach_outcomes`, `outreach_suppression`, `outreach_send_attempts`,
`outreach_audit`) are added to the main schema in `app/database/schema.py`.
`outreach_outcomes` holds the manually recorded meeting trail (booking,
attendance, conversion) and is never written by the send path.

## 4. Backend

### 4.1 HTTP server (stdlib)

`ThreadingHTTPServer` + a single `BaseHTTPRequestHandler` subclass that:

1. builds an immutable `Request`,
2. dispatches through the `Router`,
3. serializes the returned `Response`,
4. never lets an exception escape (mapped to a JSON 500 with a generic
   message; details go to the structured log only).

`daemon_threads = True`; server `allow_reuse_address = True`. Bound to
`(host, port)` from `DashboardSettings`.

### 4.2 Request / Response

- `Request`: `method, path, query, headers, body, cookies, client_ip, server`.
  `json()` parses the body (400 on invalid JSON), `param()` reads a path param.
- `Response`: `status, headers, body`. Constructors `json`, `text`, `html`,
  `no_content`, `redirect`, `error(code, message)`. Every response gets the
  security headers (§4.5).

### 4.3 Routing

`Router.add(method, "/api/businesses/{id}", handler)`; patterns compile to
regexes with named groups. `/api/*` returns JSON; anything else falls through
to the static handler, which serves `static/` with path-traversal protection
and correct MIME types, defaulting to `index.html` for the SPA root.

### 4.4 Engine access

`engine.py` exposes:

```python
@contextmanager
def open_engine(settings) -> Iterator[Repository]:
    db = Database(settings.db_path)
    db.initialize()
    db.connection.execute("PRAGMA busy_timeout = 5000")
    if settings.wal: db.connection.execute("PRAGMA journal_mode = WAL")
    try:
        yield Repository(db)
    finally:
        db.close()
```

One connection per request/job keeps multi-threaded access safe; WAL +
`busy_timeout` avoid `database is locked`. `journal_mode=WAL` is a persistent,
backward-compatible DB property (documented). `queries.py` holds dashboard-only
read SQL, all parameterized.

Writes go through the engine functions, never raw SQL.

### 4.5 Security

- **Password**: `LEAD_AGENT_DASHBOARD_PASSWORD`. Hashed at startup with
  `hashlib.pbkdf2_hmac` (random salt); submissions compared with
  `hmac.compare_digest`.
- **Sessions**: `secrets.token_urlsafe(32)`, in-memory `SessionStore` with TTL
  (`LEAD_AGENT_DASHBOARD_SESSION_TTL_SECONDS`, default 12h). Cookie
  `la_session`, `HttpOnly`, `SameSite=Strict`, `Path=/`, `Secure` only when TLS.
- **CSRF**: per-session token; all non-GET `/api/*` require `X-CSRF-Token`
  matching the session, plus an `Origin`/`Referer` host check.
- **Rate limiting**: in-memory sliding window per client IP — login attempts
  (default 5 / 5 min) and general API budget. Thread-safe.
- **Bind guard**: loopback default. Non-loopback bind requires a configured
  password or startup is refused. `0.0.0.0`/`::` additionally requires
  `LEAD_AGENT_DASHBOARD_ALLOW_ANY_BIND=true` and logs a loud warning.
- **Headers**: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`,
  `Referrer-Policy: no-referrer`, restrictive `Content-Security-Policy`
  (`default-src 'self'`; no inline script — frontend ships external files),
  `Cache-Control: no-store` on API responses.

### 4.6 Jobs

```python
class JobStatus(StrEnum): QUEUED RUNNING SUCCEEDED FAILED CANCELLED

@dataclass(frozen=True)
class Job:
    id: str; type: str; status: JobStatus; params: dict
    done: int; total: int; message: str
    result: dict | None; error: str
    created_at: str; started_at: str; finished_at: str
```

`JobStore` persists to SQLite (`data/dashboard/jobs.db`). `JobRunner` uses a
`ThreadPoolExecutor` (default 2 workers). Handlers receive a `JobContext`
(`set_total`, `advance`, `message`, `cancel_requested`, `settings`) and call
the **engine** functions. Cancellation is cooperative (checked between items);
the job store is the single source of truth so progress survives reconnects.

Job types: `discover`, `research`, `analyze` (rule/AI), `score`.

**Process ownership.** The file-backed store takes a non-blocking OS advisory
lock on `jobs.db.lock` and holds it for its lifetime. Only the owning process
may start jobs (`JobRunner.submit` raises, and the API returns 409) or recover
orphaned rows. At startup the owner marks leftover `QUEUED`/`RUNNING` rows
`FAILED` (`interrupted by process restart; re-run the job`); terminal rows and a
live owner's rows are never rewritten. Schema creation retries briefly while a
competitor holds the write lock, and a WAL switch that loses the race is
deferred rather than failing startup. Cancellation and shutdown are cooperative:
`JobRunner.shutdown(wait=True)` drains in-flight work, while
`cancel_futures=True` drops work that has not started.

### 4.7 API surface (all JSON unless noted)

| Method | Path | Purpose |
|--------|------|---------|
| POST | `/api/auth/login` | `{password}` → session cookie + `csrf_token` |
| POST | `/api/auth/logout` | clear session |
| GET | `/api/auth/session` | `{authenticated, csrf_token}` |
| GET | `/api/health` | engine + runtime health snapshot |
| GET | `/api/overview` | KPI aggregates |
| GET | `/api/businesses` | filtered/sorted/paginated list |
| GET | `/api/businesses/{id}` | full detail + score + evidence |
| GET | `/api/businesses/{id}/signals` | evidence list |
| POST | `/api/businesses/{id}/score` | re-score (sync, fast) |
| POST | `/api/businesses/{id}/analyze` | rule/AI analysis |
| POST | `/api/discovery` | start discovery job |
| POST | `/api/research` | start research job (`all` or `ids`) |
| POST | `/api/analyze` | start analysis job |
| GET | `/api/jobs` / `/api/jobs/{id}` | job status |
| POST | `/api/jobs/{id}/cancel` | request cancel |
| GET | `/api/export?format=csv\|json` | download export |
| GET | `/api/settings` | effective non-secret settings + config |
| GET | `/api/packages` `/api/scoring` `/api/categories` `/api/providers` | config views |
| GET | `/api/ai/status` · POST `/api/ai/probe` | Ollama status/probe |
| GET | `/api/outreach/config` | non-secret outreach config (sending flag, provider, sender, limits, quiet hours) |
| GET | `/api/outreach/campaigns` | list campaigns (with draft counts) |
| POST | `/api/outreach/campaigns` | create campaign |
| GET | `/api/outreach/campaigns/{id}` | campaign + drafts |
| POST | `/api/outreach/campaigns/{id}/approve` | approve a campaign for sending |
| POST | `/api/outreach/campaigns/{id}/status` | set campaign status (ACTIVE/PAUSED/CANCELLED/COMPLETED) |
| POST | `/api/outreach/campaigns/{id}/queue` | mark approved drafts QUEUED for sending |
| POST | `/api/outreach/campaigns/{id}/drafts` | generate drafts for selected prospects |
| POST | `/api/outreach/campaigns/{id}/send` | send approved/queued drafts (gated; see 4.8) |
| POST | `/api/outreach/campaigns/{id}/followups` | schedule the next follow-up for every sent draft |
| GET | `/api/outreach/drafts/{id}` | one draft + composed preview |
| POST | `/api/outreach/drafts/{id}/recipient` | set the recipient email for a draft |
| POST | `/api/outreach/drafts/{id}/edit` | edit subject/body (revalidates, clears approval) |
| POST | `/api/outreach/drafts/{id}/regenerate` | re-draft from the same evidence (clears approval) |
| POST | `/api/outreach/drafts/{id}/approve` | approve one draft |
| POST | `/api/outreach/drafts/{id}/reject` | reject one draft |
| POST | `/api/outreach/drafts/{id}/reply` | mark a sent draft REPLIED (suppresses the address) |
| POST | `/api/outreach/drafts/{id}/bounce` | mark a sent draft BOUNCED (suppresses the address) |
| POST | `/api/outreach/drafts/{id}/outcome` | record one manual outcome step (`BOOKED`, `ATTENDED`, `NO_SHOW`, `CONVERTED`, `NOT_CONVERTED`) |
| GET | `/api/outreach/campaigns/{id}/outcomes` | list manually recorded outcomes for a campaign |
| POST | `/api/outreach/drafts/{id}/followups` | schedule the next follow-up for one sent draft |
| POST | `/api/outreach/drafts/{id}/followups/cancel` | reject one draft's pending follow-ups |
| POST | `/api/outreach/drafts/bulk` | bulk approve/reject a list of draft ids |
| GET | `/api/outreach/suppression` | list suppressed addresses |
| POST | `/api/outreach/suppression` | add a suppressed address |
| DELETE | `/api/outreach/suppression` | remove a suppressed address |
| GET | `/unsubscribe/{token}` | **public** — render the opt-out confirmation page (no state change) |
| POST | `/unsubscribe/{token}` | **public** — apply the opt-out (suppress + withdraw permission) |

All non-GET `/api/outreach/*` routes require the CSRF token (section 4.5). The
two `/unsubscribe/{token}` routes are the deliberate exception: they are
**not** session-guarded and carry no CSRF token, because the signed, expiring
token in the path *is* the capability (there is no ambient cookie authority to
protect). The token payload carries **no recipient address** — only a keyed
digest of it, the originating draft id, the purpose and an expiry — so the URL
is free of PII; the handler resolves the address from that draft and re-derives
the digest (constant-time compare) to bind the token to that exact recipient.
They return `503` until a signing secret is configured, `400` for a
malformed/expired/forged/mis-bound token (never revealing whether an address
exists), and they never redirect.

### 4.8 Outreach (draft-first, gated sending)

The outreach API is a thin adapter over `app/outreach/service.py`; it holds no
business logic of its own. The flow is deliberately staged:

1. **Assess** — `eligibility.find_weaknesses` derives weaknesses from stored
   signals only. No fact is invented; each weakness carries its evidence.
2. **Draft** — `drafting.render_template_draft` (offline) or `EmailDrafter`
   (local Ollama when `LEAD_AGENT_AI_ENABLED=true`) produce a draft. AI output is
   capped at `INFERRED`. `validate_draft` blocks banned phrases, placeholders
   and ungrounded numeric claims.
3. **Review** — each draft gets an operator-supplied recipient, then is approved
   or rejected. The review card always shows the full subject and body, the
   grounded insight (evidence + confidence), validation problems, the rendered
   recipient-specific preview, and the exact approved content fingerprint.
   Approval stores a SHA-256 fingerprint over the normalized recipient, subject,
   body and purpose (`app/outreach/integrity.py`); a missing or stale fingerprint
   fails closed at send time, so an approved-but-since-edited draft can never
   send. Review can be done individually or in bulk
   (`POST /api/outreach/drafts/bulk` with `{action, draft_ids}`; ineligible ids
   are reported per-id, never silently dropped). Drafts can be **edited**
   (`/edit`) or **regenerated** from the same evidence (`/regenerate`); either
   action revalidates the content, returns the draft to `DRAFT`, and clears both
   the approval and its fingerprint so nothing is sent unreviewed. The footer
   (postal address + a per-recipient **signed, expiring unsubscribe link**) is
   appended at send time, not draft time, so a preview and the final message
   differ only by that footer.
4. **Queue** — `queue_campaign` moves approved drafts to `QUEUED`; the sendable
   set is `APPROVED` ∪ `QUEUED`. Campaigns can be transitioned between
   `ACTIVE`/`PAUSED`/`CANCELLED`/`COMPLETED` (`/status`); `PAUSED`, `CANCELLED`
   and `COMPLETED` block sending.
5. **Send** — `send_campaign` refuses unless: the campaign exists and is
   approved, is not `PAUSED`/`CANCELLED`/`COMPLETED`, its local send time is
   outside the configured **quiet hours**, `LEAD_AGENT_OUTREACH_SENDING_ENABLED=true`,
   each draft passes preflight (recipient present, not suppressed, not already
   sent/terminal), and the per-day **and** per-hour limits are not exceeded.
   Consecutive real sends are paced by `outreach_min_send_interval_seconds`.
   Transient provider failures are retried with exponential backoff
   (`outreach_send_max_retries` / `outreach_retry_backoff_seconds`); permanent
   failures (bad auth, refused recipient) are not retried. Every attempt is
   recorded in `outreach_send_attempts`; `SKIPPED` records duplicates and
   already-terminal drafts, so re-sending is idempotent. Compliance fails
   closed: unless `LEAD_AGENT_OUTREACH_UNSUBSCRIBE_BASE_URL` is a **public**
   HTTPS** URL *and* `LEAD_AGENT_OUTREACH_UNSUBSCRIBE_SECRET` is set, the
   unsubscribe link cannot be built and the marketing send is blocked (the old
   non-functional `mailto:` fallback is gone, and plaintext `http:` is rejected
   because the token is a bearer capability).
6. **Outcome** — a `SENT` draft can be marked `REPLIED` or `BOUNCED`
   (`/reply`, `/bounce`); both are terminal and immediately suppress the
   recipient address. Terminal statuses (`SENT`/`REPLIED`/`BOUNCED`/`SUPPRESSED`)
   are never resurrected by a later draft/upsert.
7. **Meeting / business outcome (manual)** — because there is no calendar, CRM
   or inbound-mail integration, a `SENT`/`REPLIED` draft's booking, attendance
   and conversion are recorded by the operator with evidence
   (`POST /api/outreach/drafts/{id}/outcome`). Steps are ordered:
   `BOOKED` → `ATTENDED`/`NO_SHOW` → `CONVERTED`/`NOT_CONVERTED`. A booking
   requires a non-empty reference; attendance requires a booking; conversion
   requires recorded attendance. Duplicate recording and out-of-order steps are
   rejected. `UNKNOWN` attendance/conversion means **not recorded**, never a
   negative result, and sending an email never creates an outcome. The Outreach
   view shows the stage, evidence and the next legal action; nothing is inferred
   from sends or opens, and delivery is not tracked at all.
8. **Follow up** — a `SENT` draft can spawn its next follow-up on demand
   (`POST /api/outreach/drafts/{id}/followups`, or campaign-wide via
   `POST /api/outreach/campaigns/{id}/followups`). A follow-up is a new
   step-N+1 draft rendered deterministically from the parent's own evidence
   (no AI, no new facts), held until `due_at` (delay from the `followups`
   config) and skipped with an audit entry past `max_steps`, when the recipient
   is missing, or when the address is suppressed. Pending follow-ups are
   cancelled by `POST /api/outreach/drafts/{id}/followups/cancel`, and
   automatically by a reply, bounce, or suppression. Scheduling is
   operator-triggered (never automatic on send); the Outreach view exposes it
   per campaign and per sent draft.
9. **Opt out** — the recipient (not the operator) follows the signed link in
   the footer to the public `GET/POST /unsubscribe/{token}` route
   (`handlers/unsubscribe.py`). The token leaks no address: it binds the draft
   and a keyed digest of the recipient, which the handler re-derives and
   compares. `GET` only renders a confirmation page, so an
   automated link scanner or mail-client prefetch cannot unsubscribe anyone;
   `POST` calls `service.process_unsubscribe`, which suppresses the address,
   withdraws the matching marketing permission (never re-creating it) and
   cancels pending drafts, including scheduled follow-ups. It is idempotent;
   suppression and permission stay independent, so removing the suppression
   does not restore the permission, and neither replies nor bounces ever do.

Draft status also includes `QUEUED`, `REPLIED`, `BOUNCED` alongside the original
`DRAFT`/`APPROVED`/`REJECTED`/`SENT`/`FAILED`/`SUPPRESSED`. The `outreach_drafts`
table gained `edited_at`/`queued_at`/`replied_at`/`bounced_at` columns;
`Database._migrate()` performs an additive table rebuild so an existing database
upgrades in place (SQLite cannot alter a `CHECK` constraint), then re-runs
`SCHEMA_SQL` to recreate indexes. Migration is idempotent.

Provider selection (`providers.build_provider`) defaults to `FakeEmailProvider`
(no network I/O); `SmtpEmailProvider` is only constructed for
`LEAD_AGENT_OUTREACH_PROVIDER=smtp` and never logs credentials or message bodies
on failure. Its STARTTLS path passes a verifying `ssl.create_default_context()`
(`CERT_REQUIRED` plus hostname check) instead of the standard library default,
which would skip certificate verification.

## 5. Frontend (design-first)

- **Zero build step.** Static files served by the backend; hash-based SPA
  router in `app.js`.
- **Theme**: light, restrained violet accent. Design tokens as CSS custom
  properties (surfaces `#f5f6f8/#ffffff/#f0f1f4`, accent `#7c3aed/#6d28d9`,
  gray dividers `#e4e6eb`, compact green status dots, plus HOT/WARM/POSSIBLE/
  LOW semantic colors tuned for a light background). System font stack
  (offline-first). Prospect tables are dense (7px row padding).
- **Design provenance note.** The light-theme direction was implemented from
  the written brief (clean white/light background, green status dots, restrained
  violet accents, gray dividers, dense prospect tables, and a left sidebar with
  six nav entries). Two rounds of "Google Stitch" reference files were claimed
  to have been supplied but were **not present** in the conversation or on disk
  (searched `Desktop`, `Documents`, `Downloads`, `OneDrive`, and the temp
  workspace). The first round was the **"Dote Unisex Salon" marketing website**
  (`<title>Dote Unisex Salon</title>`; dark editorial gold theme) — not a
  dashboard. The only related local artifacts were generic UI/design-skill prep
  notes (`stitch-prep/*.md`, `stitch_check/DESIGN3.md`), not a Lead Agent
  dashboard export. So no external asset was copied; the shell below follows the
  written specification. If a dashboard-specific Stitch export arrives, it
  should supersede this token set.
- **Shell**: left **sidebar** (brand, seven-item nav with inline-SVG icons,
  engine health pill, sign-out) and a main content column. Collapses to a
   horizontal top bar under 900px (sidebar id `#topbar` retained). A skip link
   precedes the app. Seven nav entries.
- **Views**: Login, Overview (KPIs + classification bars + recent jobs),
  Prospects (search/filter/sort, dense table, **row checkboxes with header
  "select all" and Score/Analyze/Research-selected bulk actions**),
  Prospect detail (score breakdown with contributions + evidence, signals,
  research history, analysis, package), Discover, Outreach (campaign list +
  create form, campaign status/queue controls, row-select with bulk
  approve/reject, inline draft edit/regenerate, reply/bounce marking on sent
  drafts, prospect picker, suppression list, sending-disabled banner), Jobs
  (live progress), Exports (download destination + CSV/JSON), Settings.
- **States**: consistent loading spinner, empty, and error card with Retry
  (`errorState`), used across view loads.
- **Charts**: inline SVG / CSS bars — no chart library.
- **A11y**: skip link, focus management on route change, `aria-live` for job
  progress, keyboard-operable controls, respects `prefers-reduced-motion`.
- **Evidence discipline in UI**: confidence badges shown next to every signal
  and contribution; ungrounded AI claims flagged; never present UNKNOWN as
  fact.

## 6. Configuration (dashboard-only env)

| Var | Default | Meaning |
|-----|---------|---------|
| `LEAD_AGENT_DASHBOARD_HOST` | `127.0.0.1` | bind host |
| `LEAD_AGENT_DASHBOARD_PORT` | `8765` | bind port (0 = ephemeral, used by tests) |
| `LEAD_AGENT_DASHBOARD_PASSWORD` | *(none)* | required for LAN bind |
| `LEAD_AGENT_DASHBOARD_ALLOW_ANY_BIND` | `false` | allow `0.0.0.0`/`::` |
| `LEAD_AGENT_DASHBOARD_SESSION_TTL_SECONDS` | `43200` | session TTL |
| `LEAD_AGENT_DASHBOARD_JOBS_DB` | `data/dashboard/jobs.db` | job store |
| `LEAD_AGENT_DASHBOARD_MAX_WORKERS` | `2` | job workers |
| `LEAD_AGENT_DASHBOARD_LOGIN_MAX_ATTEMPTS` | `5` | login limiter |
| `LEAD_AGENT_DASHBOARD_LOGIN_WINDOW_SECONDS` | `300` | login limiter window |
| `LEAD_AGENT_DASHBOARD_WAL` | `true` | enable WAL on engine reads |

Engine settings (db path, AI, fetch policy) continue to come from
`Settings.from_env()` unchanged. Outreach settings are engine-side
`LEAD_AGENT_OUTREACH_*` vars (sender identity, provider, daily **and hourly**
limits, quiet-hours window + timezone, send pacing, retry policy, SMTP) and are
documented in `.env.example`; the `/api/outreach/config` endpoint exposes only
the non-secret subset (sending flag, provider, sender name/email, daily/hourly
limits, quiet-hours window + timezone, pacing, retry count) and never returns the
SMTP password.

The opt-out path adds two engine-side vars:

| Var | Default | Meaning |
|-----|---------|---------|
| `LEAD_AGENT_OUTREACH_UNSUBSCRIBE_BASE_URL` | *(none)* | public **HTTPS** base URL the signed link is built on; plaintext `http:`, loopback and `mailto:` are rejected |
| `LEAD_AGENT_OUTREACH_UNSUBSCRIBE_SECRET` | *(none)* | HMAC-SHA256 secret for the unsubscribe token; never logged or returned by any endpoint |
| `LEAD_AGENT_OUTREACH_UNSUBSCRIBE_TOKEN_TTL_DAYS` | `180` | how long a signed opt-out link stays valid |

The signing secret is never surfaced by an API endpoint. The endpoint is only
usable once it is reachable from the public internet — hosting/reverse-proxy in
front of the local dashboard is an operator prerequisite (section 4.8 step 9);
until then the route returns `503` and marketing sends stay blocked.

## 7. Testing strategy

- **Unit**: `router`, `http`, `security` (password/session/CSRF/limiter/bind
  guard), `jobs` store, `engine` bridge, `queries` (seeded tmp SQLite), and
  `services` view-model shaping.
- **Integration**: start the server on port 0 in a background thread; drive it
  with `urllib.request`. Cover auth flow, CSRF rejection, 404, health,
  overview, business list/detail, a fixture discovery job end-to-end, and the
  outreach API (create/list campaign, CSRF rejection, drafting, recipient set,
  preview, approve, reject, edit, regenerate, bulk review, campaign status,
  queue, mark replied/bounced, send-blocked-when-disabled, config), and the
  public `/unsubscribe/{token}` endpoint (confirmation-only GET, applying POST,
  invalid/expired/forged tokens, idempotency, per-recipient scoping, 405/503).
- **Unit (engine)**: `tests/test_outreach_unsubscribe.py` covers the signed
  token primitive and `service.process_unsubscribe` (suppress, withdraw,
  cancel, idempotency, reply/bounce cannot restore, config-fails-closed sends),
  plus the HTTPS-only public-URL rule (plaintext `http:` rejected, loopback
  rejected, HTTPS accepted, and a non-HTTPS base blocking the send).
- **Log hygiene**: `tests/dashboard/test_server.py` drives the real
  `DashboardHTTPServer` over a socket and asserts the `/unsubscribe/{token}`
  path is redacted in the request log (`/unsubscribe/<redacted>`) while ordinary
  paths (`/api/health`) are not.
- **E2E (dev-only)**: Playwright against a live server + fixture DB (login,
  navigate, view a prospect, run fixture discovery). Gated so the suite still
  runs without browsers installed.
- Target: **>= 80% coverage** for `app/dashboard`.

## 8. Data-safety notes

- Job store lives at `data/dashboard/jobs.db` — a new subdirectory; historical
  `data/*` trees are never touched.
- Exports keep writing to `settings.export_dir` (`data/exports/`) via the
  existing exporter; nothing is overwritten that the engine would produce.
- `git`: never stage `data/`. No commits/pushes without explicit approval.

## 9. Phase map

1. Recon + baseline ✔
2. This spec ✔ (design)
3. Design system + app shell ✔
4. Backend API (server, router, security, engine bridge, jobs) ✔
5. Overview ✔
6. Prospect explorer ✔
7. Scoring & evidence intelligence ✔
8. Discovery UI ✔
9. Research jobs ✔
10. Ollama AI ✔
11. Exports UI ✔
12. Health & settings ✔
13. Private-LAN auth hardening ✔
14. Tests + Playwright verification ✔
15. Docs + release readiness ✔

**Evidence (as-built):** `pytest` → 521 passed (94% total); `ruff check app
tests` clean; `mypy app` clean (69 files). Playwright E2E (`tests/e2e/`)
exercises auth shell (sidebar with 7-item nav incl. Exports + Outreach),
overview, prospect scoring, bulk scoring → jobs, discovery → jobs, settings, CSV
download, the Exports view (JSON download), the prospect selection → jobs flow,
and the Outreach view (campaign create). The outreach service lifecycle
(edit/regenerate/bulk/queue/status/reply/bounce + quiet-hours/hourly/retry gates)
is covered by `tests/test_outreach_lifecycle.py` (14 tests).
