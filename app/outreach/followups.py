"""Deterministic, grounded follow-up rendering for the outreach subsystem.

Follow-ups are always produced from the parent draft: they restate a weakness
that already carries evidence and link back to the message they follow up on.
There is deliberately no AI path here (a follow-up adds no new facts), and
nothing is sent without the normal review and campaign-send gates.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from app.models import Business
from app.outreach.drafting import DraftContent
from app.outreach.models import Campaign, Draft

DEFAULT_DELAY_DAYS = 3
DEFAULT_MAX_STEPS = 2
DEFAULT_SUBJECT_PREFIX = "Re: "
# Mirrors the drafting default; keeps the prefixed subject inside the validator
# limit instead of letting ``validate_draft`` reject an otherwise fine draft.
_MAX_SUBJECT_CHARS = 120


def followup_settings(config: Mapping[str, Any] | None) -> dict[str, Any]:
    """Resolve the ``followups`` block, applying offline-safe defaults.

    A missing or malformed block yields follow-ups disabled-by-default options
    exactly as the shipped configuration does, so an older config never breaks
    scheduling.
    """
    raw: Any = config.get("followups") if isinstance(config, Mapping) else None
    block: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    return {
        "enabled": bool(block.get("enabled", True)),
        "delay_days": max(0, int(block.get("delay_days", DEFAULT_DELAY_DAYS))),
        "max_steps": max(1, int(block.get("max_steps", DEFAULT_MAX_STEPS))),
        "subject_prefix": str(block.get("subject_prefix", DEFAULT_SUBJECT_PREFIX)),
    }


def add_days(now_iso: str, days: int) -> str:
    """Return ``now_iso`` shifted forward by ``days`` whole days.

    Both inputs and output use the same ISO-8601 form as
    :func:`app.database.repository.utc_now`, so the result compares correctly as
    a string. An unparseable ``now_iso`` falls back to the current time rather
    than raising into the scheduling path.
    """
    try:
        base = datetime.fromisoformat(now_iso)
    except (TypeError, ValueError):
        base = datetime.now(UTC)
    if base.tzinfo is None:
        base = base.replace(tzinfo=UTC)
    return (base + timedelta(days=max(0, days))).isoformat(timespec="seconds")


def render_template_followup(
    business: Business,
    parent: Draft,
    campaign: Campaign,
    *,
    step: int = 1,
    subject_prefix: str = DEFAULT_SUBJECT_PREFIX,
) -> DraftContent:
    """Deterministic follow-up that only restates the parent's own evidence."""
    name = business.name.strip() or "there"
    lines = [
        "Hi,",
        "",
        (
            f"I wanted to follow up on my earlier note about {name}. I know inboxes "
            "get busy, so I will keep this brief."
        ),
    ]
    top = parent.evidence[0] if parent.evidence else None
    if top is not None and top.detail.strip():
        detail = top.detail.strip()
        detail = detail[0].lower() + detail[1:]
        lines.extend(
            [
                "",
                f"Earlier I mentioned that {detail}.",
                "If that is still the case, a short call would show whether it is "
                "worth fixing.",
            ]
        )
    else:
        lines.extend(
            [
                "",
                "If improving how enquiries and bookings are handled is still on "
                "your list, a short call would show whether it is worth fixing.",
            ]
        )
    lines.extend(
        [
            "",
            "Would a quick chat this week be useful?",
            "",
            f"Best regards,\n{campaign.sender_name.strip() or 'The team'}",
        ]
    )

    subject = f"{subject_prefix}{parent.subject.strip()}".strip()
    if len(subject) > _MAX_SUBJECT_CHARS:  # pragma: no cover - defensive clamp
        subject = parent.subject.strip()[:_MAX_SUBJECT_CHARS]
    return DraftContent(
        subject=subject,
        body="\n".join(lines).strip(),
        model="followup-template",
        confidence=parent.confidence,
    )


__all__ = [
    "DEFAULT_DELAY_DAYS",
    "DEFAULT_MAX_STEPS",
    "DEFAULT_SUBJECT_PREFIX",
    "add_days",
    "followup_settings",
    "render_template_followup",
]
