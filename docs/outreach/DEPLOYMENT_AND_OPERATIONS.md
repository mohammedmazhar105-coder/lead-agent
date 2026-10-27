# Outreach deployment & operations

Operator-facing companion to `docs/outreach/PROVIDER_RUNBOOK.md`. It covers the
**signed unsubscribe / opt-out** feature's path to production, plus the
monitoring, incident-response and compliance work around live marketing sends.

It describes required operator actions. It does **not** claim any of them are
already done. As of authorship the code path is implemented and tested, but the
public endpoint is not hosted, no production signing secret is provisioned, and
live sending stays disabled (`LEAD_AGENT_OUTREACH_SENDING_ENABLED=false`,
`LEAD_AGENT_OUTREACH_PROVIDER=fake`).

> **File-safety note.** This file lives beside the protected
> `docs/outreach/PROVIDER_RUNBOOK.md`. Stage documentation by explicit path
> (`git add docs/outreach/DEPLOYMENT_AND_OPERATIONS.md`); never
> `git add docs/outreach/` or `git add -A`/`.`.

## 1. What the code already guarantees (verified)

- **Token is a bearer capability.** `app/outreach/tokens.py` mints
  `v1.<payload>.<signature>` (URL-safe base64 JSON payload; HMAC-SHA256 over the
  exact body; constant-time compare). The payload carries a keyed digest of the
  address (`h`), the draft id (`d`), the purpose (`p`) and an expiry (`x`) — no
  recipient address or other PII travels in the URL. Verification is size-bounded
  and fails closed (missing secret, malformed structure, bad signature, wrong
  types, unknown purpose, expiry).
- **Recipient-bound.** `app/dashboard/handlers/unsubscribe.py` resolves the
  address from the bound draft and re-derives the digest (constant-time compare),
  so a token acts only on the recipient it was issued for.
- **GET confirms; POST applies.** `GET /unsubscribe/{token}` only renders a
  confirmation page (so link scanners / mail prefetch cannot opt anyone out);
  `POST` calls `service.process_unsubscribe`, which suppresses the address,
  withdraws the matching marketing permission (never re-creating it) and cancels
  pending drafts, including scheduled follow-ups. Idempotent; suppression and
  permission stay independent (removing suppression does not restore permission;
  replies/bounces never do). Never redirects; responses are `Cache-Control:
  no-store`.
- **Fail-closed compliance gate.** Unless `LEAD_AGENT_OUTREACH_UNSUBSCRIBE_BASE_URL`
  is a **public HTTPS** URL and `LEAD_AGENT_OUTREACH_UNSUBSCRIBE_SECRET` is set
  (and a draft id exists), `build_unsubscribe_url` returns `""` and
  `check_compliance` blocks the marketing send. Plaintext `http:`, loopback hosts
  and `mailto:` are rejected; there is no `mailto:` fallback.
- **Log hygiene.** `app/dashboard/server.py::redact_log_message` rewrites the
  `/unsubscribe/{token}` segment to `/unsubscribe/<redacted>` in the request log
  (regression-tested over a real socket in `tests/dashboard/test_server.py`).
- **Dashboard auth/bind model.** `check_bind` refuses a non-loopback bind
  without `LEAD_AGENT_DASHBOARD_PASSWORD`, and refuses any-interface binds
  (`0.0.0.0`/`::`/`*`/empty) unless `LEAD_AGENT_DASHBOARD_ALLOW_ANY_BIND=true`
  *and* a password is set. Sessions are opaque random tokens; state-changing
  requests require a per-session CSRF token; cookies are `HttpOnly; SameSite=Strict`
  (plus `Secure` when `LEAD_AGENT_DASHBOARD_SECURE_COOKIES=true`).

## 2. Public HTTPS unsubscribe deployment design

The production URL shape is `https://<approved-public-host>/unsubscribe/{token}`.

### 2.1 Trust boundary (do not weaken the dashboard)

The opt-out route is the **only** deliberately unguarded route in the dashboard.
Everything else (discovery, research, outreach, sending) must stay behind the
dashboard password. The deployment must therefore publish exactly the
`/unsubscribe/` path to the internet and keep every other path private.

Preferred options, in order:

1. **Separate public listener (recommended).** Run a reverse proxy that routes
   `/unsubscribe/*` to the dashboard service and returns `404` for every other
   path, while the operator reaches the full dashboard over a VPN/private
   network or a second authenticated hostname. This avoids exposing the app's
   other routes at all.
