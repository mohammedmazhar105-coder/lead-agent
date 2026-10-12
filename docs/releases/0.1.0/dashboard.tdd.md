# TDD Evidence Report — Local Dashboard (Phase 1, dashboard)

Source plan: `docs/dashboard/ARCHITECTURE.md` (design spec; milestones = phase map).
Journeys were derived from that spec during this TDD run.

## User journeys

1. As an operator, I open the dashboard and it authenticates me (loopback) or
   asks for a password (non-loopback), so I can reach my data safely.
2. As an operator, I want an overview of the funnel (counts, classifications,
   recent jobs) so I can see database health at a glance.
3. As an operator, I explore prospects, filter/search, open a business drawer to
   read its evidence, and score it.
4. As an operator, I launch long-running work (bulk score/research/analyze,
   discovery) as cancellable background jobs and watch them progress.
5. As an operator, I export the current leads to CSV/JSON.
6. As an operator, I inspect effective config, scoring bands, packages, AI status
   and fetch policy.
7. As an operator, I must be protected from CSRF, unsafe binds and rate abuse.

## Task report

| Plan task | Execution summary | Validation command | RED | GREEN | Guaranteed by |
|---|---|---|---|---|---|
| Phase 3/4 backend | stdlib HTTP server, router, sessions/CSRF, engine bridge, job runner + handlers | `pytest tests/dashboard` | collection errors first (relative import) → fixed with package `__init__` | all pass | backend contracts below |
| Phase 5–12 UI | zero-build SPA wired to the JSON API | `pytest tests/e2e` | applied after backend green | 7 passed | critical journeys below |
| Phase 13 auth | password sessions, bind guard, rate limiter | `pytest tests/dashboard/test_security.py tests/dashboard/test_api.py` | — | pass | CSRF/bind/rate |
| Phase 14 E2E | Playwright browser suite | `pytest tests/e2e` | — | 7 passed | journeys 1–6 |
| Phase 15 docs | codemaps + README + this report | see gates | — | — | — |

Full-suite evidence: `python -m pytest` → **448 passed**.
Coverage: `python -m pytest tests/dashboard --cov=app.dashboard` → **93%**.
Types: `python -m mypy app` → **Success: no issues found in 60 source files**.
Lint: `ruff check app tests` → **All checks passed!**

Note on the RED gate: the first `pytest tests/dashboard` run failed collection
(`ImportError: attempted relative import with no known parent package`, and two
incorrect first-run assertions in `test_services.py` / `test_static.py`). Those
were fixed in the tests (the implementation was correct) before GREEN. Backend
implementations were driven by these tests in the same session.

## Test specification

| # | What is guaranteed | Test file | Type | Result | Evidence |
|---|---|---|---|---|---|
| 1 | Loopback session returns authenticated + CSRF token | `tests/dashboard/test_api.py:test_session_grants_csrf` | integration | PASS | `pytest tests/dashboard` |
| 2 | Password bind: unauthenticated requests get 401; login works; logout revokes | `test_api.py:test_secure_requires_auth/login_flow/logout` | integration | PASS | idem |
| 3 | Login throttling returns 429 after the limit | `test_api.py:test_secure_login_rate_limited` | integration | PASS | idem |
| 4 | CSRF missing token → 403; wrong Origin → 403; same Origin → allowed | `test_api.py:test_csrf_*` | integration | PASS | idem |
| 5 | API rate limit returns 429 + Retry-After | `test_api.py:test_api_rate_limit` | integration | PASS | idem |
| 6 | Unsafe bind is refused (exit 2) | `test_main.py:test_main_refuses_unsafe_bind` | unit | PASS | idem |
| 7 | Business list/detail; unknown → 404; non-int → 400 | `test_api.py:test_business_*` | integration | PASS | idem |
| 8 | Single-business score is synchronous; analyze (rules) synchronous; AI analyze queues a job | `test_api.py:test_score_one_*`, `test_analyze_*` | integration | PASS | idem |
| 9 | Bulk score/research/analyze submit jobs (202); bad scope → 400 | `test_api.py:test_bulk_*` | integration | PASS | idem |
| 10 | Discovery requires a supported country; queues a job; bad limit → 400 | `test_api.py:test_discovery_*` | integration | PASS | idem |
| 11 | Jobs can be listed, fetched, cancelled; unknown id → 404 | `test_api.py:test_jobs_*`, `test_job_*` | integration | PASS | idem |
| 12 | Export CSV/JSON returns the right content type + disposition; bad format → 400 | `test_api.py:test_export_*` | integration | PASS | idem |
| 13 | Real socket server enforces security headers + strict CSP | `test_server.py:test_server_serves_shell_*` | integration (socket) | PASS | idem |
| 14 | CSRF enforced over the real socket | `test_server.py:test_server_csrf_enforced_over_socket` | integration (socket) | PASS | idem |
| 15 | Static file serving blocks path traversal | `test_static.py:test_traversal_is_blocked` | unit | PASS | idem |
| 16 | Health/overview/list/detail/`probe_ai` service contracts | `test_services.py` | unit | PASS | idem |
| 17 | Job store/runner lifecycle + handler failure paths | `test_jobs.py` | unit | PASS | idem |
| 18 | Browser: shell auto-auth, overview, drawer + score, bulk score → jobs, discovery → jobs, settings, CSV download | `tests/e2e/test_dashboard_e2e.py` | E2E | PASS | `pytest tests/e2e` |

## Coverage and known gaps

- `app/dashboard` = **93%** statements. Remaining gaps are defensive branches
  (e.g. rare HTTP parse errors, alternate job scopes) and the `0%`-free entry
  points now covered via `test_server.py` / `test_main.py`.
- E2E requires `playwright install chromium` once (documented in README).
- No network is used in tests: discovery uses the offline `fixture` provider;
  `probe_ai` is exercised with a monkeypatched `requests.get`.

## Merge evidence

Session was not committed (per policy: no commits without explicit approval).
RED→GREEN sequence for this task:

1. RED: `pytest tests/dashboard` → collection errors + 2 failing assertions.
2. GREEN: fixed test package import + assertions → `pytest tests/dashboard` pass;
   `pytest` full suite → 448 passed.
3. E2E: `pytest tests/e2e` → 7 passed.
4. Gates: `ruff check app tests` clean; `mypy app` clean (60 files).
