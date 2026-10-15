"""Wiring guard for the Outreach SPA follow-up controls.

Follow-up scheduling/cancellation is backend-complete, but the operator can only
reach it through the dashboard. This reads the static asset directly (no server,
no browser) and asserts the SPA calls each follow-up endpoint, so the controls
cannot silently disappear while the API still exists.
"""

from __future__ import annotations

from pathlib import Path

APP_JS = (
    Path(__file__).resolve().parents[2] / "app" / "dashboard" / "static" / "app.js"
)


def test_spa_wires_followup_endpoints() -> None:
    text = APP_JS.read_text(encoding="utf-8")
    assert '"/api/outreach/campaigns/" + camp.id + "/followups"' in text, (
        "the Outreach view must expose campaign-level follow-up scheduling"
    )
    assert '"/api/outreach/drafts/" + d.id + "/followups", {}' in text, (
        "each sent draft must expose follow-up scheduling"
    )
    assert '"/api/outreach/drafts/" + d.id + "/followups/cancel"' in text, (
        "each draft must expose follow-up cancellation"
    )


def test_spa_gates_followups_on_config() -> None:
    text = APP_JS.read_text(encoding="utf-8")
    assert "config.followups" in text, (
        "follow-up controls must read the config.followups flag instead of "
        "always enabling"
    )
