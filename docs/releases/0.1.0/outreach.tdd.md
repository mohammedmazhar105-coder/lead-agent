# TDD Evidence Report — Outreach (Phase 2, draft-first email)

Source plan: derived during this TDD run from the outreach feature brief
(no `*.plan.md` was supplied). Journeys below were written in Step 1.

## User journeys

1. As an operator, I want the assistant to point out evidence-backed weaknesses
   of a prospect so I can decide whether reaching out is worthwhile.
2. As an operator, I want a first-draft cold email that only restates recorded
   evidence, so nothing is invented.
3. As an operator, I want to supply the recipient address myself (never
   harvested), review each draft, and approve or reject it individually.
4. As an operator, I want sending to be impossible until I both enable it and
   approve a campaign, so nothing goes out by accident.
5. As an operator, I want a compliance footer (postal address + unsubscribe) and
   a suppression list enforced on every send, with a per-day volume cap.
6. As an operator, I want an audit trail of every send attempt.

## Task report

| Plan task | Execution summary | Validation command | RED | GREEN | Guaranteed by |
|---|---|---|---|---|---|
| Config + schema | `load_outreach()`, `Settings` outreach fields, 5 `outreach_*` tables | `pytest tests/test_outreach_service.py` | new tables/fields absent → store init failed | pass | store survives migration; settings parse |
| Eligibility | `find_weaknesses`/`assess_prospect` derive weaknesses from signals only | `pytest tests/test_outreach.py` | failing assertions pre-implementation | pass | evidence-grounded assessment |
| Drafting | template + local-AI drafter + `validate_draft` | `pytest tests/test_outreach.py` | failing assertions pre-implementation | pass | no banned/placeholder/ungrounded claims |
| Compliance | normalize email, footer, unsubscribe, suppression | `pytest tests/test_outreach.py` | failing assertions pre-implementation | pass | CAN-SPAM footer always present |
| Providers | `FakeEmailProvider` (default) + `SmtpEmailProvider` | `pytest tests/test_outreach.py` | failing assertions pre-implementation | pass | no network by default; no secret/body leak |
| Service orchestration | assess/campaigns/drafting/approve/send gating | `pytest tests/test_outreach_service.py` | send allowed when it should block | pass | double-gated sending |
| Dashboard API | `handlers/outreach.py` over the service | `pytest tests/dashboard/test_outreach_api.py` | wrong path-id parsing (query vs path) → 400/404 | pass | CSRF + gating over HTTP |
| SPA view | Outreach route + views in `app.js` | `pytest tests/e2e` | nav/shell applied after API green | 11 passed (incl. 1 outreach) | journey 3–4 in-browser |

Full-suite evidence: `python -m pytest` → **501 passed**.
Coverage: `python -m pytest --cov=app` → **94% total**
(`app/outreach/drafting.py` 96%, `providers.py` 97%, `service.py` 89%,
`handlers/outreach.py` 82%).
Types: `python -m mypy app` → **Success: no issues found in 69 source files**.
Lint: `ruff check app tests` → **All checks passed!**

Note on the RED gate: the dashboard outreach API first failed because the
path-parameter handler read `request.query_int("id")` instead of the captured
path id, producing 400/404 for valid campaign/draft ids. The failing
`tests/dashboard/test_outreach_api.py` cases were confirmed RED, then the
handler was fixed to use `_path_id(request)` before GREEN.

## Test specification

