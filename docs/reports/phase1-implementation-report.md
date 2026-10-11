# Lead Agent — Phase 1 Implementation Report

> **Historical document.** Written at HEAD `8c307d0`, before the Phase 1 audit
> fixes. The issues the audit found (AI budget/cache/robustness, research
> failure visibility, stale scores, score_stale export, unsupported-country
> rejection, etc.) were fixed afterwards; see the `test:`/`fix:` commit pairs
> on `main` after this report. Descriptions below reflect the code as it stood
> then, not necessarily current behavior.

**Date:** 2026-10-07 · **Branch:** `main` (local only, never pushed) · **HEAD:** `8c307d0`

---

## 1. What was built

A fully local Python 3.14 / SQLite system that discovers appointment-based
businesses (salons, med spas, wellness) in the US/UK, researches their public
websites politely, extracts evidence-backed signals, scores them, recommends an
automation package, and exports the results as CSV/JSON — driven by a CLI.

**Hard constraints honored:**

- No email/WhatsApp/SMS/LinkedIn outreach or messaging of any kind
- No contact harvesting (no personal email/phone harvesting for outreach)
- No CAPTCHA/paywall/auth bypass, no aggressive scraping — robots.txt honored,
  request delay enforced, bounded pages per site, TTL cache, explicit timeouts
- No invented facts — every signal stores an evidence span; confidence is only
  ever `VERIFIED` / `INFERRED` / `UNKNOWN`; AI output is capped at `INFERRED`
- AI is off by default and requires both `--ai` and
  `LEAD_AGENT_AI_ENABLED=true`; cost capped by `LEAD_AGENT_AI_MAX_CALLS`

## 2. Architecture & package layout

Layered, dependency direction is CLI → packages → database; no business logic
in the CLI (`app/cli/main.py` is thin dispatch only).

```
app/
  cli/            argparse dispatch, exit codes 0/1/2
  config/         Settings.from_env + JSON defaults (all tunables)
  database/       schema, Repository, identity dedup
  discovery/      provider registry: overpass (OSM), fixture (offline)
  research/       robots-aware fetcher, HTML→text, research service
  extraction/     rule-based signal extraction with evidence spans
  scoring/        evidence-based scoring engine
  opportunities/  packages, grounding, rule + AI analyzers
  exporters/      lead rows → CSV / JSON
```

Replaceable seams are constructor-injected (`session`, `settings`,
`repository`), which is what makes the network layers testable offline.

## 3. Data model & storage

SQLite via stdlib `sqlite3` (`app/database/schema.py`), tables:
`businesses`, `locations`, `sources`, `signals`, `lead_scores`,
`opportunities`. JSON columns carry contributions, pains, opportunities.

- Confidence enforced at schema/CHECK level where applicable
- `signals`: `UNIQUE (business_id, key, source_url)` — re-research is idempotent
- `opportunities`: `UNIQUE (business_id, analysis_type)` — upsert via
  `INSERT OR REPLACE`
- Identity dedup (`app/database/dedup.py`) by normalized domain, phone, address,
  and name+city — verified rerun of discovery adds 0 new rows

## 4. Discovery providers

- **Overpass/OSM** (`app/discovery/overpass.py`): Nominatim geocode with `q`
  in the query string, bounded radius (city 8 km / region 40 km), config-driven
  OSM tag mapping per category (`categories.json`), same-name element grouping,
  nameless entries dropped.
- **Fixture** (`app/discovery/fixture.py`): offline JSON for tests/demos —
  `examples/demo_fixture.json` ships with the repo.
- Registry (`registry.py`) raises `ValueError("unknown discovery provider
  'x'; known providers: overpass, fixture")` — surfaced as CLI exit 1 on stderr.

## 5. Research & politeness

`app/research/fetcher.py`: `robots.txt` fetched and honored
(`LEAD_AGENT_RESPECT_ROBOTS=true`), configurable delay between requests
(`LEAD_AGENT_REQUEST_DELAY_SECONDS`, default 1.0 s), SHA-256 JSON disk cache
with TTL, hard `LEAD_AGENT_HTTP_TIMEOUT`, `LEAD_AGENT_MAX_PAGES_PER_SITE`
cap, identifiable `LEAD_AGENT_USER_AGENT` (placeholder contact in
`.env.example` — operators must set a real one). All HTTP goes through
injected `requests` sessions with explicit timeouts; failures degrade to
logged `key=value` structured warnings, never crashes.

## 6. Signal extraction & grounding

- HTML→text with script/style stripping; same-domain link discovery
  (`app/research/text.py`)
- Rule extraction stores value + **±60-char evidence span** per signal
  (`app/extraction/extractor.py`); metadata signals derived only from recorded
  facts (`appointment_based`, `multiple_locations`)
- Grounding (`app/opportunities/grounding.py`): claim is grounded iff the
  ordered token-joined signal key (underscores→spaces) appears in the claim,
  or a shared token ≥6 chars appears in the evidence. Order-sensitive — a
  `set` was deliberately avoided (PYTHONHASHSEED would randomize it)
- Every analysis stores `grounded` / `ungrounded_claims`; ungrounded AI claims
  are never counted as evidence

## 7. Scoring engine

Four components × 25 pts (fit / complexity / automation / buying), each
weighted by strongest evidence confidence (`VERIFIED ×1.0`, `INFERRED ×0.5`,
`UNKNOWN ×0.0`), capped at 25, rounded **half-up per component**, total =
sum (0–100).