2. **Single listener with strict path allow-listing.** Only if option 1 is
   infeasible: the proxy must allow-list `/unsubscribe/*` (GET/POST) and block
   everything else (`/api/*`, `/`, static assets) from the public interface.
   Dashboard auth is *not* a substitute for path filtering — an unauthenticated
   visitor must never reach `/api/*`.

In both cases:

- Terminate TLS at the proxy with a certificate for the public host; redirect
  plaintext HTTP to HTTPS at the edge.
- Do **not** trust client-supplied forwarding headers for scheme/host decisions
  in app code. The app derives `scheme` from `LEAD_AGENT_DASHBOARD_SECURE_COOKIES`,
  not from `X-Forwarded-Proto`.
- Set the proxy request body/URL length limits modestly; tokens are bounded in
  code (`app.outreach.tokens.MAX_TOKEN_CHARS`) and need no large bodies.

### 2.2 Components and configuration

| Concern | Setting / component | Notes |
|---|---|---|
| Public base URL | `LEAD_AGENT_OUTREACH_UNSUBSCRIBE_BASE_URL` | `https://<host>` (the link is `{base}/{token}`). Non-HTTPS blocks sends. |
| Signing secret | `LEAD_AGENT_OUTREACH_UNSUBSCRIBE_SECRET` | High-entropy; from a secret manager, not a committed file. Empty disables the endpoint (503). |
| Link lifetime | `LEAD_AGENT_OUTREACH_UNSUBSCRIBE_TOKEN_TTL_DAYS` | Default 180 days. |
| Secure cookies | `LEAD_AGENT_DASHBOARD_SECURE_COOKIES=true` | Required when served over HTTPS so the session cookie is `Secure` and the app treats requests as HTTPS. |
| Bind address | `LEAD_AGENT_DASHBOARD_HOST` | Keep `127.0.0.1` behind the proxy; bind the proxy to the public interface, not the app. |
| Bind auth | `LEAD_AGENT_DASHBOARD_PASSWORD` | Required for any non-loopback bind. |
| Any-bind opt-in | `LEAD_AGENT_DASHBOARD_ALLOW_ANY_BIND` | Leave `false`; prefer a loopback app + public proxy. |
| Health | `GET /api/health` | Use internally (proxy/uptime monitor). Do not publish it. |

### 2.3 Secret provisioning and rotation

- Generate the signing secret in the secret manager (e.g. 32+ random bytes,
  base64). Inject it as `LEAD_AGENT_OUTREACH_UNSUBSCRIBE_SECRET` at process start;
  never write it to `.env` in a repo, logs, tickets or dashboards.
- The secret signs **and** derives the address digest, so rotating it invalidates
  every outstanding unsubscribe link (recipients clicking an old link would get a
  400). Rotation therefore needs a plan: either accept a bounded window of broken
  links or add a key-id/dual-secret verification step in a *separate authorized
  change*. Until such a change exists, treat rotation as disruptive and rare.
- Rotate immediately if the secret may have leaked, then re-issue any email still
  in flight with fresh links.

### 2.4 Health checks, logs, error handling

- **Liveness/readiness:** poll `GET /api/health` from inside the private network.
- **Access logs:** the app redacts `/unsubscribe/{token}` by default. Ensure the
  reverse proxy also redacts or omits query strings and the token path segment
  from its own access log (a proxy log would otherwise defeat the app's
  redaction).
- **Error handling:** the endpoint returns `503` when no secret is configured and
  `400` for invalid/expired/forged tokens, without revealing whether an address
  exists. Alert on sustained `503`s (misconfiguration) and on high `400` rates
  (stale links or probing).
- **Uptime/preview:** monitor `https://<host>/unsubscribe/invalid` and expect a
  `400` (proves routing + TLS without needing a real token).

### 2.5 Safe non-production test procedure

1. Stand up the proxy + app in a staging environment with a **staging** host,
   staging `LEAD_AGENT_OUTREACH_UNSUBSCRIBE_SECRET` and `..._BASE_URL=https://<staging-host>`.
2. Keep `LEAD_AGENT_OUTREACH_PROVIDER=fake` so nothing leaves the machine.
3. Seed a draft with a test recipient using the fake provider.
4. `GET https://<staging-host>/unsubscribe/{token}` → expect the confirmation page
   and **no** state change.
5. `POST` the same token → expect success, then confirm the address is suppressed
   and permission withdrawn (dashboard suppression view).
6. Re-`POST` → expect idempotent success. Try an expired/forged/tampered token →
   expect `400` and no state change.
7. Confirm the access logs show `/unsubscribe/<redacted>` and no raw token.

