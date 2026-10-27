# Architecture & Codemap Workflow

## Verified Archify CLI
- Entry: `node .agents/skills/archify/bin/archify.mjs`
- Verify: `node .agents/skills/archify/bin/archify.mjs doctor` (all checks ok)

## Reproducible regeneration (evidence)
Archify generates candidate JSON and HTML into timestamped directories under `.archify/<type>-<slug>-<YYYYMMDD-HHMMSS>/`. Existing artifacts show:
- `candidate.json` with `meta.output` referencing HTML
- Generated HTML present

To regenerate architecture artifacts using the existing tool (offline-capable, no paid hosting), follow the Archify `finalize` path documented in `.agents/skills/archify/SKILL.md` using a candidate. This is the supported, verified interface. Direct manipulation of `.archify/**` is not performed by this workflow.

## Codemap verification
- `scripts/verify-codemaps.py [root]`: validates `docs/CODEMAPS/{ARCHITECTURE.md,FILES.md,MODULES.md}` exist and are non-empty. Prints a JSON report (`ok: true|false`) and exits **0 when validation succeeds, 1 when any required codemap is missing or empty**. The optional first argument overrides the repository root (used by tests with temporary directories; the real `docs/CODEMAPS/` is never modified).
- Tests: `tests/test_codemaps_workflow.py` — happy path (`test_verify_codemaps_ok`), root-argument success (`test_verify_codemaps_root_argument_ok`), missing codemap (`test_verify_codemaps_missing_exits_nonzero`), empty codemap (`test_verify_codemaps_empty_exits_nonzero`).

## Staleness detection
- `scripts/check-codemap-staleness.py`: reports mtimes (codemaps, latest `.archify`, git HEAD) and warns if `head_newer_than_codemaps` or `archify_latest_newer_than_codemaps`. Deterministic metadata check; no file modifications.
- Tests: `tests/test_codemaps_workflow.py::test_staleness_script_runs`

## Constraints respected
- No changes to `.archify/**`, `.opencode/opencode.json`, `.env.outreach.example`, `report.md`, `docs/outreach/PROVIDER_RUNBOOK.md`, `data/`, OppleAI/global OpenCode config.
- Local-only; no external network required by verification scripts.
- Tests use no protected file modifications.