| # | What is guaranteed | Test file | Type | Result | Evidence |
|---|---|---|---|---|---|
| 1 | Weaknesses are derived from stored signals, each with evidence | `tests/test_outreach.py:test_weakness_from_operational_signal_is_verified` | unit | PASS | `pytest tests/test_outreach.py` |
| 2 | Eligibility/assessment reflects evidence (ineligible without a weakness; score floor) | `test_outreach.py:test_eligible_when_weakness_evidence_exists` / `test_ineligible_when_score_below_minimum` | unit | PASS | idem |
| 3 | Template draft restates only recorded weaknesses; falls back when none | `test_outreach.py:test_template_draft_references_business_and_weakness` / `test_template_fallback_without_weaknesses` | unit | PASS | idem |
| 4 | AI drafter requires AI enabled and a key for remote endpoints | `test_outreach.py:test_email_drafter_requires_*` | unit | PASS | idem |
| 5 | AI drafter posts to `/chat/completions`, no auth header on localhost, INFERRED result | `test_outreach.py:test_email_drafter_success_with_local_endpoint` | unit | PASS | idem |
| 6 | AI drafter surfaces non-200 / malformed / missing-field / transport errors as ValueError | `test_outreach.py:test_email_drafter_*` | unit | PASS | idem |
| 7 | `validate_draft` blocks banned phrases, placeholders and length problems | `test_outreach.py:test_validate_draft_*` | unit | PASS | idem |
| 8 | Email normalization/validation + unsubscribe URL + compliance problems | `test_outreach.py` (compliance) | unit | PASS | idem |
| 9 | SMTP send uses STARTTLS + login; failure never leaks body/credentials | `test_outreach.py:test_smtp_provider_*` | unit | PASS | idem |
| 10 | `build_provider` defaults to fake; fake records sends without network | `test_outreach.py` + `test_outreach_service.py` | unit | PASS | idem |
| 11 | Sending blocked unless enabled AND campaign approved; compliance config required | `tests/test_outreach_service.py:test_send_blocked_when_disabled` / `test_send_blocked_without_compliance_configuration` | unit | PASS | `pytest tests/test_outreach_service.py` |
| 12 | Suppressed recipient skipped + draft marked; per-day limit enforced; sent drafts not re-sent | `test_outreach_service.py:test_suppression_blocks_send_and_marks_draft` / `test_send_respects_daily_limit` / `test_send_success_and_idempotency` | unit | PASS | idem |
| 13 | Every attempt recorded (audit + send_attempts) | `test_outreach_service.py:test_audit_trail_records_lifecycle` | unit | PASS | idem |
| 14 | Outreach API: create/list/detail, CSRF rejection, 404s | `tests/dashboard/test_outreach_api.py` | integration | PASS | `pytest tests/dashboard/test_outreach_api.py` |
| 15 | Outreach API: generate drafts, set recipient, preview, approve, reject | `tests/dashboard/test_outreach_api.py` | integration | PASS | idem |
| 16 | Outreach API: send blocked when disabled / unapproved; config hides password | `tests/dashboard/test_outreach_api.py` | integration | PASS | idem |
| 17 | Browser: Outreach view opens and creates a campaign | `tests/e2e/test_dashboard_e2e.py:test_outreach_view_and_create_campaign` | E2E | PASS | `pytest tests/e2e` |

## Coverage and known gaps

- Overall `app` coverage **94%**. Lowest outreach module is
  `handlers/outreach.py` at 82% (remaining branches: malformed body shapes,
  suppression-delete edge cases).
- SMTP transport is never exercised over a real socket: `SmtpEmailProvider.send`
  is tested with a stubbed `smtplib.SMTP`. No real email is sent in any test.
- The AI drafter is tested against a stubbed session; no live Ollama call is made
  in the suite.
- Sending remains **disabled** by default; live capacity (hundreds/day) is a
  target, not a verified number, and is not claimed.

## Merge evidence

Session was not committed (per policy: no commits without explicit approval).
RED→GREEN sequence for this task:

1. RED: `pytest tests/dashboard/test_outreach_api.py` → valid-id requests 400/404
   (path vs query id bug); outreach unit assertions failing pre-implementation.
2. GREEN: fixed handler path-id parsing + completed modules →
   `pytest tests/test_outreach.py tests/test_outreach_service.py
   tests/dashboard/test_outreach_api.py` pass.
3. E2E: `pytest tests/e2e` → 11 passed (incl. the Outreach view test).
4. Gates: `pytest` full suite → 501 passed; `ruff check app tests` clean;
   `mypy app` clean (69 files).

