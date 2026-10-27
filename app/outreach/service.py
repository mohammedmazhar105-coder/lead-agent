"""Outreach orchestration: assess -> draft -> review -> approve -> send.

The flow is draft-first and audited. Sending is the only step with an external
effect, and it refuses to run unless sending is explicitly enabled, the
campaign has been approved, the recipient is not suppressed, the message is
compliant and the daily limit has not been reached. Every attempt (including
blocked and failed ones) is recorded.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta, timezone, tzinfo

from app.config.defaults import load_outreach
from app.config.settings import Settings
from app.contacts.roles import rank_contacts
from app.database.repository import Repository, utc_now
from app.models import Business, EmailStatus
from app.opportunities.analyze import build_context
from app.outreach.compliance import (
    append_footer,
    build_unsubscribe_url,
    check_compliance,
    is_valid_email,
    normalize_email,
    render_footer,
)
from app.outreach.drafting import (
    DraftContent,
    EmailDrafter,
    render_template_draft,
    validate_draft,
)
from app.outreach.eligibility import assess_prospect, summarize
from app.outreach.followups import (
    add_days,
    followup_settings,
    render_template_followup,
)
from app.outreach.integrity import draft_content_fingerprint
from app.outreach.models import (
    AttendanceStatus,
    Campaign,
    CampaignStatus,
    ConversionStatus,
    Draft,
    DraftOutcome,
    DraftStatus,
    EligibilityStatus,
    MessagePurpose,
    PermissionBasis,
    PermissionRecord,
    PermissionStatus,
    ProspectAssessment,
    SendAttempt,
    SendStatus,
    SuppressionEntry,
)
from app.outreach.permissions import permission_evidence_problem
from app.outreach.providers import EmailProvider, OutgoingMessage, SendResult, build_provider
from app.outreach.store import OutreachStore

# Statuses a draft can be in when it is eligible to be sent. QUEUED rows were
# explicitly queued by an operator; APPROVED rows are sent directly.
_SENDABLE_STATUSES = (DraftStatus.APPROVED, DraftStatus.QUEUED)
# Statuses that are final: a draft here is never sent or regenerated again.
_TERMINAL_DRAFT_STATUSES = (
    DraftStatus.SENT,
    DraftStatus.REPLIED,
    DraftStatus.BOUNCED,
    DraftStatus.SUPPRESSED,
)
# Campaigns in these states are finished and cannot be revived or sent.
_FINAL_CAMPAIGN_STATUSES = (CampaignStatus.COMPLETED, CampaignStatus.CANCELLED)


def _resolve_timezone(name: str) -> tzinfo:
    """Resolve a timezone name without requiring the IANA database.

    Accepts ``UTC``/``GMT``, a numeric ``UTC±HH:MM`` offset, or an IANA name
    (used only when ``zoneinfo`` can load it). Unknown zones fall back to UTC so
    quiet-hours configuration never crashes a send.
    """
    text = (name or "UTC").strip()
    if text.upper() in ("", "UTC", "GMT", "Z"):
        return UTC
    digits = text[3:] if text[:3].upper() == "UTC" else ""
    if digits and len(digits) >= 2 and digits[0] in "+-":
        sign = 1 if digits[0] == "+" else -1
        body = digits[1:].replace(":", "")
        if body.isdigit() and len(body) in (2, 4):
            hours = int(body[:2])
            minutes = int(body[2:]) if len(body) == 4 else 0
            if hours <= 23 and minutes <= 59:
                return timezone(sign * timedelta(hours=hours, minutes=minutes))
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(text)
    except Exception:  # noqa: BLE001 - unknown zone falls back to UTC
        return UTC


def _is_quiet_hours(now_iso: str, settings: Settings) -> bool:
    start = settings.outreach_quiet_hours_start
    end = settings.outreach_quiet_hours_end
    if not (0 <= start <= 23 and 0 <= end <= 23) or start == end:
        return False
    try:
        moment = datetime.fromisoformat(now_iso)
    except ValueError:
        moment = datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    hour = moment.astimezone(_resolve_timezone(settings.outreach_timezone)).hour
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end


def _is_due(draft: Draft, now_iso: str) -> bool:
    """Whether a draft's due date has arrived (empty ``due_at`` means now).

    Follow-ups carry a ``due_at`` set when they are scheduled; the initial
    outreach draft has no due date and is always eligible. Both timestamps use
    the same ISO-8601 form as :func:`utc_now`, so this is a safe comparison.
    """
    if not draft.due_at:
        return True
    try:
        due = datetime.fromisoformat(draft.due_at)
        now = datetime.fromisoformat(now_iso)
    except (TypeError, ValueError):
        return True
    if due.tzinfo is None:
        due = due.replace(tzinfo=UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    return now >= due


def _send_with_retry(
    transport: EmailProvider,
    message: OutgoingMessage,
    settings: Settings,
    sleep: Callable[[float], None],
) -> SendResult:
    """Send once, then retry only transient failures with bounded backoff.

    Retries follow a FAILED attempt only, so a message is never delivered twice.
    """
    result = transport.send(message)
    retries = 0
    while (
        result.status is SendStatus.FAILED
        and result.retryable
        and retries < max(0, settings.outreach_send_max_retries)
    ):
        delay = max(0.0, settings.outreach_retry_backoff_seconds) * (2**retries)
        if delay:
            sleep(delay)
        retries += 1
        result = transport.send(message)
    return result



def assess(repository: Repository, business_id: int, settings: Settings) -> ProspectAssessment:
    """Assess one business for outreach eligibility."""
    context = build_context(repository, business_id, settings)
    return assess_prospect(
        context.business,
        context.score,
        context.signals,
        config=load_outreach(settings.outreach_file or None),
    )


def create_campaign(
    store: OutreachStore,
    *,
    name: str,
    goal: str = "",
    offer: str = "",
    sender_name: str = "",
    sender_email: str = "",
    reply_to: str = "",
    daily_limit: int = 0,
) -> Campaign:
    campaign = Campaign(
        name=name.strip(),
        goal=goal.strip(),
        offer=offer.strip(),
        status=CampaignStatus.DRAFT,
        sender_name=sender_name.strip(),
        sender_email=sender_email.strip(),
        reply_to=reply_to.strip(),
        daily_limit=max(0, int(daily_limit)),
    )
    created = store.create_campaign(campaign)
    assert created.id is not None
    store.record_audit(
        "campaign_created", entity_type="campaign", entity_id=created.id,
        detail={"name": created.name},
    )
    return created


def approve_campaign(store: OutreachStore, campaign_id: int) -> Campaign:
    campaign = store.get_campaign(campaign_id)
    if campaign is None:
        raise LookupError(f"campaign {campaign_id} not found")
    approved = store.approve_campaign(campaign_id)
    assert approved is not None
    store.record_audit(
        "campaign_approved", entity_type="campaign", entity_id=campaign_id,
        detail={}, 
    )
    return approved


def _draft_content(
    settings: Settings,
    business: Business,
    assessment: ProspectAssessment,
    campaign: Campaign,
    signals: Sequence[object],
    drafter: EmailDrafter | None,
) -> DraftContent:
    if settings.ai_enabled:
        engine = drafter or EmailDrafter(settings)
        return engine.draft(business, assessment, campaign, signals)  # type: ignore[arg-type]
    return render_template_draft(business, assessment, campaign)


def _discovered_recipient(
    repository: Repository, business: Business
) -> tuple[str, str]:
    """Best contact-discovered recipient for ``business`` (or none).

    Uses the shared contact ranking (role relevance, local/domain match,
    email confidence). Only VERIFIED addresses - observed published on a
    named source - are ever auto-filled; INFERRED addresses must be set by
    the operator explicitly, and UNKNOWN (no address) / INVALID addresses
    never become send-ready. Returns ``(email, recipient_source)``.
    """
    contacts = repository.contacts_for(business.id or 0)
    ranked = rank_contacts(
        contacts, business_domain=business.domain or business.website
    )
    for contact in ranked:
        if (
            contact.email_status is EmailStatus.VERIFIED
            and is_valid_email(contact.email)
        ):
            return contact.email, "contact_discovery"
    return "", ""


def generate_drafts(
    store: OutreachStore,
    repository: Repository,
    settings: Settings,
    campaign_id: int,
    business_ids: Sequence[int],
    *,
    recipients: Mapping[int, str] | None = None,
    drafter: EmailDrafter | None = None,
) -> list[Draft]:
    """Draft one email per eligible business; ineligible ones are skipped."""
    campaign = store.get_campaign(campaign_id)
    if campaign is None:
        raise LookupError(f"campaign {campaign_id} not found")
    config = load_outreach(settings.outreach_file or None)
    recipient_map = recipients or {}
    produced: list[Draft] = []
    for business_id in business_ids:
        context = build_context(repository, business_id, settings)
        assessment = assess_prospect(
            context.business, context.score, context.signals, config=config
        )
        if not assessment.eligible:
            store.record_audit(
                "draft_skipped", entity_type="business", entity_id=business_id,
                detail={"campaign_id": campaign_id, "reasons": list(assessment.reasons)},
            )
            continue
        content = _draft_content(
            settings, context.business, assessment, campaign, context.signals, drafter
        )
        validation = validate_draft(
            content,
            business=context.business,
            assessment=assessment,
            campaign=campaign,
            config=config,
        )
        email = recipient_map.get(business_id, "")
        source = "manual" if email.strip() else ""
        if not email.strip():
            # Pre-fill from contact discovery. Only VERIFIED addresses are
            # ever auto-used; INFERRED requires the operator to set the
            # recipient explicitly (review before use), and UNKNOWN/INVALID
            # addresses are never used at all.
            email, source = _discovered_recipient(repository, context.business)
        draft = Draft(
            campaign_id=campaign_id,
            business_id=business_id,
            recipient_email=email.strip(),
            recipient_source=source,
            subject=content.subject,
            body=content.body,
            status=DraftStatus.DRAFT,
            model=content.model,
            confidence=content.confidence,
            weakness_summary=summarize(assessment.weaknesses),
            evidence=assessment.weaknesses,
            validation=validation.problems,
            ungrounded_claims=validation.ungrounded,
        )
        saved = store.upsert_draft(draft)
        assert saved.id is not None
        store.record_audit(
            "draft_generated", entity_type="draft", entity_id=saved.id,
            detail={
                "campaign_id": campaign_id,
                "business_id": business_id,
                "model": saved.model,
                "valid": validation.ok,
            },
        )
        produced.append(saved)
    return produced


def approve_draft(store: OutreachStore, settings: Settings, draft_id: int) -> Draft:
    """Approve a single draft for sending, refusing invalid/unsafe drafts."""
    draft = store.get_draft(draft_id)
    if draft is None:
        raise LookupError(f"draft {draft_id} not found")
    if draft.status not in (DraftStatus.DRAFT, DraftStatus.FAILED):
        raise ValueError(f"draft {draft_id} cannot be approved from {str(draft.status)}")
    if draft.validation:
        raise ValueError("draft has validation problems; fix them before approving")
    if not draft.recipient_email.strip():
        raise ValueError("draft has no recipient email")
    if not is_valid_email(draft.recipient_email):
        raise ValueError("draft recipient email is not valid")
    if store.is_suppressed(draft.recipient_email):
        raise ValueError("draft recipient is suppressed")
    fingerprint = draft_content_fingerprint(
        recipient_email=draft.recipient_email,
        subject=draft.subject,
        body=draft.body,
        purpose=draft.purpose,
    )
    approved = store.set_draft_status(
        draft_id,
        DraftStatus.APPROVED,
        approved_at=utc_now(),
        approved_content_hash=fingerprint,
    )
    assert approved is not None
    store.record_audit(
        "draft_approved",
        entity_type="draft",
        entity_id=draft_id,
        detail={"content_hash": fingerprint},
    )
    return approved


def reject_draft(store: OutreachStore, draft_id: int, *, reason: str = "") -> Draft:
    draft = store.get_draft(draft_id)
    if draft is None:
        raise LookupError(f"draft {draft_id} not found")
    rejected = store.set_draft_status(draft_id, DraftStatus.REJECTED)
    assert rejected is not None
    store.record_audit(
        "draft_rejected", entity_type="draft", entity_id=draft_id,
        detail={"reason": reason},
    )
    return rejected


def _assessment_from_draft(draft: Draft) -> ProspectAssessment:
    """Reconstruct the grounded assessment recorded with a draft.

    Used to re-validate an edited draft against the same evidence it was written
    from, without re-running research.
    """
    return ProspectAssessment(
        business_id=draft.business_id or 0,
        status=EligibilityStatus.ELIGIBLE,
        eligible=True,
        weaknesses=draft.evidence,
        confidence=draft.confidence,
    )


def edit_draft(
    store: OutreachStore,
    repository: Repository,
    settings: Settings,
    draft_id: int,
    *,
    subject: str,
    body: str,
) -> Draft:
    """Replace a draft's subject/body, re-validate it and send it back to review.

    Editing clears any prior approval: an edited message must be approved again
    before it can be sent. Validation problems are stored (not raised) so the
    reviewer sees exactly what is wrong and approval later blocks.
    """
    draft = store.get_draft(draft_id)
    if draft is None:
        raise LookupError(f"draft {draft_id} not found")
    if draft.status in _TERMINAL_DRAFT_STATUSES:
        raise ValueError(f"draft {draft_id} cannot be edited from {str(draft.status)}")
    business = repository.get_business(draft.business_id) if draft.business_id else None
    if business is None:
        raise ValueError("draft has no resolvable business")
    campaign = store.get_campaign(draft.campaign_id or -1)
    if campaign is None:
        raise ValueError("draft has no resolvable campaign")
    config = load_outreach(settings.outreach_file or None)
    clean_subject = subject.strip()
    clean_body = body.strip()
    validation = validate_draft(
        DraftContent(
            subject=clean_subject,
            body=clean_body,
            model=draft.model,
            confidence=draft.confidence,
        ),
        business=business,
        assessment=_assessment_from_draft(draft),
        campaign=campaign,
        config=config,
    )
    updated = store.update_draft_content(
        draft_id,
        subject=clean_subject,
        body=clean_body,
        validation=validation.problems,
        ungrounded=validation.ungrounded,
        edited_at=utc_now(),
    )
    if updated is None:
        raise LookupError(f"draft {draft_id} not found")
    store.record_audit(
        "draft_edited", entity_type="draft", entity_id=draft_id,
        detail={"validation": list(validation.problems)},
    )
    return updated


def regenerate_draft(
    store: OutreachStore,
    repository: Repository,
    settings: Settings,
    draft_id: int,
    *,
    drafter: EmailDrafter | None = None,
) -> Draft:
    """Regenerate a draft's content from the business's current evidence.

    Terminal drafts are refused (never resurrect a sent/replied/bounced row).
    """
    draft = store.get_draft(draft_id)
    if draft is None:
        raise LookupError(f"draft {draft_id} not found")
    if draft.status in _TERMINAL_DRAFT_STATUSES:
        raise ValueError(f"draft {draft_id} cannot be regenerated from {str(draft.status)}")
    if draft.business_id is None:
        raise ValueError("draft has no business")
    campaign = store.get_campaign(draft.campaign_id or -1)
    if campaign is None:
        raise ValueError("draft has no resolvable campaign")
    config = load_outreach(settings.outreach_file or None)
    context = build_context(repository, draft.business_id, settings)
    assessment = assess_prospect(
        context.business, context.score, context.signals, config=config
    )
    if not assessment.eligible:
        raise ValueError("business is no longer eligible for outreach")
    content = _draft_content(
        settings, context.business, assessment, campaign, context.signals, drafter
    )
    validation = validate_draft(
        content,
        business=context.business,
        assessment=assessment,
        campaign=campaign,
        config=config,
    )
    regenerated = Draft(
        campaign_id=draft.campaign_id,
        business_id=draft.business_id,
        recipient_email=draft.recipient_email,
        recipient_source=draft.recipient_source,
        subject=content.subject,
        body=content.body,
        status=DraftStatus.DRAFT,
        model=content.model,
        confidence=content.confidence,
        weakness_summary=summarize(assessment.weaknesses),
        evidence=assessment.weaknesses,
        validation=validation.problems,
        ungrounded_claims=validation.ungrounded,
        created_at=draft.created_at,
    )
    saved = store.upsert_draft(regenerated)
    store.record_audit(
        "draft_regenerated", entity_type="draft", entity_id=saved.id,
        detail={"model": saved.model, "valid": validation.ok},
    )
    return saved


def queue_campaign(store: OutreachStore, campaign_id: int) -> list[Draft]:
    """Queue all approved drafts in a campaign for the next send batch."""
    campaign = store.get_campaign(campaign_id)
    if campaign is None:
        raise LookupError(f"campaign {campaign_id} not found")
    if not campaign.approved:
        raise ValueError("campaign must be approved before queueing drafts")
    queued = store.queue_campaign(campaign_id)
    store.record_audit(
        "campaign_queued", entity_type="campaign", entity_id=campaign_id,
        detail={"queued": len(queued)},
    )
    return queued


def set_campaign_status(
    store: OutreachStore, campaign_id: int, status: CampaignStatus
) -> Campaign:
    """Pause, resume, complete or cancel a campaign.

    Final campaigns (completed/cancelled) cannot be revived, and a campaign can
    never be pushed back to the pre-approval DRAFT state.
    """
    campaign = store.get_campaign(campaign_id)
    if campaign is None:
        raise LookupError(f"campaign {campaign_id} not found")
    if campaign.status in _FINAL_CAMPAIGN_STATUSES:
        raise ValueError(f"campaign is {str(campaign.status)}; it cannot be changed")
    if status in (CampaignStatus.DRAFT,):
        raise ValueError("campaign cannot be set back to DRAFT")
    updated = store.update_campaign_status(campaign_id, status)
    assert updated is not None
    store.record_audit(
        "campaign_status_changed", entity_type="campaign", entity_id=campaign_id,
        detail={"status": str(status)},
    )
    return updated


def bulk_review(
    store: OutreachStore,
    settings: Settings,
    draft_ids: Sequence[int],
    *,
    action: str,
) -> list[dict[str, object]]:
    """Approve or reject many drafts at once.

    Each draft is handled independently and its outcome reported, so one bad
    id does not stop the batch. This never sends anything: sending still
    requires the campaign-level send action and all safety gates.
    """
    if action not in ("approve", "reject"):
        raise ValueError("action must be 'approve' or 'reject'")
    results: list[dict[str, object]] = []
    for draft_id in draft_ids:
        try:
            if action == "approve":
                draft = approve_draft(store, settings, draft_id)
            else:
                draft = reject_draft(store, draft_id)
            results.append(
                {"id": draft_id, "ok": True, "error": "", "status": str(draft.status)}
            )
        except LookupError:
            results.append({"id": draft_id, "ok": False, "error": "not found", "status": ""})
        except ValueError as exc:
            results.append({"id": draft_id, "ok": False, "error": str(exc), "status": ""})
    return results


def mark_replied(store: OutreachStore, draft_id: int, *, note: str = "") -> Draft:
    """Record that a prospect replied; this stops all further contact."""
    draft = store.get_draft(draft_id)
    if draft is None:
        raise LookupError(f"draft {draft_id} not found")
    if draft.status in (DraftStatus.REPLIED, DraftStatus.BOUNCED):
        raise ValueError(f"draft {draft_id} is already {str(draft.status)}")
    updated = store.set_draft_status(draft_id, DraftStatus.REPLIED, replied_at=utc_now())
    assert updated is not None
    if is_valid_email(draft.recipient_email):
        store.add_suppression(draft.recipient_email, reason="replied", note=note)
    store.record_audit(
        "draft_replied", entity_type="draft", entity_id=draft_id, detail={"note": note}
    )
    cancel_followups(store, draft_id, reason="replied")
    return updated


def mark_bounced(store: OutreachStore, draft_id: int, *, note: str = "") -> Draft:
    """Record a permanent bounce; the address is suppressed from further sends."""
    draft = store.get_draft(draft_id)
    if draft is None:
        raise LookupError(f"draft {draft_id} not found")
    if draft.status in (DraftStatus.REPLIED, DraftStatus.BOUNCED):
        raise ValueError(f"draft {draft_id} is already {str(draft.status)}")
    updated = store.set_draft_status(draft_id, DraftStatus.BOUNCED, bounced_at=utc_now())
    assert updated is not None
    if is_valid_email(draft.recipient_email):
        store.add_suppression(draft.recipient_email, reason="bounce", note=note)
    store.record_audit(
        "draft_bounced", entity_type="draft", entity_id=draft_id, detail={"note": note}
    )
    cancel_followups(store, draft_id, reason="bounced")
    return updated


# --- manual outcomes ---------------------------------------------------
#
# No calendar, CRM or inbound-mail integration exists: bookings, attendance and
# conversions are entered by an operator. These helpers only ever record what
# an operator states, in order, and never infer an outcome from a send or open.


def _outcome_draft(store: OutreachStore, draft_id: int) -> Draft:
    draft = store.get_draft(draft_id)
    if draft is None:
        raise LookupError(f"draft {draft_id} not found")
    if draft.status not in (DraftStatus.SENT, DraftStatus.REPLIED):
        raise ValueError(
            "outcomes can only be recorded for sent or replied drafts"
        )
    return draft


def _outcome_base(draft: Draft, existing: DraftOutcome | None) -> DraftOutcome:
    if existing is not None:
        return existing
    return DraftOutcome(
        draft_id=draft.id,
        campaign_id=draft.campaign_id,
        business_id=draft.business_id,
    )


def record_booking(
    store: OutreachStore,
    draft_id: int,
    *,
    evidence: str,
    evidence_source: str = "",
    occurred_at: str = "",
    notes: str = "",
    recorded_by: str = "",
) -> DraftOutcome:
    """Record a booked meeting for a sent/replied draft.

    A booking needs an operator-supplied reference (for example a calendar
    confirmation); a send alone never books anything.
    """
    draft = _outcome_draft(store, draft_id)
    reference = evidence.strip()
    if not reference:
        raise ValueError("booking evidence is required")
    existing = store.get_outcome(draft_id)
    if existing is not None and existing.booked:
        raise ValueError(f"draft {draft_id} already has a recorded booking")
    base = _outcome_base(draft, existing)
    outcome = store.upsert_outcome(
        replace(
            base,
            booked_at=occurred_at or utc_now(),
            booking_evidence=reference,
            booking_source=evidence_source.strip(),
            notes=notes.strip() or base.notes,
            recorded_by=recorded_by.strip() or base.recorded_by,
        )
    )
    store.record_audit(
        "outcome_booked",
        entity_type="draft",
        entity_id=draft_id,
        detail={"evidence": reference, "source": evidence_source},
    )
    return outcome


def record_attendance(
    store: OutreachStore,
    draft_id: int,
    *,
    attended: bool,
    occurred_at: str = "",
    notes: str = "",
    recorded_by: str = "",
) -> DraftOutcome:
    """Record attendance for a booked meeting (true = attended, false = no-show)."""
    _outcome_draft(store, draft_id)
    existing = store.get_outcome(draft_id)
    if existing is None or not existing.booked:
        raise ValueError("record a booking before recording attendance")
    if existing.attendance is not AttendanceStatus.UNKNOWN:
        raise ValueError(f"draft {draft_id} already has recorded attendance")
    if existing.conversion is not ConversionStatus.UNKNOWN:
        raise ValueError("conversion is already recorded")
    outcome = store.upsert_outcome(
        replace(
            existing,
            attendance=(
                AttendanceStatus.ATTENDED if attended else AttendanceStatus.NO_SHOW
            ),
            attended_at=occurred_at or utc_now(),
            notes=notes.strip() or existing.notes,
            recorded_by=recorded_by.strip() or existing.recorded_by,
        )
    )
    store.record_audit(
        "outcome_attendance",
        entity_type="draft",
        entity_id=draft_id,
        detail={"attendance": str(outcome.attendance), "notes": notes},
    )
    return outcome


def record_conversion(
    store: OutreachStore,
    draft_id: int,
    *,
    converted: bool,
    occurred_at: str = "",
    notes: str = "",
    recorded_by: str = "",
) -> DraftOutcome:
    """Record whether an attended meeting converted (signed / did not sign)."""
    _outcome_draft(store, draft_id)
    existing = store.get_outcome(draft_id)
    if existing is None or not existing.booked:
        raise ValueError("record a booking before recording a conversion")
    if existing.attendance is not AttendanceStatus.ATTENDED:
        raise ValueError("attendance must be recorded as attended before conversion")
    if existing.conversion is not ConversionStatus.UNKNOWN:
        raise ValueError(f"draft {draft_id} already has a recorded conversion")
    outcome = store.upsert_outcome(
        replace(
            existing,
            conversion=(
                ConversionStatus.CONVERTED
                if converted
                else ConversionStatus.NOT_CONVERTED
            ),
            converted_at=occurred_at or utc_now(),
            notes=notes.strip() or existing.notes,
            recorded_by=recorded_by.strip() or existing.recorded_by,
        )
    )
    store.record_audit(
        "outcome_conversion",
        entity_type="draft",
        entity_id=draft_id,
        detail={"conversion": str(outcome.conversion), "notes": notes},
    )
    return outcome


def schedule_followup(
    store: OutreachStore,
    repository: Repository,
    settings: Settings,
    parent_draft_id: int,
    *,
    now: str | None = None,
) -> Draft | None:
    """Schedule the next follow-up for an already-sent draft.

    The follow-up is a new, independent draft at ``step = parent.step + 1`` that
    restates the parent's own evidence (no new facts). It returns the existing
    draft when one is already scheduled (idempotent), ``None`` when nothing
    should be scheduled (follow-ups disabled by step cap, no recipient, or a
    suppressed address), and raises ``ValueError`` when the parent was never
    sent or follow-ups are disabled in configuration.
    """
    parent = store.get_draft(parent_draft_id)
    if parent is None:
        raise LookupError(f"draft {parent_draft_id} not found")
    config = load_outreach(settings.outreach_file or None)
    options = followup_settings(config)
    if not options["enabled"]:
        raise ValueError("follow-ups are disabled in configuration")
    next_step = parent.step + 1
    if next_step > options["max_steps"]:
        store.record_audit(
            "followup_skipped_max_steps", entity_type="draft", entity_id=parent_draft_id,
            detail={"step": next_step, "max_steps": options["max_steps"]},
        )
        return None
    if parent.status is not DraftStatus.SENT:
        raise ValueError(
            f"draft {parent_draft_id} must be sent before a follow-up can be scheduled"
        )
    email = parent.recipient_email.strip()
    if not email or not is_valid_email(email):
        store.record_audit(
            "followup_skipped_no_recipient", entity_type="draft",
            entity_id=parent_draft_id, detail={"step": next_step},
        )
        return None
    if store.is_suppressed(email):
        store.record_audit(
            "followup_skipped_suppressed", entity_type="draft", entity_id=parent_draft_id,
            detail={"step": next_step, "email": normalize_email(email)},
        )
        return None
    if parent.business_id is None or parent.campaign_id is None:
        raise ValueError(f"draft {parent_draft_id} is missing a business or campaign")
    existing = store.draft_for(parent.campaign_id, parent.business_id, next_step)
    if existing is not None:
        return existing
    business = repository.get_business(parent.business_id)
    if business is None:
        raise LookupError(f"business {parent.business_id} not found")
    campaign = store.get_campaign(parent.campaign_id)
    if campaign is None:
        raise LookupError(f"campaign {parent.campaign_id} not found")
    content = render_template_followup(
        business,
        parent,
        campaign,
        step=next_step,
        subject_prefix=str(options["subject_prefix"]),
    )
    validation = validate_draft(
        content,
        business=business,
        assessment=_assessment_from_draft(parent),
        campaign=campaign,
        config=config,
    )
    now_iso = now or utc_now()
    followup = Draft(
        campaign_id=parent.campaign_id,
        business_id=parent.business_id,
        recipient_email=parent.recipient_email,
        recipient_source=parent.recipient_source,
        subject=content.subject,
        body=content.body,
        status=DraftStatus.DRAFT,
        model=content.model,
        confidence=content.confidence,
        weakness_summary=parent.weakness_summary,
        evidence=parent.evidence,
        validation=validation.problems,
        ungrounded_claims=validation.ungrounded,
        step=next_step,
        follow_up_of=parent.id,
        due_at=add_days(now_iso, int(options["delay_days"])),
    )
    saved = store.upsert_draft(followup)
    assert saved.id is not None
    store.record_audit(
        "followup_scheduled", entity_type="draft", entity_id=saved.id,
        detail={"parent_id": parent.id, "step": next_step, "due_at": saved.due_at},
    )
    return saved


def schedule_followups_for_campaign(
    store: OutreachStore,
    repository: Repository,
    settings: Settings,
    campaign_id: int,
    *,
    now: str | None = None,
) -> list[Draft]:
    """Schedule the next follow-up for every sent draft in a campaign.

    Already-scheduled follow-ups are returned as-is (idempotent); drafts that
    have exhausted their step budget, have no recipient, or whose recipient is
    suppressed are skipped.
    """
    campaign = store.get_campaign(campaign_id)
    if campaign is None:
        raise LookupError(f"campaign {campaign_id} not found")
    produced: list[Draft] = []
    for draft in store.list_drafts(campaign_id=campaign_id, status=DraftStatus.SENT):
        assert draft.id is not None
        scheduled = schedule_followup(store, repository, settings, draft.id, now=now)
        if scheduled is not None:
            produced.append(scheduled)
    return produced


def cancel_followups(
    store: OutreachStore, parent_draft_id: int, *, reason: str = ""
) -> list[Draft]:
    """Reject every pending follow-up scheduled directly off ``parent_draft_id``.

    Only immediate children that are still actionable (not SENT/REPLIED/BOUNCED/
    SUPPRESSED or already REJECTED) are cancelled, so a reply or bounce never
    touches an already-delivered message or an unrelated draft.
    """
    cancelled: list[Draft] = []
    for child in store.list_drafts(follow_up_of=parent_draft_id):
        if child.id is None:
            continue
        if child.status in _TERMINAL_DRAFT_STATUSES or child.status is DraftStatus.REJECTED:
            continue
        updated = store.set_draft_status(child.id, DraftStatus.REJECTED)
        if updated is None:
            continue
        store.record_audit(
            "followup_cancelled", entity_type="draft", entity_id=child.id,
            detail={"parent_id": parent_draft_id, "reason": reason},
        )
        cancelled.append(updated)
    return cancelled


def cancel_followups_for_email(
    store: OutreachStore, email: str, *, reason: str = ""
) -> list[Draft]:
    """Reject every pending draft (any step) addressed to ``email``."""
    cancelled: list[Draft] = []
    for draft in store.list_drafts_for_recipient(email):
        if draft.id is None:
            continue
        if draft.status in _TERMINAL_DRAFT_STATUSES or draft.status is DraftStatus.REJECTED:
            continue
        updated = store.set_draft_status(draft.id, DraftStatus.REJECTED)
        if updated is None:
            continue
        store.record_audit(
            "followup_cancelled", entity_type="draft", entity_id=draft.id,
            detail={"reason": reason, "via": "email"},
        )
        cancelled.append(updated)
    return cancelled


def suppress_recipient(
    store: OutreachStore, email: str, *, reason: str = "opt_out", note: str = ""
) -> SuppressionEntry:
    """Suppress an address and cancel any pending drafts to it.

    This is the single opt-out entry point: it records the suppression and
    rejects all not-yet-sent drafts (including scheduled follow-ups) so a
    suppressed recipient can never be contacted again.
    """
    entry = store.add_suppression(normalize_email(email), reason=reason, note=note)
    cancelled = cancel_followups_for_email(store, email, reason=reason)
    store.record_audit(
        "recipient_suppressed", entity_type="suppression", entity_id=entry.id,
        detail={"reason": reason, "cancelled": len(cancelled)},
    )
    return entry


@dataclass(frozen=True)
class UnsubscribeResult:
    """The outcome of honouring an opt-out. Carries no recipient address."""

    already_suppressed: bool
    permission_withdrawn: bool


def process_unsubscribe(
    store: OutreachStore,
    *,
    email: str,
    purpose: MessagePurpose | str = MessagePurpose.MARKETING,
    reason: str = "unsubscribe",
    note: str = "",
) -> UnsubscribeResult:
    """Honour an opt-out: suppress the address and withdraw its permission.

    Idempotent, so a repeated (or replayed) request is harmless. Suppression is
    the global do-not-contact list and is applied regardless of any recorded
    permission; the matching permission is withdrawn when present and is never
    re-created. Suppressing also rejects every not-yet-sent draft to the address
    (including scheduled follow-ups), so an already-approved draft can never be
    sent after the recipient opts out.
    """
    clean = normalize_email(email)
    if not is_valid_email(clean):
        raise ValueError("unsubscribe email is not valid")
    purpose_value = _coerce_purpose(purpose)
    already_suppressed = store.is_suppressed(clean)
    entry = suppress_recipient(store, clean, reason=reason, note=note)
    withdrawn = store.withdraw_permission(clean, purpose_value)
    store.record_audit(
        "unsubscribe_processed", entity_type="suppression", entity_id=entry.id,
        detail={
            "purpose": str(purpose_value),
            "already_suppressed": already_suppressed,
            "permission_withdrawn": withdrawn is not None,
        },
    )
    return UnsubscribeResult(
        already_suppressed=already_suppressed,
        permission_withdrawn=withdrawn is not None,
    )


def import_recipient(
    store: OutreachStore,
    draft_id: int,
    email: str,
    *,
    source: str = "manual",
    repository: Repository | None = None,
) -> Draft:
    """Attach a recipient address supplied by the operator (never harvested)."""
    if not is_valid_email(email):
        raise ValueError("recipient email is not valid")
    if repository is not None:
        # Known-bad addresses never become send-ready: if contact discovery
        # recorded this address as INVALID, refuse it outright instead of
        # letting it through to approval.
        contact = repository.contact_for_email(normalize_email(email))
        if contact is not None and contact.email_status is EmailStatus.INVALID:
            raise ValueError(
                "address is recorded INVALID by contact discovery and is not "
                "send-ready"
            )
    before = store.get_draft(draft_id)
    if before is None:
        raise LookupError(f"draft {draft_id} not found")
    was_approved = before.status in (DraftStatus.APPROVED, DraftStatus.QUEUED)
    updated = store.update_draft_recipient(draft_id, email, source)
    if updated is None:
        raise LookupError(f"draft {draft_id} not found")
    store.record_audit(
        "recipient_imported", entity_type="draft", entity_id=draft_id,
        detail={
            "source": source,
            # Approval is bound to the recipient: changing it invalidates any
            # prior approval so the draft must be re-reviewed before sending.
            "approval_invalidated": was_approved
            and updated.status is DraftStatus.DRAFT,
        },
    )
    return updated


def _coerce_purpose(purpose: MessagePurpose | str) -> MessagePurpose:
    try:
        return MessagePurpose(purpose)
    except ValueError as exc:
        raise ValueError(f"unknown permission purpose: {purpose!r}") from exc


def _coerce_basis(basis: PermissionBasis | str) -> PermissionBasis:
    try:
        return PermissionBasis(basis)
    except ValueError as exc:
        raise ValueError(f"unknown permission basis: {basis!r}") from exc


def record_permission(
    store: OutreachStore,
    *,
    email: str,
    basis: PermissionBasis | str,
    evidence: str,
    evidence_source: str,
    recorded_by: str,
    purpose: MessagePurpose | str = MessagePurpose.MARKETING,
) -> PermissionRecord:
    """Record (or re-record) documented permission to contact an address.

    Fails closed: the address must be valid and the evidence must name its
    source and the operator who recorded it and be substantial enough to
    review. Re-recording reactivates a previously withdrawn permission (fresh
    consent) and is audited.
    """
    clean = normalize_email(email)
    if not is_valid_email(clean):
        raise ValueError("permission email is not valid")
    purpose_value = _coerce_purpose(purpose)
    basis_value = _coerce_basis(basis)
    problem = permission_evidence_problem(
        evidence=evidence,
        evidence_source=evidence_source,
        recorded_by=recorded_by,
        email=clean,
    )
    if problem is not None:
        raise ValueError(problem)
    saved = store.record_permission(
        PermissionRecord(
            email=clean,
            purpose=purpose_value,
            basis=basis_value,
            evidence=evidence.strip(),
            evidence_source=evidence_source.strip(),
            recorded_by=recorded_by.strip(),
            status=PermissionStatus.ACTIVE,
        )
    )
    store.record_audit(
        "permission_recorded", entity_type="permission", entity_id=saved.id,
        detail={"email": clean, "purpose": str(purpose_value), "basis": str(basis_value)},
    )
    return saved


def withdraw_permission(
    store: OutreachStore,
    *,
    email: str,
    purpose: MessagePurpose | str = MessagePurpose.MARKETING,
    reason: str = "",
) -> PermissionRecord:
    """Withdraw recorded permission and cancel any pending drafts to the address.

    Raises ``LookupError`` when no permission is recorded so a caller can never
    believe an opt-out was honoured when it silently was not.
    """
    clean = normalize_email(email)
    purpose_value = _coerce_purpose(purpose)
    withdrawn = store.withdraw_permission(clean, purpose_value)
    if withdrawn is None:
        raise LookupError(f"no permission recorded for {clean}")
    cancelled = _cancel_drafts_in_review_for_email(
        store, clean, reason=reason or "permission_withdrawn"
    )
    store.record_audit(
        "permission_withdrawn", entity_type="permission", entity_id=withdrawn.id,
        detail={
            "email": clean,
            "purpose": str(purpose_value),
            "reason": reason,
            "cancelled": len(cancelled),
        },
    )
    return withdrawn


def _cancel_drafts_in_review_for_email(
    store: OutreachStore, email: str, *, reason: str = ""
) -> list[Draft]:
    """Reject every draft still in review (DRAFT) addressed to ``email``.

    Withdrawal only cancels drafts an operator has not approved yet. Already
    approved or queued drafts are left in place so the send gate can block them
    explicitly, producing an auditable BLOCKED attempt rather than silently
    dropping the message.
    """
    cancelled: list[Draft] = []
    for draft in store.list_drafts_for_recipient(email):
        if draft.id is None or draft.status is not DraftStatus.DRAFT:
            continue
        updated = store.set_draft_status(draft.id, DraftStatus.REJECTED)
        if updated is None:
            continue
        store.record_audit(
            "draft_cancelled_permission", entity_type="draft", entity_id=draft.id,
            detail={"reason": reason, "via": "email"},
        )
        cancelled.append(updated)
    return cancelled


def permission_active(
    store: OutreachStore,
    email: str,
    purpose: MessagePurpose | str = MessagePurpose.MARKETING,
) -> bool:
    """Whether an ACTIVE permission of ``purpose`` is recorded for ``email``."""
    return store.get_active_permission(email, _coerce_purpose(purpose)) is not None


def has_marketing_permission(store: OutreachStore, email: str) -> bool:
    """Whether an ACTIVE marketing permission is recorded for ``email``."""
    return permission_active(store, email, MessagePurpose.MARKETING)


def compose_outgoing(settings: Settings, draft: Draft) -> tuple[OutgoingMessage, list[str]]:
    """Compose the final message (with footer) and its compliance problems."""
    config = load_outreach(settings.outreach_file or None)
    unsubscribe_url = build_unsubscribe_url(
        settings.outreach_unsubscribe_base_url,
        draft.recipient_email,
        draft_id=draft.id,
        purpose=draft.purpose,
        secret=settings.outreach_unsubscribe_secret,
        ttl_days=settings.outreach_unsubscribe_token_ttl_days,
    )
    footer = render_footer(
        config=config,
        sender_name=settings.outreach_sender_name,
        sender_email=settings.outreach_sender_email,
        physical_address=settings.outreach_physical_address,
        unsubscribe_url=unsubscribe_url,
    )
    body = append_footer(draft.body, footer)
    problems = check_compliance(
        subject=draft.subject,
        body=body,
        sender_email=settings.outreach_sender_email,
        physical_address=settings.outreach_physical_address,
        unsubscribe_url=unsubscribe_url,
        config=config,
    )
    message = OutgoingMessage(
        sender_email=settings.outreach_sender_email,
        to_email=draft.recipient_email,
        subject=draft.subject,
        body=body,
        sender_name=settings.outreach_sender_name,
        reply_to=settings.outreach_reply_to,
    )
    return message, problems


def send_campaign(
    store: OutreachStore,
    settings: Settings,
    campaign_id: int,
    *,
    provider: EmailProvider | None = None,
    sleep: Callable[[float], None] | None = None,
    now: str | None = None,
) -> list[SendAttempt]:
    """Send all approved/queued drafts in a campaign under strict safety gates.

    Gates are applied in order: campaign approval, campaign state, time-zone
    aware quiet hours, per-draft preflight (recipient/suppression), daily and
    optional hourly caps, and compliance. Transient failures are retried a
    bounded number of times. ``sleep`` and ``now`` are injectable so the whole
    path is testable without waiting.
    """
    campaign = store.get_campaign(campaign_id)
    if campaign is None:
        raise LookupError(f"campaign {campaign_id} not found")
    if not campaign.approved:
        raise ValueError("campaign must be approved before sending")
    if campaign.status in (
        CampaignStatus.CANCELLED,
        CampaignStatus.PAUSED,
        CampaignStatus.COMPLETED,
    ):
        raise ValueError(f"campaign is {str(campaign.status)}; sending is blocked")

    now_iso = now or utc_now()
    if _is_quiet_hours(now_iso, settings):
        store.record_audit(
            "send_blocked_quiet_hours", entity_type="campaign", entity_id=campaign_id,
            detail={
                "timezone": settings.outreach_timezone,
                "start": settings.outreach_quiet_hours_start,
                "end": settings.outreach_quiet_hours_end,
            },
        )
        raise ValueError(
            "quiet hours active "
            f"({settings.outreach_timezone} {settings.outreach_quiet_hours_start:02d}-"
            f"{settings.outreach_quiet_hours_end:02d}); sending is blocked"
        )

    transport = provider or build_provider(settings)
    sending_enabled = settings.outreach_sending_enabled or (
        provider is not None and transport.name != "smtp"
    )
    limit = campaign.daily_limit or settings.outreach_daily_limit
    hourly_limit = settings.outreach_hourly_limit
    day_prefix = now_iso[:10]
    hour_prefix = now_iso[:13]
    sent_today = store.count_sent_on(campaign_id, day_prefix)
    sent_this_hour = (
        store.count_sent_hour(campaign_id, hour_prefix) if hourly_limit > 0 else 0
    )
    sleep_fn: Callable[[float], None] = sleep or time.sleep
    interval = max(0.0, settings.outreach_min_send_interval_seconds)

    attempts: list[SendAttempt] = []
    sends_this_run = 0
    for draft in store.list_drafts(campaign_id=campaign_id, statuses=_SENDABLE_STATUSES):
        assert draft.id is not None
        if store.has_sent_attempt(draft.id):
            store.record_audit(
                "send_skipped_duplicate", entity_type="draft", entity_id=draft.id,
                detail={"campaign_id": campaign_id},
            )
            continue
        if not _is_due(draft, now_iso):
            store.record_audit(
                "send_skipped_not_due", entity_type="draft", entity_id=draft.id,
                detail={"campaign_id": campaign_id, "due_at": draft.due_at},
            )
            continue
        blocked = _preflight_block(store, settings, draft, sending_enabled)
        if blocked is not None:
            attempts.append(_record(store, draft, transport.name, SendStatus.BLOCKED, "", blocked))
            continue
        if sent_today >= limit:
            attempts.append(
                _record(
                    store, draft, transport.name, SendStatus.BLOCKED, "",
                    f"daily limit reached ({limit})",
                )
            )
            continue
        if hourly_limit > 0 and sent_this_hour >= hourly_limit:
            attempts.append(
                _record(
                    store, draft, transport.name, SendStatus.BLOCKED, "",
                    f"hourly limit reached ({hourly_limit})",
                )
            )
            continue
        message, problems = compose_outgoing(settings, draft)
        if problems:
            attempts.append(
                _record(
                    store, draft, transport.name, SendStatus.BLOCKED, "",
                    "compliance: " + "; ".join(problems),
                )
            )
            continue
        if interval and sends_this_run > 0:
            sleep_fn(interval)
        result = _send_with_retry(transport, message, settings, sleep_fn)
        sends_this_run += 1
        attempt = _record(
            store, draft, transport.name, result.status, result.message_id, result.error
        )
        if result.status is SendStatus.SENT:
            store.set_draft_status(draft.id, DraftStatus.SENT, sent_at=utc_now())
            sent_today += 1
            sent_this_hour += 1
        else:
            store.set_draft_status(draft.id, DraftStatus.FAILED)
        attempts.append(attempt)
    return attempts


def _permission_block(
    store: OutreachStore, settings: Settings, draft: Draft
) -> str | None:
    """Block a marketing draft that lacks an ACTIVE permission record.

    Transactional messages (for example a reply the prospect asked for) are not
    gated by marketing permission. The switch defaults on and fails closed.
    """
    if not settings.outreach_require_permission:
        return None
    if draft.purpose is not MessagePurpose.MARKETING:
        return None
    if store.get_active_permission(draft.recipient_email, MessagePurpose.MARKETING) is None:
        return "recipient has no recorded marketing permission"
    return None


def _preflight_block(
    store: OutreachStore,
    settings: Settings,
    draft: Draft,
    sending_enabled: bool,
) -> str | None:
    if not sending_enabled:
        return "sending is disabled (set LEAD_AGENT_OUTREACH_SENDING_ENABLED=true)"
    if not draft.recipient_email.strip():
        return "draft has no recipient email"
    if store.is_suppressed(draft.recipient_email):
        if draft.id is not None:
            store.set_draft_status(draft.id, DraftStatus.SUPPRESSED)
        return "recipient is suppressed"
    permission_problem = _permission_block(store, settings, draft)
    if permission_problem is not None:
        return permission_problem
    # Approval is bound to the exact recipient/subject/body. A missing hash is a
    # pre-fingerprint approval and a mismatch means the content changed outside
    # the review flow; both fail closed and require re-approval.
    if not draft.approved_content_hash:
        return "draft has no approved-content fingerprint; re-approve before sending"
    expected = draft_content_fingerprint(
        recipient_email=draft.recipient_email,
        subject=draft.subject,
        body=draft.body,
        purpose=draft.purpose,
    )
    if draft.approved_content_hash != expected:
        return "draft content changed after approval; re-approve before sending"
    return None


def _record(
    store: OutreachStore,
    draft: Draft,
    provider: str,
    status: SendStatus,
    message_id: str,
    error: str,
) -> SendAttempt:
    attempt = store.add_send_attempt(
        SendAttempt(
            draft_id=draft.id,
            campaign_id=draft.campaign_id,
            provider=provider,
            status=status,
            message_id=message_id,
            error=error,
        )
    )
    store.record_audit(
        "send_attempt", entity_type="draft", entity_id=draft.id,
        detail={"status": str(status), "provider": provider, "error": error},
    )
    return attempt


__all__ = [
    "approve_campaign",
    "approve_draft",
    "assess",
    "bulk_review",
    "cancel_followups",
    "cancel_followups_for_email",
    "compose_outgoing",
    "create_campaign",
    "edit_draft",
    "generate_drafts",
    "has_marketing_permission",
    "import_recipient",
    "mark_bounced",
    "mark_replied",
    "permission_active",
    "process_unsubscribe",
    "queue_campaign",
    "record_attendance",
    "record_booking",
    "record_conversion",
    "record_permission",
    "regenerate_draft",
    "reject_draft",
    "schedule_followup",
    "schedule_followups_for_campaign",
    "send_campaign",
    "set_campaign_status",
    "suppress_recipient",
    "UnsubscribeResult",
    "withdraw_permission",
]