### 2.6 Required operator decisions (blocking)

- Approved public hostname (and which domain owns it).
- Hosting target + reverse proxy of choice, and whether the dashboard is
  published separately or path-filtered.
- TLS certificate source and renewal mechanism.
- Secret manager, secret owner, and rotation policy.
- Whether staging infrastructure exists (needed before any live send).

## 3. Provider capabilities and limitations (code audit)

- **Default is `FakeEmailProvider`** (`LEAD_AGENT_OUTREACH_PROVIDER=fake`): no
  network I/O; records what would have been sent. The service still refuses real
  SMTP sends unless `LEAD_AGENT_OUTREACH_SENDING_ENABLED=true`.
- **SMTP is the only real transport** (`SmtpEmailProvider`): STARTTLS with a
  verifying `ssl.create_default_context()` (certificate **and** hostname checked),
  optional username/password (`SMTP AUTH`). TLS failure never falls back to
  plaintext. Credentials and message bodies are never logged.
- **Not implemented / not verified:** OAuth2 (XOAUTH2) SMTP auth, any HTTP
  API-based sending provider (SES/SendGrid/Postmark/etc.), IMAP/inbound
  processing, DSN/bounce webhook ingestion, and provider-side suppression sync.
  Adding any of these is a **new integration** and requires separate
  authorization and a design.
- **Limits are locally enforced, not provider-confirmed:**
  `outreach_daily_limit` / `outreach_hourly_limit` and
  `outreach_min_send_interval_seconds` are local pacing. They do not prove the
  provider's quota or rate policy.
- **If the intended provider requires OAuth2 or API delivery, treat delivery as
  BLOCKED** and produce a separate technical design. Do not assume a consumer or
  transactional email service permits cold B2B prospecting.

## 4. Sender-domain and provider-policy checklist (operator, evidence-based)

The domain owner must verify, with evidence, and record the result:

- [ ] Domain ownership (registrar/DNS control) for the sender domain.
- [ ] **SPF** present and authorizing the sending source.
- [ ] **DKIM** signing configured (selector + key supplied by the provider) and
      verifying.
- [ ] **DMARC** published with an alignment policy appropriate to the volume.
- **Alignment** between the From domain, the SMTP/return-path domain and the
  provider's requirements.
- **Sender address** valid and monitored; `LEAD_AGENT_OUTREACH_REPLY_TO` set to a
  mailbox someone actually reads.
- **Provider sender verification** completed for that address.

Do not write DNS records by hand from this document; obtain them from the chosen
provider and have the domain owner apply and verify them.

### Provider policy

- Verify the chosen provider's current acceptable-use policy against the planned
  outreach purpose using authoritative sources. If permission for cold B2B
  prospecting cannot be established, this is **blocked** — do not send.
- Do not assume transactional-email services permit unsolicited commercial
  outreach. Do not use an operational/company mailbox (e.g. the DotSalon mailbox)
  for cold prospecting.
- No provider is contacted from the repository or by the agent.

## 4b. Replies and bounces (manual today)

Reply and bounce handling is **manual**: an operator records
`POST /api/outreach/drafts/{id}/reply` or `/bounce`, which suppresses the address
and cancels pending follow-ups. There is no inbound-mail, DSN or complaint
processing. Operationally:

- Route replies to a monitored mailbox and have an operator record them.
- Watch for hard/soft bounces out-of-band (provider console) and record them;
  soft bounces should be retried per provider guidance, hard bounces suppressed.
- Treat spam complaints as immediate suppression + incident.
- Keep the dashboard suppression list
  (`GET/POST/DELETE /api/outreach/suppression`) reconciled with provider-side
  suppression once a provider is chosen.

## 4c. Meetings, attendance and conversion (manual today)

There is **no calendar, CRM, inbound-mail or provider-webhook integration**.
Delivery is not tracked at all, and an open or a send is not a booking. Meeting
outcomes are recorded by an operator with evidence through
`POST /api/outreach/drafts/{id}/outcome` (or the Outreach card controls):

- `BOOKED` requires a non-empty reference (calendar confirmation, reply, etc.).
- `ATTENDED` / `NO_SHOW` is allowed only after a booking is recorded.
- `CONVERTED` / `NOT_CONVERTED` is allowed only after attendance is recorded as
  attended.
- Duplicate and out-of-order recordings are rejected. There is no delete/edit
  endpoint; correcting a record is a manual, reviewed database operation.
- `UNKNOWN` attendance or conversion means **not recorded**, never "no". A
  draft with no outcome row is `NOT_BOOKED`, not a negative outcome.
