"""Evidence-grounded sales strategy for one prospect.

This is the analysis half of the sales engine: it turns the already-recorded
evidence (:class:`~app.opportunities.rules.AnalysisContext` signals, score,
locations, weaknesses) plus the stored contact-discovery records into a single
:class:`SalesBrief` that a draft can be written from — and that a reviewer can
audit.

Design rules (project invariants):

* **Nothing is invented.** Every claim carries the recorded evidence and source
  URL it came from. A claim whose evidence cannot be traced is dropped.
* **Observed vs inferred is explicit.** ``OBSERVED`` statements restate a
  recorded signal verbatim; ``INFERRED`` statements are flagged as a hypothesis;
  ``UNKNOWN`` is reported as missing rather than assumed.
* **Contact confidence is separate** from business-analysis confidence and from
  the lead score. Nothing here reads or writes :class:`~app.models.LeadScore`.
* **Weak evidence withholds.** When there is no defensible observation the brief
  records a withholding reason instead of a fabricated problem.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from app.config.defaults import load_outreach
from app.contacts.roles import effective_tier, rank_contacts
from app.models import Business, Confidence, Contact, EmailStatus, Location, Signal
from app.outreach.eligibility import find_weaknesses
from app.outreach.models import Weakness
from app.sales.principles import (
    PrincipleInputs,
    Selection,
    select_principles,
)

# OppleAI's own capabilities, each backed by the project's real packages.
# A capability is only ever stated when the recorded evidence selects the
# matching package, so a claim never outruns what the product actually does.
_CAPABILITY_BY_WEAKNESS: dict[str, str] = {
    "call_to_book": "an online booking flow that captures demand outside opening hours",
    "manual_booking_language": (
        "a single scheduled intake instead of bookings lost in DMs and texts"
    ),
    "contact_form": "instant confirmation and automatic follow-up on enquiries",
    "lead_capture": "automated follow-up that turns captured leads into appointments",
    "faq_burden": "self-serve answers that reduce repetitive questions to staff",
    "manual_process": "automated confirmations and reminders that remove manual admin",
    "review_operational_pain": "faster response to enquiries so gaps do not become complaints",
    "multiple_locations": "one shared scheduling view across locations",
    "no_website": "a booking-ready web presence with an online scheduler",
}


class ClaimState(StrEnum):
    """How strongly a statement is supported by recorded evidence."""

    OBSERVED = "OBSERVED"  # directly supported by a recorded signal
    INFERRED = "INFERRED"  # a plausible interpretation, never a fact
    UNKNOWN = "UNKNOWN"    # not enough evidence — must not be claimed


@dataclass(frozen=True)
class EvidenceRef:
    """A pointer back to the exact recorded evidence behind a claim."""

    key: str
    confidence: Confidence
    evidence: str
    source_url: str = ""


@dataclass(frozen=True)
class Claim:
    """One statement with its state and the evidence it rests on."""

    text: str
    state: ClaimState
    evidence: tuple[EvidenceRef, ...] = ()

    @property
    def grounded(self) -> bool:
        return bool(self.evidence) and self.state in (
            ClaimState.OBSERVED,
            ClaimState.INFERRED,
        )


@dataclass(frozen=True)
class RecipientIdentity:
    """The decision-maker a draft is addressed to (or the fallback contact)."""

    contact_id: int | None = None
    full_name: str = ""
    title: str = ""
    company_affiliation: str = ""
    email: str = ""
    email_status: EmailStatus = EmailStatus.UNKNOWN
    role_tier: int = 6
    effective_tier: int = 6
    source_url: str = ""
    evidence: str = ""
    confidence: Confidence = Confidence.UNKNOWN

    @property
    def named(self) -> bool:
        return bool(self.full_name.strip())


@dataclass(frozen=True)
class SalesBrief:
    """The complete, auditable basis for one prospect's draft."""

    business: Business
    observation: Claim
    problem: Claim
    impact: Claim
    capability: Claim
    capability_evidence: tuple[EvidenceRef, ...]
    recipient: RecipientIdentity | None
    recipient_state: ClaimState
    principles: tuple[Selection, ...]
    unresolved: tuple[str, ...] = ()
    withhold_reasons: tuple[str, ...] = ()
    # Contact confidence is kept apart from business-analysis confidence.
    analysis_confidence: Confidence = Confidence.UNKNOWN
    contact_confidence: Confidence = Confidence.UNKNOWN
    lead_score: int = 0

    @property
    def addressable(self) -> bool:
        """A draft may only be produced for a named, non-invalid recipient."""
        return self.recipient is not None and self.recipient.named

    @property
    def send_ready_recipient(self) -> bool:
        """Whether the recorded recipient may be auto-filled as send-ready.

        Only a VERIFIED address (observed published on a source) with a named
        decision-maker qualifies. INFERRED stays inferred and requires explicit
        operator review; UNKNOWN and INVALID are never send-ready.
        """
        if self.recipient is None:
            return False
        return (
            self.recipient.email_status is EmailStatus.VERIFIED
            and bool(self.recipient.email.strip())
            and self.recipient.named
        )

    @property
    def recipient_requires_review(self) -> bool:
        """An INFERRED address must be explicitly reviewed before approval."""
        if self.recipient is None:
            return False
        return self.recipient.email_status is EmailStatus.INFERRED


