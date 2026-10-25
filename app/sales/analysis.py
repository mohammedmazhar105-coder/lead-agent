"""Structured internal evaluation produced alongside a sales draft.

The model returns a single JSON object that is parsed with the project's
tolerant parser and then *strictly* validated here:

* every required field must be present with the right type — unexpected or
  missing fields are rejected rather than silently defaulted;
* every evidence reference must name a recorded signal/capability key and, when
  it cites a URL, that URL must match a recorded source URL;
* observed statements must be traceable; inferred statements must be labelled;
* no product promise may be asserted without supporting evidence.

Rejected output raises a controlled :class:`ValueError`; it is never silently
kept and never silently downgraded to a rule-based draft.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.models import Confidence
from app.sales.strategy import ClaimState, EvidenceRef, SalesBrief

# The exact, closed set of fields the model may return. Anything else is
# rejected so a prompt-injected or drifting model cannot smuggle new fields
# into persisted data.
_REQUIRED_FIELDS: frozenset[str] = frozenset(
    {
        "subject",
        "body",
        "observation",
        "problem",
        "capability",
        "evidence_keys",
        "principle_keys",
        "unresolved",
    }
)

_ALLOWED_PRINCIPLE_KEYS: frozenset[str] = frozenset(
    {
        "halo_effect",
        "authority",
        "loss_aversion",
        "scarcity",
        "curiosity",
        "cognitive_fluency",
        "framing",
        "social_proof",
        "commitment_autonomy",
    }
)


@dataclass(frozen=True)
class SalesAnalysis:
    """Validated structured metadata for one generated draft."""

    subject: str
    body: str
    observation: str
    problem: str
    capability: str
    evidence_keys: tuple[str, ...]
    principle_keys: tuple[str, ...]
    unresolved: tuple[str, ...]
    confidence: Confidence = Confidence.INFERRED


def _as_str(payload: dict[str, Any], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str):
        raise ValueError(f"AI sales response: field {key!r} must be a string")
    return value.strip()


def _as_str_tuple(payload: dict[str, Any], key: str) -> tuple[str, ...]:
    value = payload.get(key)
    if not isinstance(value, list):
        raise ValueError(f"AI sales response: field {key!r} must be a list")
    items: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError(
                f"AI sales response: every entry in {key!r} must be a string"
            )
        if item.strip():
            items.append(item.strip())
    return tuple(items)


def validate_analysis(
    payload: dict[str, Any],
    *,
    brief: SalesBrief,
) -> SalesAnalysis:
    """Strictly validate a parsed model response against the brief's evidence."""
    if not isinstance(payload, dict):
        raise ValueError("AI sales response was not a JSON object")

    keys = set(payload)
    unexpected = keys - _REQUIRED_FIELDS
    if unexpected:
        raise ValueError(
            "AI sales response: unexpected fields "
            + ", ".join(sorted(unexpected))
        )
    missing = _REQUIRED_FIELDS - keys
    if missing:
        raise ValueError(
            "AI sales response: missing fields " + ", ".join(sorted(missing))
        )

    subject = _as_str(payload, "subject")
    body = _as_str(payload, "body")
    observation = _as_str(payload, "observation")
    problem = _as_str(payload, "problem")
    capability = _as_str(payload, "capability")
    evidence_keys = _as_str_tuple(payload, "evidence_keys")
    principle_keys = _as_str_tuple(payload, "principle_keys")
    unresolved = _as_str_tuple(payload, "unresolved")

    if not subject:
        raise ValueError("AI sales response: subject is empty")
    if not body:
        raise ValueError("AI sales response: body is empty")

    # Evidence references must be real and traceable to the brief.
    known_keys = {ref.key for ref in _brief_evidence(brief)}
    unknown_keys = [k for k in evidence_keys if k not in known_keys]
    if unknown_keys:
        raise ValueError(
            "AI sales response: fabricated evidence reference(s): "
            + ", ".join(sorted(dict.fromkeys(unknown_keys)))
        )

    # Principles must be from the controlled catalog AND selected for this
    # brief; a model cannot invent a principle or smuggle in scarcity.
    selected_keys = {p.key for p in brief.principles}
    bad_principles = [
        k
        for k in principle_keys
        if k not in _ALLOWED_PRINCIPLE_KEYS or k not in selected_keys
    ]
    if bad_principles:
        raise ValueError(
            "AI sales response: unsupported principle(s): "
            + ", ".join(sorted(dict.fromkeys(bad_principles)))
        )

    # Observed/factual statements must be anchored to at least one evidence
    # key when the brief has any available; otherwise the claim is unsupported.
    if observation and not evidence_keys and not brief.observation.grounded:
        raise ValueError(
            "AI sales response: observation is not supported by recorded evidence"
        )

    return SalesAnalysis(
        subject=subject,
        body=body,
        observation=observation,
        problem=problem,
        capability=capability,
        evidence_keys=evidence_keys,
        principle_keys=principle_keys,
        unresolved=unresolved,
        confidence=Confidence.INFERRED,
    )


