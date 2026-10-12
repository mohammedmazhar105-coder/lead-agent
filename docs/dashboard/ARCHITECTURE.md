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
8. No outreach/messaging/contact harvesting. None is added.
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
  static/
    index.html  app.css  app.js  views/*.js  (zero build step)
```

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

## 5. Frontend (design-first)

- **Zero build step.** Static files served by the backend; hash-based SPA
  router in `app.js`.
- **Theme**: dark, violet accent. Design tokens as CSS custom properties
  (surfaces `#0b0a12/#12101c/#191627`, accent `#8b5cf6/#a78bfa`, plus
  HOT/WARM/POSSIBLE/LOW semantic colors). System font stack (offline-first).
- **Shell**: collapsible sidebar nav, top bar with engine health pill and
  session menu, main view container.
- **Views**: Login, Overview (KPIs + classification bars + recent jobs),
  Prospects (filter/sort/table), Prospect detail (score breakdown with
  contributions + evidence, signals, research history, analysis, package),
  Discovery, Research, Jobs (live progress), Exports, Health, Settings.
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
`Settings.from_env()` unchanged.

## 7. Testing strategy

- **Unit**: `router`, `http`, `security` (password/session/CSRF/limiter/bind
  guard), `jobs` store, `engine` bridge, `queries` (seeded tmp SQLite), and
  `services` view-model shaping.
- **Integration**: start the server on port 0 in a background thread; drive it
  with `urllib.request`. Cover auth flow, CSRF rejection, 404, health,
  overview, business list/detail, and a fixture discovery job end-to-end.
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

**Evidence (as-built):** `pytest` → 448 passed; dashboard package coverage 93%;
`ruff check app tests` clean; `mypy app` clean (60 files). Playwright E2E
(`tests/e2e/`) exercises auth shell, overview, prospect scoring, bulk scoring →
jobs, discovery → jobs, settings, and CSV download.