def _ref(signal: Signal) -> EvidenceRef:
    return EvidenceRef(
        key=signal.key,
        confidence=signal.confidence,
        evidence=signal.evidence,
        source_url=signal.source_url,
    )


def _weakness_ref(weakness: Weakness) -> EvidenceRef:
    return EvidenceRef(
        key=weakness.key,
        confidence=weakness.confidence,
        evidence=weakness.evidence,
        source_url=weakness.source_url,
    )


def _observation_claim(
    signals: tuple[Signal, ...],
    weaknesses: list[Weakness],
    business: Business,
) -> Claim:
    """The one primary, evidenced observation about the prospect.

    Prefers a directly observed operational signal; falls back to a recorded
    absence (no website) marked INFERRED; reports UNKNOWN when nothing can be
    defended rather than inventing a problem.
    """
    for signal in signals:
        if signal.evidence.strip():
            return Claim(
                text=f"the site currently says: \"{signal.evidence.strip()}\"",
                state=ClaimState.OBSERVED,
                evidence=(_ref(signal),),
            )
    if weaknesses:
        top = weaknesses[0]
        if top.evidence.strip():
            return Claim(
                text=f"the recorded evidence is: \"{top.evidence.strip()}\"",
                state=ClaimState.INFERRED,
                evidence=(_weakness_ref(top),),
            )
    return Claim(
        text="No operational evidence was recorded for this business yet.",
        state=ClaimState.UNKNOWN,
    )


def _problem_claim(weaknesses: list[Weakness], observation: Claim) -> Claim:
    """The problem/opportunity, framed as a possibility from evidence."""
    if weaknesses:
        top = weaknesses[0]
        detail = top.detail.strip().rstrip(".")
        if detail:
            text = f"this can mean {detail[0].lower() + detail[1:]}"
        else:
            text = f"this may relate to the recorded gap: {top.label}"
        return Claim(
            text=text,
            state=(
                ClaimState.OBSERVED
                if top.confidence is Confidence.VERIFIED
                else ClaimState.INFERRED
            ),
            evidence=(_weakness_ref(top),),
        )
    if observation.grounded:
        return Claim(
            text="whether this affects bookings or enquiries is not yet established",
            state=ClaimState.UNKNOWN,
            evidence=observation.evidence,
        )
    return Claim(text="Insufficient evidence to name a problem.", state=ClaimState.UNKNOWN)


def _impact_claim(weaknesses: list[Weakness]) -> Claim:
    """Business impact, only where the recorded weakness supports it.

    The impact is a *potential*, phrased conservatively; it never asserts a
    realised loss or a number that is not in the evidence.
    """
    for weakness in weaknesses:
        if weakness.severity == "high" and weakness.evidence.strip():
            return Claim(
                text=(
                    "If this is happening, it can mean missed appointment "
                    "requests during busy or closed hours."
                ),
                state=ClaimState.INFERRED,
                evidence=(_weakness_ref(weakness),),
            )
    return Claim(
        text="No impact can be stated from the recorded evidence.",
        state=ClaimState.UNKNOWN,
    )


def _capability_claim(weaknesses: list[Weakness]) -> tuple[Claim, tuple[EvidenceRef, ...]]:
    """The relevant OppleAI capability, grounded in the matched weakness."""
    for weakness in weaknesses:
        capability = _CAPABILITY_BY_WEAKNESS.get(weakness.key)
        if capability and weakness.evidence.strip():
            ref = _weakness_ref(weakness)
            return (
                Claim(
                    text=capability,
                    state=ClaimState.OBSERVED,
                    evidence=(ref,),
                ),
                (ref,),
            )
    return (
        Claim(
            text="No specific OppleAI capability is supported by the evidence yet.",
            state=ClaimState.UNKNOWN,
        ),
        (),
    )