| 80–100 HOT | 65–79 WARM | 50–64 POSSIBLE | 0–49 LOW PRIORITY |

Boundary tests pin 79→WARM, 80→HOT, 64→POSSIBLE, 65→WARM. All weights,
multipliers, bands and signal→fact mappings live in
`app/config/defaults/scoring.json` — no magic constants in code.

## 8. Opportunity analysis & packages

- **Packages** (`packages.json`, 3 tiers): priority-descending first match;
  enterprise (≥5 locations or score≥80 & complexity≥18), multi (≥2 locations or
  score≥65), basic (empty requirements = catch-all). Unknown requirement key
  or combinator raises `ValueError` naming the key. Value estimates
  (300/650/800 monthly) config-driven.
- **Rule analyzer** (`opportunities/rules.py`): pains = deduplicated
  `OPERATIONAL` signals with labels + evidence; opportunities from 8
  present/absent rules in `opportunities.json`; confidence = weakest *cited*
  fact — absent rules cite nothing, so a no-signal analysis is `UNKNOWN`.
- 19 signal rules with labels in `signal_rules.json`.

## 9. AI integration (optional)

`AIAnalyzer` posts to any OpenAI-compatible `/chat/completions`. It is
**local-first**: the default `LEAD_AGENT_AI_BASE_URL` is a local Ollama server
(`http://localhost:11434/v1`) with model `ibm/granite4.2:8b`, so no API key is
needed and no data leaves the machine; `analyze --ai --small` uses
`LEAD_AGENT_AI_SMALL_MODEL` (default `llama3.2:3b`). Point the base URL at a
remote endpoint (OpenAI, OpenRouter) to change backends — remote endpoints then
require a key. Typed errors: disabled without both flag + env, missing key,
non-2xx status, invalid JSON. Response schema-validated, claims grounded,
confidence forced to ≤ `INFERRED`, `LEAD_AGENT_AI_MAX_CALLS` caps cost per
invocation. **Never enabled by default.**

## 10. Export & CLI

- `app/exporters/`: `build_lead_rows` joins business + latest score +
  analysis into uniform rows (unscored fields = `""`); CSV writer (RFC-style
  `csv.DictWriter`, parent dirs auto-created) and JSON writer; empty DB →
  `[]` / empty file.
- CLI (`python main.py …`): `discover`, `research`, `score`, `analyze`,
  `show`, `export`, `packages`. Exit codes: 0 OK, 1 handled error (message on
  **stderr**), 2 usage (no args prints help). Live-verified end-to-end:
  discover run1 `discovered=3 new=3` → run2 `new=0` (dedup) → research →
  score → analyze → show → `export --format both` wrote
  `leads_*.csv` + `leads_*.json` with correct joined columns.

## 11. Verification results (Stage 8)

| Gate | Command | Result |
|---|---|---|
| Tests | `python -m pytest tests/ -q` | **136 passed, 0 failed** |
| Coverage | `pytest --cov=app` | **91%** (1491 stmts / 131 missed), floor 80% |
| Lint | `ruff check .` | **All checks passed** (E,F,I,B,UP; line ≤100) |
| Types | `mypy app` | **No issues** (36 files) |
| Security | pattern scan for `sk-…`/passwords/secrets | Only dummy keys in test fixtures; `.env` gitignored; no stack traces to users |
| Live E2E | fixture discover → research → score → analyze → show → export | Verified on Windows PowerShell, incl. dedup rerun and error paths (exit 1/2) |
| Diff review | `git diff` per checkpoint | Only intended files; no remote operations ever performed |

TDD evidence report: `.claude/tdd/lead-agent-phase1.tdd.md`.
Commit history: 6 `test:` RED + 6 `feat:` GREEN checkpoint commits across
stages 2–7, plus scaffold, refactor and docs commits — 16 commits on `main`
before this report, none pushed (remote untouched).

## 12. Deviations, limitations & follow-ups

**Deviations from spec/config (as required to note):**

1. Exporters live in a new subpackage **`app/exporters/`** (modules
   `leads.py`, `csv_exporter.py`, `json_exporter.py`) rather than a single
   flat module — chosen for symmetry with the other `app/*` packages.
2. **`.opencode/opencode.json` lists `AGENTS.md` and `CONTRIBUTING.md` in its
   `instructions` array, but neither file exists in the repo.** Left as-is
   per instructions not to modify `.opencode/opencode.json`; called out here
   so it can be fixed deliberately (either create the files or remove the
   references).
3. Evidence report stored at `.claude/tdd/` (an acceptable location per the
   TDD workflow; no `docs/releases/` tree exists yet).

**Known limitations:**

- Live Overpass/Nominatim and real-website research are exercised only via
  injected-session unit tests; first real run should use a small `--limit`
- `logging_utils.py` coverage is 50% (logger setup path); live-network
  branches of `overpass.py`/`fetcher.py` are at 83–85% by design
- Phone numbers collected are stored as business contact *identity* for
  deduplication only — no messaging feature exists or is planned in Phase 1
- Windows CRLF warnings during `git commit` are benign (core.autocrlf)

**Suggested follow-ups:** live Overpass smoke against a real city; optional
HTML report exporter; dedup merge tool for already-duplicated historical rows;
CI workflow running pytest + ruff + mypy.
