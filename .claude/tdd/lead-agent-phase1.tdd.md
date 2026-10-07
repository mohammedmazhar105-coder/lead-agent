# TDD Evidence Report — Lead Agent Phase 1

**Date:** 2026-10-07
**Runner:** pytest via `.\.venv\Scripts\python.exe -m pytest tests/ -q`
**Result:** 136 passed, 0 failed — coverage 91% (1491 stmts / 131 missed)

## Source plan

No `*.plan.md` file was provided. User journeys were derived during this TDD
run from the Phase 1 scope: local discovery → research → scoring → analysis →
export, with hard constraints (no outreach, no contact harvesting, no bypass,
no invented data).

## User journeys

1. As an operator, I want to discover appointment-based businesses for a
   US/UK region from OSM/Overpass or an offline fixture, so that I start from
   a clean, deduplicated local dataset.
2. As an operator, I want to research each business's public website politely
   (robots-aware, rate-limited, cached), so that signals are grounded in real
   page evidence.
3. As an operator, I want evidence-based scores with transparent components
   and fixed classification bands, so that prioritization is reproducible.
4. As an operator, I want rule-based (and optional opt-in AI) opportunity
   analysis with grounded claims, so that recommendations are never invented.
5. As an operator, I want CSV/JSON export of scored leads and a CLI that
   drives the whole workflow with clear exit codes.

## Task report

| Stage | RED commit | GREEN commit | Validation command | Guaranteed by |
|---|---|---|---|---|
| 1 Scaffold | — (`f404888` chore) | — | `pytest tests/ -q` | domain models import |
| 2 Config/DB/dedup | `15cf47f` | `6922526` | `pytest tests/test_config.py tests/test_database.py tests/test_dedup.py` | env settings, schema CRUD, identity dedup |
| 3 Discovery | `ec7c00f` | `f57c9f8` | `pytest tests/test_discovery.py tests/test_overpass.py` | provider registry, Overpass parse, ingest idempotency |
| 4 Research/extraction | `4ad7468` | `0af3206` | `pytest tests/test_research.py tests/test_extraction.py` | robots/cache/timeout fetch, evidence spans, skip "no website" |
| 5 Scoring | `e903cab` | `5082636` | `pytest tests/test_scoring.py` | 4×25 components, half-up rounding, band boundaries 79/80/64/65 |
| 6 Opportunities | `3165a66` | `428b341` | `pytest tests/test_opportunities.py` | package selection, grounding rules, rule/AI analyzers |
| 7 Exporters/CLI | `b925fc3` | `056ad4a` | `pytest tests/test_exporters.py tests/test_cli.py` | lead rows, CSV/JSON writers, CLI exit codes/output |
| 8 Verify/refactor | — (`5fd6eaa` refactor) | `5fd6eaa` | `ruff check .` / `mypy app` / `pytest --cov=app` / live smoke | lint clean, types clean, 91% cov, E2E CLI flow |

Each RED commit was produced by running the stage's tests against missing
modules (ModuleNotFoundError / failing assertions) and committed before any
production code for that stage was written. Each GREEN commit followed a
passing rerun of the same test targets.

## Test specification

| # | What is guaranteed | Test target | Type | Result |
|---|---|---|---|---|
| 1 | Settings load from env with defaults; unknown bools default safely | `tests/test_config.py` | unit | PASS |
| 2 | Identity dedup: domain/phone/address/name+city never double-insert | `tests/test_dedup.py` | unit | PASS |
| 3 | Unknown discovery provider raises with known list in message | `tests/test_discovery.py` | unit | PASS |
| 4 | Overpass payload → businesses; nameless elements skipped | `tests/test_overpass.py` | unit | PASS |
| 5 | Ingest is idempotent (rerun discovers, adds 0 new) | `tests/test_discovery.py` | unit | PASS |
| 6 | robots.txt disallowed URLs are not fetched; cache honors TTL | `tests/test_research.py` | unit | PASS |
| 7 | HTML→text extraction keeps appointment/pricing language | `tests/test_research.py` | unit | PASS |
| 8 | Signals carry ±evidence spans; no website → skipped reason | `tests/test_extraction.py`, `tests/test_research.py` | unit | PASS |
| 9 | Score = sum of capped, confidence-weighted components (half-up) | `tests/test_scoring.py` | unit | PASS |
| 10 | Bands: 79→WARM, 80→HOT, 64→POSSIBLE, 65→WARM | `tests/test_scoring.py` | unit | PASS |
| 11 | Package selection by locations/score; unknown requirement key raises `ValueError` naming the key | `tests/test_opportunities.py` | unit | PASS |
| 12 | Claims grounded iff evidence-linked; ungrounded claims reported | `tests/test_opportunities.py` | unit | PASS |
| 13 | Rule analyzer cites only present/absent facts; no signals → UNKNOWN | `tests/test_opportunities.py` | unit | PASS |
| 14 | AI analyzer disabled → error; bad JSON/status → typed errors; AI never exceeds INFERRED | `tests/test_opportunities.py` | unit | PASS |
| 15 | Lead rows join business+score+analysis; unscored fields empty; empty DB → `[]` | `tests/test_exporters.py` | unit | PASS |
| 16 | CSV/JSON writers create parent dirs; empty rows → empty CSV / `[]` JSON | `tests/test_exporters.py` | unit | PASS |
| 17 | CLI discover prints `discovered=`/`new=`, dedup on rerun | `tests/test_cli.py` | integration | PASS |
| 18 | CLI unknown provider → exit 1 + stderr message; no args → exit 2 | `tests/test_cli.py` | integration | PASS |
| 19 | CLI research skips no-website businesses with exit 0 | `tests/test_cli.py` | integration | PASS |
| 20 | CLI score/show/export/packages output format and file creation | `tests/test_cli.py` | integration | PASS |

## Coverage and known gaps

- Coverage: **91%** statements (`pytest --cov=app`), above the 80% floor.
- Lowest-coverage modules: `app/logging_utils.py` (50%, logger setup path),
  live-network branches of `app/discovery/overpass.py` (85%) and
  `app/research/fetcher.py` (83%) — these require real HTTP and are
  intentionally exercised only through injected sessions in tests.
- No skipped or disabled tests.

## Merge evidence

8 checkpoint pairs (RED → GREEN) plus scaffold and refactor commits, all on
`main`, reachable from `HEAD` (`5fd6eaa`). Not squashed. Each `test:` commit
corresponds to its RED state; each `feat:` commit corresponds to GREEN
validated by rerunning the same test targets.

## Security review (Stage 8)

- No hardcoded secrets: `sk-…` patterns only in test fixtures as dummy values.
- All HTTP through injected `requests` sessions with explicit timeouts;
  `robots.txt` respected by default; configurable politeness delay.
- Errors surfaced to users are generic (`error: …` on stderr); details logged
  as structured `key=value` lines, no stack traces printed.
- `.env` gitignored; `.env.example` contains placeholders only.