def _recipient(
    contacts: list[Contact], business_domain: str
) -> tuple[RecipientIdentity | None, ClaimState]:
    """Rank stored contacts and pick the best decision-maker.

    A corporate executive whose title was sourced from outside the business's
    own domain is demoted below local operators (``effective_tier``), so an
    independently operated franchise is not silently addressed through a
    corporate office. Recipients with a known-INVALID address are skipped.
    """
    ranked = [
        c
        for c in rank_contacts(contacts, business_domain=business_domain)
        if c.email_status is not EmailStatus.INVALID
    ]
    if not ranked:
        return None, ClaimState.UNKNOWN
    best = ranked[0]
    identity = RecipientIdentity(
        contact_id=best.id,
        full_name=best.full_name,
        title=best.title,
        company_affiliation=best.company_affiliation,
        email=best.email,
        email_status=best.email_status,
        role_tier=best.role_tier,
        effective_tier=effective_tier(best, business_domain),
        source_url=best.source_url,
        evidence=best.evidence,
        confidence=best.confidence,
    )
    state = ClaimState.OBSERVED if identity.named else ClaimState.INFERRED
    return identity, state


def build_sales_brief(
    business: Business,
    signals: tuple[Signal, ...],
    locations: tuple[Location, ...],
    contacts: list[Contact],
    *,
    lead_score: int = 0,
    documented_scarcity: str = "",
    authorized_social_proof: str = "",
    outreach_config: dict | None = None,
) -> SalesBrief:
    """Assemble the auditable, evidence-grounded brief for one prospect."""
    del locations  # locations are reflected in signals; kept for API symmetry
    config = outreach_config if outreach_config is not None else load_outreach()
    weaknesses = find_weaknesses(business, signals, config=config)

    observation = _observation_claim(signals, weaknesses, business)
    problem = _problem_claim(weaknesses, observation)
    impact = _impact_claim(weaknesses)
    capability, capability_evidence = _capability_claim(weaknesses)

    business_domain = business.domain or business.website
    recipient, recipient_state = _recipient(contacts, business_domain)

    inputs = PrincipleInputs(
        has_observation=observation.grounded,
        has_impact=impact.state is ClaimState.INFERRED,
        documented_scarcity=documented_scarcity,
        authorized_social_proof=authorized_social_proof,
        has_capability_evidence=bool(capability_evidence),
        decision_maker_named=bool(recipient is not None and recipient.named),
    )
    principles = select_principles(inputs)

    assessment = _assess(weaknesses, recipient)

    return SalesBrief(
        business=business,
        observation=observation,
        problem=problem,
        impact=impact,
        capability=capability,
        capability_evidence=capability_evidence,
        recipient=recipient,
        recipient_state=recipient_state,
        principles=principles,
        unresolved=assessment.unresolved,
        withhold_reasons=assessment.withhold,
        analysis_confidence=assessment.analysis_confidence,
        contact_confidence=(
            recipient.confidence if recipient is not None else Confidence.UNKNOWN
        ),
        lead_score=lead_score,
    )


@dataclass
class _Assessment:
    analysis_confidence: Confidence = Confidence.UNKNOWN
    unresolved: tuple[str, ...] = ()
    withhold: tuple[str, ...] = field(default_factory=tuple)


def _assess(weaknesses: list[Weakness], recipient: RecipientIdentity | None) -> _Assessment:
    """Derive confidence, unresolved questions and withholding reasons."""
    _rank = {Confidence.UNKNOWN: 0, Confidence.INFERRED: 1, Confidence.VERIFIED: 2}
    analysis_confidence = (
        min((w.confidence for w in weaknesses), key=lambda c: _rank[c])
        if weaknesses
        else Confidence.UNKNOWN
    )
    unresolved: list[str] = []
    withhold: list[str] = []

    if not weaknesses:
        unresolved.append("No evidence-backed weakness was recorded.")
        withhold.append("No recorded evidence supports a specific problem.")

    if recipient is None:
        unresolved.append("No decision-maker contact has been discovered.")
        withhold.append("No decision-maker recipient is on file.")
    elif not recipient.named:
        unresolved.append(
            "The stored contact is a general mailbox, not a named decision-maker."
        )
    if recipient is not None and recipient.email_status is EmailStatus.UNKNOWN:
        unresolved.append("No email address is recorded for the contact.")

    return _Assessment(
        analysis_confidence=analysis_confidence,
        unresolved=tuple(unresolved),
        withhold=tuple(withhold),
    )


def summarize_brief(brief: SalesBrief) -> str:
    """One-line, auditable summary of a brief for storage/display."""
    return (
        f"state={brief.observation.state} "
        f"analysis={brief.analysis_confidence} "
        f"contact={brief.contact_confidence} "
        f"principles={','.join(p.key for p in brief.principles) or 'none'}"
    )


__all__ = [
    "Claim",
    "ClaimState",
    "EvidenceRef",
    "RecipientIdentity",
    "SalesBrief",
    "build_sales_brief",
    "summarize_brief",
]