- Only `SENT`/`REPLIED` drafts are eligible. Sending an email never creates an
  outcome, and no campaign metric may claim bookings from sends or opens.
- Report bookings/attendance/conversion only from these recorded rows, and state
  the recording method and date range. Unknown values must stay unknown.

Before relying on these numbers, the operator must define who records outcomes,
where the evidence lives (calendar/CRM/reply mailbox), and how often the
dashboard is reconciled. Until then, treat all outcome reporting as incomplete.

## 4c. Compliance review checklist (operator/legal)

Obtain a documented review of: jurisdiction and recipient location; outreach
purpose and legal basis; consent or other permitted basis; sender identity and
contact details; opt-out wording and processing; retention and data
minimization; complaint and suppression handling. This repository provides
controls, not legal clearance. Do not send while review is pending.

## 5. Monitoring, auditability and incident response

### 5.1 Signals to watch

- Repeated `BLOCKED`/`FAILED` send attempts in `outreach_send_attempts` (query the
  audit log or the dashboard).
- SMTP authentication or TLS failures surfaced as send errors (never as plaintext
  fallback).
- `503` from `/unsubscribe/*` (unsubscribe secret missing/misconfigured).
- Elevated `400` rates on `/unsubscribe/*` (stale links or probing).
- Quiet-hours blocks and daily/hourly limit blocks (unexpected volume).

### 5.2 Audit records

The engine writes audit events (`store.record_audit`) for permission, suppression,
withdrawal, unsubscribe processing, draft cancellation, send attempts and skips.
Restrict audit-record access to the same trust level as the dashboard; audit
details intentionally avoid tokens and avoid full addresses where possible. Do
not export audit records to third-party monitoring without approval.

### 5.3 Stop sending immediately (verified rollback)

The verified hard stops, in order of certainty:

1. `LEAD_AGENT_OUTREACH_SENDING_ENABLED=false` — with the real transport
  (`provider=smtp`) this blocks every send at the preflight gate
  (`service._preflight_block`). This is the default.
2. `LEAD_AGENT_OUTREACH_PROVIDER=fake` — no network I/O at all, even if the flag
   were accidentally enabled. This is also the default.
3. Pause/cancel the campaign (`POST /api/outreach/campaigns/{id}/status`) or
   revoke the dashboard password / stop the service.
4. As a last resort, remove network egress for the host.

Restart the send-running process after changing env, so the new values load.

### 5.4 Secret rotation

See 2.3. Rotate the unsubscribe signing secret and SMTP credentials on suspected
compromise; document the rotation and the follow-up link re-issue in the audit
log. Do not log the old or new secret.

### 5.5 Recovery after an incident

1. Stop sending (5.1/5.3) and preserve logs.
2. Identify the blast radius from `outreach_send_attempts` and audit records.
3. Suppress any address that complained or opted out; do not restore permission
   from a reply/bounce.
4. Fix the root cause (config, TLS, provider policy), re-run the non-production
   test in 2.5, then require a fresh live-send authorization before resuming.

## 6. Protected runbook reconciliation

`docs/outreach/PROVIDER_RUNBOOK.md` is protected (read-only for the agent) and is
**stale** in its **"## 4. Compliance → Operator prerequisites"** checklist: the
third bullet still warns that an empty base URL makes `build_unsubscribe_url`
return `mailto:unsubscribe@localhost?...`. That fallback no longer exists — the
function now returns `""` and the send is blocked.

Replacement wording for that bullet (for an authorized maintainer to apply):

```markdown
- [ ] **An empty or non-HTTPS base URL blocks the send.** When no public
      `https://` base URL is configured (or it is plaintext `http:`/loopback), or
      no signing secret is set, `build_unsubscribe_url` returns an empty string
      and `check_compliance` blocks every marketing send. There is no `mailto:`
      fallback; a missing or invalid opt-out path fails closed.
```

No other part of the protected runbook was altered; its bytes are unchanged.

## 7. Readiness status snapshot

- **Code (unsubscribe, gating, suppression, permission, follow-up cancellation,
  log redaction, HTTPS-only URL rule):** implemented and tested.
- **Public HTTPS unsubscribe endpoint:** not deployed (operator).
- **Production signing secret:** not provisioned (operator).
- **Sender-domain auth / provider policy:** not verified (operator/domain owner).
- **Reply/bounce processing:** manual only.
- **Live sending:** disabled.

This feature is **code-validated, not production-ready** until the operator
prerequisites above are met with evidence.
