"""Domain models for the email outreach subsystem.

Draft-first and evidence-grounded: every draft records the weaknesses it was
written from, the model (or template) that produced it, and any claims the
validator flagged. Nothing here is a fact unless it carries evidence.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from app.models import Confidence


class EligibilityStatus(StrEnum):
    ELIGIBLE = "ELIGIBLE"
    INELIGIBLE = "INELIGIBLE"
    UNKNOWN = "UNKNOWN"


class CampaignStatus(StrEnum):
    DRAFT = "DRAFT"
    ACTIVE = "ACTIVE"
    PAUSED = "PAUSED"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"


class DraftStatus(StrEnum):
    DRAFT = "DRAFT"
    # Queued: approved and selected for the next send batch, but not yet sent.
    QUEUED = "QUEUED"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    SENT = "SENT"
    FAILED = "FAILED"
    SUPPRESSED = "SUPPRESSED"
    # Terminal outcomes recorded by the operator (no inbound-mail integration).
    REPLIED = "REPLIED"
    BOUNCED = "BOUNCED"


class SendStatus(StrEnum):
    SENT = "SENT"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"


class MessagePurpose(StrEnum):
    """Why a message is being sent. Drives the permission requirement.

    ``MARKETING`` (prospecting/cold outreach) requires a recorded permission;
    ``TRANSACTIONAL`` (a reply in an existing relationship) does not. The
    conservative default everywhere is ``MARKETING``.
    """

    MARKETING = "MARKETING"
    TRANSACTIONAL = "TRANSACTIONAL"


class PermissionBasis(StrEnum):
    """The recognized legal/permission basis behind an outreach record.

    A public email address alone is never a basis; each of these requires a
    recorded, reviewable evidence reference.
    """

    CONSENT = "CONSENT"
    INBOUND_REQUEST = "INBOUND_REQUEST"
    EXISTING_CUSTOMER = "EXISTING_CUSTOMER"
    CONTRACT = "CONTRACT"


class PermissionStatus(StrEnum):
    ACTIVE = "ACTIVE"
    WITHDRAWN = "WITHDRAWN"


class AttendanceStatus(StrEnum):
    """Whether the prospect attended a booked meeting.

    ``UNKNOWN`` is the default and is never treated as a negative: a meeting
    with no recorded attendance simply has no attendance data yet.
    """

    UNKNOWN = "UNKNOWN"
    ATTENDED = "ATTENDED"
    NO_SHOW = "NO_SHOW"


class ConversionStatus(StrEnum):
    """Whether an attended meeting converted.

    ``UNKNOWN`` is the default and is never treated as "did not convert".
    """

    UNKNOWN = "UNKNOWN"
    CONVERTED = "CONVERTED"
    NOT_CONVERTED = "NOT_CONVERTED"


@dataclass(frozen=True)
class Weakness:
    """An evidence-backed reason a business would benefit from automation."""

    key: str
    label: str
    detail: str
    severity: str
    confidence: Confidence
    evidence: str = ""
    source_url: str = ""


@dataclass(frozen=True)
class ProspectAssessment:
    """Eligibility of one business for outreach, with its reasons."""

    business_id: int
    status: EligibilityStatus
    eligible: bool
    reasons: tuple[str, ...] = ()
    weaknesses: tuple[Weakness, ...] = ()
    confidence: Confidence = Confidence.UNKNOWN


@dataclass(frozen=True)
class Campaign:
    id: int | None = None
    name: str = ""
    goal: str = ""
    offer: str = ""
    status: CampaignStatus = CampaignStatus.DRAFT
    sender_name: str = ""
    sender_email: str = ""
    reply_to: str = ""
    daily_limit: int = 0
    approved: bool = False
    approved_at: str = ""
    created_at: str = ""
    updated_at: str = ""


@dataclass(frozen=True)
class Draft:
    """One personalized email draft for one business within a campaign."""

    id: int | None = None
    campaign_id: int | None = None
    business_id: int | None = None
    recipient_email: str = ""
    recipient_source: str = ""
    subject: str = ""
    body: str = ""
    status: DraftStatus = DraftStatus.DRAFT
    model: str = ""
    confidence: Confidence = Confidence.UNKNOWN
    weakness_summary: str = ""
    evidence: tuple[Weakness, ...] = ()
    validation: tuple[str, ...] = ()
    ungrounded_claims: tuple[str, ...] = ()
    # Grounded sales strategy/analysis metadata (evidence refs, observed vs
    # inferred states, selected psychology principles and their rationale). An
    # opaque, additive JSON blob; empty for drafts produced by the plain
    # outreach pipeline, so nothing about existing behavior changes.
    analysis: dict[str, object] = field(default_factory=dict)
    created_at: str = ""
    updated_at: str = ""
    approved_at: str = ""
    sent_at: str = ""
    # Fingerprint of the exact recipient/subject/body/purpose approved for
    # sending. Empty means no approval is bound; any content or recipient edit
    # clears it, and sending refuses a missing or stale fingerprint.
    approved_content_hash: str = ""
    # Operator-managed timestamps. ``edited_at`` marks a manual subject/body
    # change; the other three record lifecycle transitions. All are additive
    # and never overwrite the original evidence trail.
    edited_at: str = ""
    queued_at: str = ""
    replied_at: str = ""
    bounced_at: str = ""
    # Follow-up scheduling. The initial outreach draft is step ``0`` and each
    # follow-up increments the step. ``due_at`` is the earliest ISO-8601 time the
    # draft may be sent (empty means immediately eligible); ``follow_up_of`` soft
    # links a follow-up back to the draft it follows up on.
    step: int = 0
    due_at: str = ""
    follow_up_of: int | None = None
    # Why this message is being sent. Defaults to MARKETING (prospecting), which
    # requires a recorded permission at send time. Only an explicit
    # TRANSACTIONAL draft bypasses the marketing-permission requirement.
    purpose: MessagePurpose = MessagePurpose.MARKETING


@dataclass(frozen=True)
class DraftOutcome:
    """Manually recorded business outcome for one sent draft.

    There is no calendar/CRM/inbound-mail integration, so every value here is
    recorded by an operator with a reference. A missing row, or an ``UNKNOWN``
    attendance/conversion, means "not recorded" — never a negative result.
    Bookings are recorded only for a draft that was actually sent (or replied
    to); sending an email never creates an outcome on its own.
    """

    id: int | None = None
    draft_id: int | None = None
    campaign_id: int | None = None
    business_id: int | None = None
    booked_at: str = ""
    booking_evidence: str = ""
    booking_source: str = ""
    attendance: AttendanceStatus = AttendanceStatus.UNKNOWN
    attended_at: str = ""
    conversion: ConversionStatus = ConversionStatus.UNKNOWN
    converted_at: str = ""
    notes: str = ""
    recorded_by: str = ""
    created_at: str = ""
    updated_at: str = ""

    @property
    def booked(self) -> bool:
        return bool(self.booked_at)

    @property
    def stage(self) -> str:
        """A single display label derived from what is actually recorded."""
        if not self.booked:
            return "NOT_BOOKED"
        if self.conversion is ConversionStatus.CONVERTED:
            return "CONVERTED"
        if self.conversion is ConversionStatus.NOT_CONVERTED:
            return "NOT_CONVERTED"
        if self.attendance is AttendanceStatus.ATTENDED:
            return "ATTENDED"
        if self.attendance is AttendanceStatus.NO_SHOW:
            return "NO_SHOW"
        return "BOOKED"


@dataclass(frozen=True)
class PermissionRecord:
    """A documented permission (consent) for contacting one address.

    Grounded and auditable: every record names the ``basis``, the ``evidence``
    reference it rests on, where that evidence came from (``evidence_source``),
    and who recorded it (``recorded_by``). ``email`` is normalized. A withdrawn
    record is retained (status ``WITHDRAWN``) so the history is never lost.
    """

    id: int | None = None
    email: str = ""
    purpose: MessagePurpose = MessagePurpose.MARKETING
    basis: PermissionBasis = PermissionBasis.CONSENT
    evidence: str = ""
    evidence_source: str = ""
    recorded_by: str = ""
    status: PermissionStatus = PermissionStatus.ACTIVE
    created_at: str = ""
    updated_at: str = ""
    withdrawn_at: str = ""


@dataclass(frozen=True)
class SuppressionEntry:
    id: int | None = None
    email: str = ""
    reason: str = ""
    note: str = ""
    created_at: str = ""


@dataclass(frozen=True)
class SendAttempt:
    id: int | None = None
    draft_id: int | None = None
    campaign_id: int | None = None
    provider: str = ""
    status: SendStatus = SendStatus.FAILED
    message_id: str = ""
    error: str = ""
    created_at: str = ""


@dataclass(frozen=True)
class AuditEvent:
    id: int | None = None
    event_type: str = ""
    entity_type: str = ""
    entity_id: int | None = None
    detail: dict[str, object] | None = None
    created_at: str = ""


__all__ = [
    "AttendanceStatus",
    "AuditEvent",
    "Campaign",
    "CampaignStatus",
    "ConversionStatus",
    "Draft",
    "DraftOutcome",
    "DraftStatus",
    "EligibilityStatus",
    "MessagePurpose",
    "PermissionBasis",
    "PermissionRecord",
    "PermissionStatus",
    "ProspectAssessment",
    "SendAttempt",
    "SendStatus",
    "SuppressionEntry",
    "Weakness",
]
