# TDD Evidence Report — Suppression-aware follow-up management (Schema v2)

Source plan: derived during this TDD run from the follow-up management brief
("suppression-aware follow-up drafting with reply/bounce cancellation"). No
`*.plan.md` was supplied; journeys below were written first.

## User journeys

1. As an operator, I want a follow-up draft created a set number of days after a
   sent message, so I can nudge prospects who did not reply without re-typing.
2. As an operator, I want follow-ups to reuse the parent's own evidence, so
   nothing new is invented.
3. As an operator, I want follow-up scheduling to be idempotent per
   `(campaign, business, step)`, so re-running it never double-creates a draft.
4. As an operator, I want a due-time gate, so a follow-up is held until its
   `due_at` passes rather than sent immediately.
5. As an operator, I want a reply or bounce to cancel a recipient's pending
   follow-ups and suppress the address, so no one is contacted again.
6. As an operator, I want opt-out (`suppress_recipient`) to cancel pending
   follow-ups, so an unsubscribe is honoured everywhere at once.
7. As an operator, I want databases on the previous schema to upgrade in place,
   so my existing data is not lost or corrupted.

## Task report

| Task | Execution summary | Validation command | RED | GREEN | Guaranteed by |
|---|---|---|---|---|---|
| Follow-up rendering | `followups.py`: `followup_settings`, `add_days`, `render_template_followup` | `pytest tests/test_outreach_followups.py` | assertions failing pre-implementation | pass | parent-evidence restatement |
| Service lifecycle | `schedule_followup`, `schedule_followups_for_campaign`, `cancel_followups`, `cancel_followups_for_email`, `suppress_recipient`, due gate | `pytest tests/test_outreach_followups.py` | assertions failing pre-implementation | pass | idempotent, suppression-aware scheduling |
| Schema v2 + migration | `step`/`follow_up_of`/`due_at`, `UNIQUE(campaign,business,step)`, dynamic column-intersection migration | `pytest tests/test_outreach_lifecycle.py` | `test_schema_behind_only_by_followup_columns_is_migrated` RED | pass | in-place additive upgrade |
| Dashboard API | 3 follow-up routes under `guard(csrf=True)`; config reports follow-ups | `pytest tests/dashboard/test_outreach_api.py` | endpoint cases RED | pass | CSRF + correct status codes |
| Migration FK regression | `PRAGMA legacy_alter_table` around drafts rename | `pytest tests/test_outreach_lifecycle.py -k foreign_key_resolvable` | `no such table: main.outreach_drafts_legacy` | 2 passed | send attempts survive migration |

Full-suite evidence: `.\.venv\Scripts\python.exe -m pytest` → **562 passed**.
Coverage: `.\.venv\Scripts\python.exe -m pytest --cov=app` → **92.57% total**
(`app/outreach/followups.py` 89%, `app/outreach/service.py` 85%,
`app/outreach/store.py` 97%).
Types: `.\.venv\Scripts\python.exe -m mypy app` → **Success: no issues found in
70 source files**.
Lint: `.\.venv\Scripts\ruff.exe check app tests` → **All checks passed!**
Whitespace: `git diff --check` (app/tests/docs) → clean.

## Regression bug found and fixed during acceptance

The migration was exercised against a database that already had
`outreach_send_attempts`. The drafts rebuild renames
`outreach_drafts → outreach_drafts_legacy`; on the running SQLite (**3.50.4**),
the modern `ALTER TABLE … RENAME` rewrote every other table's `REFERENCES`, so
`outreach_send_attempts.draft_id` was repointed at `outreach_drafts_legacy`.
Dropping that temporary table at the end of the migration left an upgraded
database unable to record any further send attempt:

```
sqlite3.OperationalError: no such table: main.outreach_drafts_legacy
```

`PRAGMA foreign_keys = OFF` does **not** suppress that rewrite. The fix sets
`PRAGMA legacy_alter_table = ON` immediately before the rename and restores it
(alongside `PRAGMA foreign_keys = ON`) in the `finally`. Regression test
`tests/test_outreach_lifecycle.py::test_migration_keeps_send_attempt_foreign_key_resolvable`
was confirmed RED with the exact error above, then GREEN. A raw FK re-check now
shows `draft_id` referencing `outreach_drafts`, and new attempts insert cleanly
with foreign keys enabled.

## Test specification

