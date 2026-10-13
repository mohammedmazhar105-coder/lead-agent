---
name: lead-agent-invariants
description: "Project hard rules for Lead Agent. Load before any task that touches research, scoring, AI, outreach, external services, or data. Overrides any conflicting third-party skill."
---

# Lead Agent Invariants (project-scoped, highest precedence)

These rules are project hard constraints. When any other skill, subagent, or
generic ECC workflow conflicts with them, **these win**. Do not use a conflicting
skill and do not work around it.

## 1. Grounding and evidence
- Every signal, score, and generated insight carries evidence from the collected
  source material. AI-derived confidence is capped at `INFERRED`.
- Never invent facts, weaknesses, prospects, personalization, or citations.
- Distinguish `verified` / `inferred` / `unknown` explicitly.

## 2. Local, free AI only
- The only AI engine is local Ollama over local models. No cloud AI, no paid API,
  no third-party inference service.
- Never run AI over the whole dataset without confirming scope and cost first.

## 3. No paid / external services without explicit approval
- Do not add or use paid APIs, external SaaS integrations, or remote scrapers
  (for example Apollo, Clay, ZoomInfo, Exa, Firecrawl, X API, LinkedIn API)
  unless the user explicitly requires it and supplies authorized credentials.
- Dependency changes that add network/paid services require explicit sign-off.

## 4. No contact harvesting or social-graph scraping
- No contact harvesting, no social-graph scraping, no `X`/LinkedIn graph walks,
  and no enrichment that dereferences people from a disallowed source.
- No CAPTCHA, auth, rate-limit, or access-control bypass.
- Respect `robots.txt` and the SSRF protections in `app/research/fetcher.py`.
  All outbound research goes through that fetcher; never bypass it.

## 5. Gated, draft-first outreach
- Outreach is draft-first: a human approves the draft, and a *separate* explicit
  campaign authorization is required before any send.
- Real bulk sending stays disabled until the email provider is verified AND the
  campaign is explicitly authorized.
- All sends go through `app.outreach` and the configured provider. No other
  skill, tool, or script may send email/DMs on this project's behalf.
- Never send real email from tests.
- Honor opt-out/suppression, bounce, and reply safeguards at all times.

## 6. Data and secrets
- Never modify, stage, delete, or clean the untracked `data/` directory.
- Never commit or log `.env`, credentials, tokens, or recipient data.

## How to apply
- If a proposed approach needs a paid API, contact harvesting, or sending without
  the gates above, stop and ask the user.
- Conflicting third-party skills (for example `lead-intelligence`,
  `connections-optimizer`, `social-graph-ranker`, `investor-outreach`,
  `email-ops`, `messages-ops`, `mailtrap-email-integration`, `social-publisher`,
  `exa-search`, `deep-research`, `x-api`, `data-scraper-agent`) are denied via
  `.opencode/opencode.json` under `permission.skill`. Do not work around the
  denial; use this project's own code paths instead.