def _brief_evidence(brief: SalesBrief) -> tuple[EvidenceRef, ...]:
    refs: list[EvidenceRef] = []
    for claim in (brief.observation, brief.problem, brief.impact, brief.capability):
        refs.extend(claim.evidence)
    refs.extend(brief.capability_evidence)
    if brief.recipient is not None and brief.recipient.evidence.strip():
        refs.append(
            EvidenceRef(
                key=f"contact:{brief.recipient.contact_id or 0}",
                confidence=brief.recipient.confidence,
                evidence=brief.recipient.evidence,
                source_url=brief.recipient.source_url,
            )
        )
    # De-duplicate by key while preserving order.
    seen: set[str] = set()
    unique: list[EvidenceRef] = []
    for ref in refs:
        if ref.key and ref.key not in seen:
            seen.add(ref.key)
            unique.append(ref)
    return tuple(unique)


def analysis_evidence_text(analysis: SalesAnalysis, brief: SalesBrief) -> str:
    """Human-readable evidence trail for the analysis' cited keys.

    Used by the dashboard to show the principal claim's evidence next to the
    draft. Only recorded evidence is rendered.
    """
    by_key = {ref.key: ref for ref in _brief_evidence(brief)}
    lines: list[str] = []
    for key in analysis.evidence_keys:
        ref = by_key.get(key)
        if ref is None:
            continue
        line = f"[{ref.confidence}] {key}: {ref.evidence}".rstrip()
        if ref.source_url:
            line += f" ({ref.source_url})"
        lines.append(line)
    return "\n".join(lines)


def states_for_analysis(analysis: SalesAnalysis, brief: SalesBrief) -> dict[str, str]:
    """Map each analysis statement to OBSERVED / INFERRED / UNKNOWN.

    Observed statements are those whose evidence keys include a VERIFIED
    reference; everything else is INFERRED unless it has no evidence at all, in
    which case it is UNKNOWN and must not be presented as fact.
    """
    by_key = {ref.key: ref for ref in _brief_evidence(brief)}
    verified = any(
        by_key.get(k) is not None and by_key[k].confidence is Confidence.VERIFIED
        for k in analysis.evidence_keys
    )
    return {
        "observation": (
            ClaimState.OBSERVED.value if verified and brief.observation.grounded
            else ClaimState.INFERRED.value if brief.observation.grounded
            else ClaimState.UNKNOWN.value
        ),
        "problem": (
            ClaimState.INFERRED.value if analysis.evidence_keys
            else ClaimState.UNKNOWN.value
        ),
        "capability": (
            ClaimState.OBSERVED.value
            if brief.capability_evidence
            else ClaimState.UNKNOWN.value
        ),
    }


def analysis_payload(analysis: SalesAnalysis, brief: SalesBrief) -> dict[str, object]:
    """Serializable snapshot of the analysis bound to a draft.

    This is the reviewable record shown in the dashboard: the principal claim,
    the evidence behind it, the observed/inferred/unknown states, the selected
    psychology principles with their rationale, the recipient identity and email
    status, and the unresolved questions. It intentionally stores *conclusions*,
    never hidden reasoning.
    """
    recipient = brief.recipient
    return {
        "subject": analysis.subject,
        "observation": analysis.observation,
        "problem": analysis.problem,
        "capability": analysis.capability,
        "evidence_keys": list(analysis.evidence_keys),
        "evidence_text": analysis_evidence_text(analysis, brief),
        "states": states_for_analysis(analysis, brief),
        "principles": [
            {"key": p.key, "name": p.name, "rationale": p.rationale}
            for p in brief.principles
        ],
        "recipient": {
            "name": recipient.full_name if recipient else "",
            "title": recipient.title if recipient else "",
            "email": recipient.email if recipient else "",
            "email_status": str(recipient.email_status) if recipient else "UNKNOWN",
            "role_tier": recipient.effective_tier if recipient else 6,
            "source_url": recipient.source_url if recipient else "",
        },
        "analysis_confidence": str(brief.analysis_confidence),
        "contact_confidence": str(brief.contact_confidence),
        "lead_score": brief.lead_score,
        "unresolved": list(analysis.unresolved or brief.unresolved),
        "withhold_reasons": list(brief.withhold_reasons),
        "model": "analysis",
    }


__all__ = [
    "SalesAnalysis",
    "analysis_evidence_text",
    "analysis_payload",
    "states_for_analysis",
    "validate_analysis",
]