| # | What is guaranteed | Test file | Type | Result | Evidence |
|---|---|---|---|---|---|
| 1 | Config follows defaults (enabled, delay 3, max steps 2) and is overridable | `tests/test_outreach_followups.py` | unit | PASS | `pytest tests/test_outreach_followups.py` |
| 2 | A follow-up is created at `step+1`, restating parent evidence only | idem | unit | PASS | idem |
| 3 | Scheduling is idempotent per `(campaign, business, step)` | idem | unit | PASS | idem |
| 4 | Step cap (`> max_steps`) skips with `followup_skipped_max_steps` audit | idem | unit | PASS | idem |
| 5 | A not-yet-sent parent raises `ValueError("sent")` | idem | unit | PASS | idem |
| 6 | Empty/invalid recipient skips with `followup_skipped_no_recipient` | idem | unit | PASS | idem |
| 7 | Suppressed recipient skips with `followup_skipped_suppressed` | idem | unit | PASS | idem |
| 8 | A follow-up is held until `due_at` (audit `send_skipped_not_due`) | idem | unit | PASS | idem |
| 9 | Reply cancels pending children and suppresses the address | idem | unit | PASS | idem |
| 10 | Bounce cancels pending children and suppresses the address | idem | unit | PASS | idem |
| 11 | `suppress_recipient` cancels pending drafts for the address | idem | unit | PASS | idem |
| 12 | Campaign-wide scheduling is idempotent across all sent drafts | idem | unit | PASS | idem |
| 13 | Unknown parent/campaign raises `LookupError` | idem | unit | PASS | idem |
| 14 | Follow-ups disabled in config raises `ValueError("disabled")` | idem | unit | PASS | idem |
| 15 | Drafts one migration behind (only follow-up columns missing) upgrade in place | `tests/test_outreach_lifecycle.py:test_schema_behind_only_by_followup_columns_is_migrated` | unit | PASS | `pytest tests/test_outreach_lifecycle.py` |
| 16 | Migration keeps `outreach_send_attempts` FK resolvable | `tests/test_outreach_lifecycle.py:test_migration_keeps_send_attempt_foreign_key_resolvable` | unit | PASS | idem |
| 17 | Follow-up endpoints reject an unsent parent with 409 | `tests/dashboard/test_outreach_api.py` | integration | PASS | `pytest tests/dashboard/test_outreach_api.py` |
| 18 | Schedule + cancel endpoints round-trip a follow-up | idem | integration | PASS | idem |
| 19 | Follow-up endpoints return 404 for unknown ids | idem | integration | PASS | idem |
| 20 | `/api/outreach/config` reports the follow-up block (no secrets) | idem | integration | PASS | idem |

## Coverage and known gaps

- New surfaces: `tests/test_outreach_followups.py` (14), plus follow-up cases in
  `tests/test_outreach_lifecycle.py` (16 total) and
  `tests/dashboard/test_outreach_api.py` (22 total).
- `app/outreach/service.py` overall coverage is 85% (some pre-existing branches
  such as quiet-hours IANA tz data and retry back-off paths are exercised only
  when platform data is present).
- The follow-up SPA view was not added; the feature is backend + HTTP API +
  tests. A dashboard UI for scheduling follow-ups remains optional backlog.
- Suppression normalization confirmed: `store.is_suppressed` and
  `list_drafts_for_recipient` both normalize input; `add_suppression` normalizes
  on write. Send-time `_preflight_block` re-checks suppression.
- Provider readiness is **unverified**: the live email provider is not
  credentialed or capacity-tested here. Live/bulk sending stays disabled until
  the provider is verified and a campaign is explicitly authorized.

## Merge evidence (RED→GREEN)

Session was not committed (policy: no commits without explicit approval).

1. RED: follow-up unit/API assertions failing against the pre-change service;
   `test_schema_behind_only_by_followup_columns_is_migrated` failing against the
   single-marker migration; and the FK regression test failing with
   `sqlite3.OperationalError: no such table: main.outreach_drafts_legacy`.
2. GREEN: follow-ups module, schema v2, degradable migration, dynamic
   column-intersection rebuild, and `legacy_alter_table` fix →
   `pytest tests/test_outreach_followups.py tests/test_outreach_lifecycle.py
   tests/dashboard/test_outreach_api.py` pass (14 / 16 / 22).
3. Gates: `pytest` full suite → **562 passed**; `ruff check app tests` clean;
   `mypy app` clean (70 files); `pytest --cov=app` → **92.57%** ≥ 80 floor.