## Addendum — outreach lifecycle & send-safety hardening (Phase 2 extension)

Source plan: derived during this TDD run from the outreach "14 required
capabilities" brief (edit/regenerate, bulk review, queue, campaign
pause/resume/cancel, reply/bounce tracking, quiet hours, hourly limit, pacing,
retries, schema migration). Journeys derived here, not from a `*.plan.md`.

User journeys:

- As an operator, I want to edit or regenerate a draft, so a change never sends
  an unreviewed message (editing clears approval).
- As an operator, I want to review many drafts at once, so triage is fast.
- As an operator, I want campaigns I can pause/cancel, so sending stops on demand.
- As an operator, I want reply/bounce tracking that suppresses bad addresses.
- As an operator, I want quiet hours, hourly caps and pacing, so I don't spam.

Task report (all validated with
`.\.venv\Scripts\python.exe -m pytest tests/test_outreach_lifecycle.py` —
**RED** pre-implementation, **GREEN** after):

| # | What is guaranteed | Test file or command | Test type | Result | Evidence |
|---|--------------------|----------------------|-----------|--------|----------|
| 1 | Editing revalidates and returns a draft to `DRAFT`, clearing approval | `tests/test_outreach_lifecycle.py` (edit cases) | unit | PASS | `pytest tests/test_outreach_lifecycle.py` |
| 2 | Editing is refused once a draft is sent (terminal) | idem | unit | PASS | idem |
| 3 | Regenerate keeps the draft id and re-drafts from the same evidence | idem | unit | PASS | idem |
| 4 | Bulk approve/reject updates only eligible ids and reports the rest | idem | unit | PASS | idem |
| 5 | Pause blocks sending; cancel is final | idem | unit | PASS | idem |
| 6 | Queue moves approved drafts to `QUEUED`, then send delivers them | idem | unit | PASS | idem |
| 7 | Hourly limit stops further sends in the same hour | idem | unit | PASS | idem |
| 8 | Quiet hours block sending (raises) | idem | unit | PASS | idem |
| 9 | Transient provider failure retries with exponential backoff (slept `[0.5, 1.0]`) | idem | unit | PASS | idem |
| 10 | Re-sending a sent draft is skipped idempotently (`send_skipped_duplicate` audit) | idem | unit | PASS | idem |
| 11 | Marking replied/bounced is terminal and suppresses the address | idem | unit | PASS | idem |
| 12 | Legacy `outreach_drafts` schema migrates additively and re-init is idempotent | idem | unit | PASS | idem |
| 13 | Outreach API exposes edit/regenerate/bulk/status/queue/reply/bounce with correct status codes | `tests/dashboard/test_outreach_api.py` | integration | PASS | `pytest tests/dashboard/test_outreach_api.py` |
| 14 | `/api/outreach/config` reports hourly limit + quiet hours + pacing (no secrets) | idem | integration | PASS | idem |

Coverage and known gaps:

- New lifecycle branches are covered by `tests/test_outreach_lifecycle.py`
  (14 tests). `ruff` and `mypy` clean across 69 files.
- Quiet-hours evaluation accepts `UTC`/`UTC±HH:MM`/IANA (falling back to UTC);
  the IANA path is only exercised when `zoneinfo` data is present (not on a bare
  Windows Python), so that branch is not asserted in CI.
- Retry timing is asserted via an injected `sleep` recorder, so tests never
  actually wait.

Merge evidence (RED→GREEN):

1. RED: `pytest tests/test_outreach_lifecycle.py` → new cases failing against the
   pre-change service (no edit/regenerate/queue/status/bulk/reply/bounce, no
   quiet-hour/hourly/retry gates); ruff flagged `UP017` before the fix.
2. GREEN: implemented models/schema migration/store/service/handlers →
   `pytest tests/test_outreach_lifecycle.py tests/dashboard/test_outreach_api.py`
   pass.
3. Gates: `pytest` full suite → 521 passed; `ruff check app tests` clean;
   `mypy app` clean (69 files).
