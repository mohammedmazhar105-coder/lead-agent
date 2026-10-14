# AGENTS.md

Guidance for AI coding agents working in this repository.

## Project

Lead Agent is a Python/SQLite CLI for local B2B lead **discovery,
research, scoring and export** for appointment-based businesses (US/UK). See
`README.md` for the product overview and `app/` for the code layout.

## Environment

- OS: Windows, shell: PowerShell. Do not use bash-isms or `grep -r`.
- Python venv: `.venv`. Run tooling through it:
  - Tests: `.\.venv\Scripts\python.exe -m pytest`
  - Lint: `.\.venv\Scripts\ruff.exe check app tests`
  - Types: `.\.venv\Scripts\python.exe -m mypy app`
  - Whitespace: `git diff --check`

## Workflow

1. Inspect the existing implementation before changing it. Find the code path
   that actually runs; do not infer behavior from filenames.
2. Use the relevant ECC skill or subagent (e.g. `tdd-workflow`,
   `security-review`, `code-reviewer`, `python-reviewer`).
3. For any confirmed bug, add a regression test that fails first, then fix.
4. Run pytest + Ruff + Mypy before claiming success. Report the actual command
   output, not an intended result.
5. Review the full diff (`git diff`) before committing.

## Architecture map

- Consult `docs/CODEMAPS/` (ARCHITECTURE / MODULES / FILES) before structural
  work — a new provider, package, command, table, or cross-layer change — instead
  of inferring behavior from filenames.
- After such a change lands, refresh both with `/update-codemaps`: it updates
  `docs/CODEMAPS/` and regenerates the Archify diagram (`validate` → `finalize` →
  `browser-check`; exact commands in `docs/TOOLING.md`). The `.archify/` render
  stays local and is gitignored.

## Git

- Never `git add .` / `git add -A`. Stage only intended files.
- Do not force-push, amend, or rewrite history unless explicitly asked.
- Commit only when asked, using `<type>: <description>` messages.
- Keep `app/` changes separate from `.opencode/` and `skills/` config changes.

## Do not break (security & ethics)

The authoritative, precedence rules live in the project skill
`.opencode/skills/lead-agent-invariants/SKILL.md` (always loaded via
`instructions`). Summary:

- SSRF protections and `robots.txt` handling in `app/research/fetcher.py`.
- Evidence grounding: every signal carries evidence; AI confidence is capped at
  `INFERRED`. No invented facts. Distinguish verified / inferred / unknown.
- No contact harvesting or social-graph scraping; no CAPTCHA/auth bypass.
- No paid APIs or external services without explicit approval. AI is optional and
  local/free only (e.g. Ollama); never run AI over the whole dataset without
  confirming scope and cost first.
- Outreach is gated and draft-first: separate draft approval and explicit
  campaign authorization are required before any send; all sends go through
  `app.outreach`. Real bulk sending stays disabled until the provider is
  verified and the campaign is authorized. Tests never send real email.

## Skill policy

- The project takes precedence over generic ECC skills. Skills that would bypass
  the invariants above (paid APIs, harvesting, social-graph scraping, or
  ungated sending) are denied in `.opencode/opencode.json` under
  `permission.skill`. Do not work around a denial.
- `tests/test_project_policy.py` enforces that the deny list and the invariants
  skill stay in place. Keep them in sync when the policy changes.

## Never touch

- `data/` holds user test output. Never stage, modify, or delete it.
- `.env` and any secrets. Never commit or log them.
