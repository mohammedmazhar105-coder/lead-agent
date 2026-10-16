"""Public unsubscribe intake (token-authenticated; no account or session).

An email recipient clicks the footer link and can opt out without an account.
The link carries a signed, expiring token that binds a draft, a keyed digest of
the recipient address and the message purpose (see :mod:`app.outreach.tokens`);
the token *is* the capability, so this route is deliberately **not** wrapped in
:meth:`DashboardApp.guard` (there is no ambient cookie authority to protect with
CSRF).

The token carries no recipient address: it holds a keyed digest of the address
and the originating draft id. The handler resolves the address from that draft
and re-derives the digest (constant-time compare), so the token is bound to that
exact recipient and cannot be replayed for anyone else.

A ``GET`` only renders a confirmation page and changes nothing, so an automated
link scanner or mail-client prefetch cannot unsubscribe anyone. The opt-out is
applied by the ``POST``. Responses never redirect to caller input, and never
echo the recipient address or the token back in a way that would leak whether an
address exists.
"""

from __future__ import annotations

import hmac
import html
import time
from typing import TYPE_CHECKING

from app.dashboard.http import Request, Response
from app.dashboard.router import Handler
from app.outreach import service
from app.outreach.models import MessagePurpose
from app.outreach.store import OutreachStore
from app.outreach.tokens import parse_unsubscribe_token, unsubscribe_email_digest

if TYPE_CHECKING:
    from app.dashboard.app import DashboardApp
    from app.dashboard.router import Router

_CONFIRM_TITLE = "Confirm unsubscribe"
_CONFIRM_MESSAGE = "Choose \u201cUnsubscribe\u201d to stop receiving marketing email from us."
_SUCCESS_TITLE = "You are unsubscribed"
_SUCCESS_MESSAGE = (
    "We will not send you further marketing email. No further action is needed."
)
_INVALID_TITLE = "This link is not valid"
_INVALID_MESSAGE = (
    "This unsubscribe link is invalid or has expired. Reply to the email and we "
    "will remove you manually."
)
_UNAVAILABLE_TITLE = "Unsubscribe is unavailable"
_UNAVAILABLE_MESSAGE = (
    "This service is not configured to process unsubscribe requests right now."
)


def _page(title: str, message: str, *, status: int, form_action: str = "") -> Response:
    parts = [
        "<!doctype html>",
        '<html lang="en"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        '<meta name="robots" content="noindex">',
        f"<title>{html.escape(title)}</title></head><body><main>",
        f"<h1>{html.escape(title)}</h1>",
        f"<p>{html.escape(message)}</p>",
    ]
    if form_action:
        action = html.escape(form_action, quote=True)
        parts.append(
            f'<form method="post" action="{action}">'
            '<button type="submit">Unsubscribe</button></form>'
        )
    parts.append("</main></body></html>")
    return Response.html(
        "\n".join(parts),
        status=status,
        headers={"Cache-Control": "no-store"},
    )


def _is_configured(app: DashboardApp) -> bool:
    return bool(app.engine_settings.outreach_unsubscribe_secret)


def _resolve(
    store: OutreachStore, secret: str, token: str, now: int
) -> tuple[str, MessagePurpose] | None:
    """Verify ``token`` and return the bound ``(email, purpose)``, or ``None``.

    Read-only: it resolves the draft the token was issued for and re-derives the
    address digest in constant time. A missing draft or a mismatched digest is
    rejected, so a token can only ever act on the recipient it was issued to.
    """
    claims = parse_unsubscribe_token(token, secret, now=now)
    if claims is None:
        return None
    draft = store.get_draft(claims.draft_id)
    if draft is None:
        return None
    expected = unsubscribe_email_digest(secret, draft.recipient_email)
    if not hmac.compare_digest(expected, claims.email_digest):
        return None
    return draft.recipient_email, claims.purpose


def unsubscribe_confirm(app: DashboardApp) -> Handler:
    """``GET`` a confirmation page; never changes state."""

    def handler(request: Request) -> Response:
        settings = app.engine_settings
        if not _is_configured(app):
            return _page(_UNAVAILABLE_TITLE, _UNAVAILABLE_MESSAGE, status=503)
        token = request.param("token")
        with app.open_engine() as repository:
            store = OutreachStore(repository.db)
            resolved = _resolve(
                store, settings.outreach_unsubscribe_secret, token, int(time.time())
            )
        if resolved is None:
            return _page(_INVALID_TITLE, _INVALID_MESSAGE, status=400)
        return _page(
            _CONFIRM_TITLE,
            _CONFIRM_MESSAGE,
            status=200,
            form_action=f"/unsubscribe/{html.escape(token, quote=True)}",
        )

    return handler


def unsubscribe_apply(app: DashboardApp) -> Handler:
    """``POST`` the opt-out for a valid token (idempotent)."""

    def handler(request: Request) -> Response:
        settings = app.engine_settings
        if not _is_configured(app):
            return _page(_UNAVAILABLE_TITLE, _UNAVAILABLE_MESSAGE, status=503)
        token = request.param("token")
        with app.open_engine() as repository:
            store = OutreachStore(repository.db)
            resolved = _resolve(
                store, settings.outreach_unsubscribe_secret, token, int(time.time())
            )
            if resolved is None:
                return _page(_INVALID_TITLE, _INVALID_MESSAGE, status=400)
            email, purpose = resolved
            try:
                service.process_unsubscribe(
                    store, email=email, purpose=purpose, reason="unsubscribe"
                )
            except ValueError:
                # Fail closed (a generic 400, never a 500).
                return _page(_INVALID_TITLE, _INVALID_MESSAGE, status=400)
        return _page(_SUCCESS_TITLE, _SUCCESS_MESSAGE, status=200)

    return handler


def register(router: Router, app: DashboardApp) -> None:
    # Intentionally unguarded: the signed token, not a session cookie, is the
    # capability. GET only confirms; POST performs the opt-out.
    router.get("/unsubscribe/{token}", unsubscribe_confirm(app))
    router.post("/unsubscribe/{token}", unsubscribe_apply(app))


__all__ = ["register"]
