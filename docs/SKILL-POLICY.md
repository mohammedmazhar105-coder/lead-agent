# Skill policy (project precedence)

Lead Agent's invariants (see
`.opencode/skills/lead-agent-invariants/SKILL.md`) take precedence over generic
ECC skills. This document records **how** that precedence is applied and what is
actually enforced versus merely instructed.

## Two layers

| Layer | Mechanism | Strength |
|-------|-----------|----------|
| Enforced | `.opencode/opencode.json` → `permission.skill` deny list | Hard: the `skill` tool refuses a denied skill name |
| Instructed | Invariants skill added to `instructions` (always in context) + `AGENTS.md` precedence note | Soft: guidance the agent must follow |

The invariants skill is loaded on every session through `instructions`, so its
rules are in context even when no skill is invoked.

## Enforced denials

`permission.skill` defaults to `allow` and denies the following by name. Order
matters (last matching rule wins), so the broad `"*": "allow"` rule is listed
first.

| Skill | Why it conflicts with Lead Agent |
|-------|----------------------------------|
| `lead-intelligence` | Replaces Apollo/Clay/ZoomInfo; Exa/X/LinkedIn scraping; cold outreach |
| `connections-optimizer` | X/LinkedIn social-graph analysis and warm outreach |
| `social-graph-ranker` | Weighted X/LinkedIn social-graph ranking |
| `investor-outreach` | Cold-email drafting that bypasses the gated `app.outreach` flow |
| `email-ops` | Operating the real mail surface to send, not through `app.outreach` |
| `messages-ops` | Live DM/messaging operations |
| `mailtrap-email-integration` | External transactional-email sending service |
| `social-publisher` | External multi-platform publishing service (SocialClaw) |
| `exa-search` | Paid third-party neural-search API |
| `deep-research` | Firecrawl/Exa paid external services |
| `x-api` | Paid X/Twitter API integration |
| `data-scraper-agent` | Automated scraper building outside the SSRF/robots-respecting fetcher |

## What is not enforced

- The deny list does **not** delete or move any skill file. The shared `skills/`
  library is left intact.
- It does **not** remove the skill from being listed; it gates **invocation** via
  the `skill` tool. Directly reading a skill file by path is not blocked, so the
  instructed layer (invariants skill + `AGENTS.md`) covers that residual case.
- The 13 ECC skills already listed in `instructions` are trusted and stay
  loaded; none of them conflict with the invariants.

## Verification

`tests/test_project_policy.py` asserts that:

- the deny list matches the canonical set (no drift, no accidental removal),
- the default is `allow` and all actions are valid (`allow`/`ask`/`deny`),
- the invariants skill exists, is registered in `instructions`, and still
  contains the key rule keywords,
- `AGENTS.md` points at the invariants skill and the `permission.skill` policy.

Run it with `.\.venv\Scripts\python.exe -m pytest tests/test_project_policy.py`.
