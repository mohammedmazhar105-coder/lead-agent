"""Personalized email drafting, grounded in recorded evidence.

Two paths exist and neither invents facts:

* :class:`EmailDrafter` calls an OpenAI-compatible endpoint (local Ollama by
  default) and is only used when AI is enabled. A failed or unusable response
  raises; it is never silently replaced.
* :func:`render_template_draft` is a deterministic, offline drafting path used
  when AI is disabled. It only restates weaknesses that carry evidence.

Every draft is passed through :func:`validate_draft`, which flags banned
language, placeholder text, length problems and any claim containing a number
that does not appear in the supplied evidence.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.config.defaults import load_outreach
from app.config.settings import Settings
from app.models import Business, Confidence, Signal
from app.opportunities.ai import is_local_endpoint, parse_ai_json
from app.outreach.models import Campaign, ProspectAssessment

_NUMBER_RE = re.compile(r"(?:\$\s?\d[\d,.]*|\b\d+(?:\.\d+)?\s?%)")
_SENTENCE_RE = re.compile(r"[^.!?\n]+[.!?]?")


@dataclass(frozen=True)
class DraftContent:
    subject: str
    body: str
    model: str
    confidence: Confidence


@dataclass(frozen=True)
class ValidationResult:
    problems: tuple[str, ...] = ()
    ungrounded: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.problems


_SYSTEM_PROMPT = (
    "You write short, honest B2B cold emails for an automation consultancy. "
    "Use ONLY the supplied weaknesses and evidence. Never invent facts, "
    "numbers, statistics, client names or guarantees. Do not promise results. "
    "Reference at most two weaknesses. Keep the body under 150 words, use a "
    "plain professional tone, and end with a simple question inviting a reply. "
    "Do not include an unsubscribe line or a postal address; the system adds "
    "those. Respond with JSON only: "
    '{"subject": "...", "body": "..."}'
)


class EmailDrafter:
    """Generate one draft through an OpenAI-compatible chat endpoint."""

    def __init__(self, settings: Settings, *, session: Any = None) -> None:
        self.settings = settings
        self._session = session

    @property
    def session(self) -> Any:
        if self._session is None:
            import requests

            self._session = requests.Session()
        return self._session

    def draft(
        self,
        business: Business,
        assessment: ProspectAssessment,
        campaign: Campaign,
        signals: Sequence[Signal],
    ) -> DraftContent:
        settings = self.settings
        if not settings.ai_enabled:
            raise ValueError("AI drafting is not enabled (set LEAD_AGENT_AI_ENABLED=true)")
        if not settings.ai_api_key and not is_local_endpoint(settings.ai_base_url):
            raise ValueError("AI drafting requires an API key (LEAD_AGENT_AI_API_KEY)")

        prompt = _user_prompt(business, assessment, campaign, signals)
        payload: dict[str, Any] = {
            "model": settings.ai_model,
            "temperature": 0.3,
            "max_tokens": settings.ai_max_tokens,
            "messages": [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
        }
        if is_local_endpoint(settings.ai_base_url):
            payload["reasoning_effort"] = "none"
        headers = {"Content-Type": "application/json"}
        if settings.ai_api_key:
            headers["Authorization"] = f"Bearer {settings.ai_api_key}"

        try:
            response = self.session.post(
                f"{settings.ai_base_url.rstrip('/')}/chat/completions",
                json=payload,
                headers=headers,
                timeout=settings.ai_timeout,
            )
        except Exception as exc:  # noqa: BLE001 - surface as a clean domain error
            raise ValueError(f"AI drafting request failed: {exc}") from exc
        if response.status_code != 200:
            raise ValueError(f"AI drafting failed with status {response.status_code}")
        try:
            content = response.json()["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ValueError(f"AI drafting failed: malformed response ({exc})") from exc
        parsed = parse_ai_json(content)
        subject = parsed.get("subject")
        body = parsed.get("body")
        if not isinstance(subject, str) or not isinstance(body, str):
            raise ValueError("AI drafting failed: response missing subject or body")
        return DraftContent(
            subject=subject.strip(),
            body=body.strip(),
            model=settings.ai_model,
            confidence=Confidence.INFERRED,
        )


def render_template_draft(
    business: Business,
    assessment: ProspectAssessment,
    campaign: Campaign,
) -> DraftContent:
    """Deterministic, offline draft built only from recorded weaknesses."""
    name = business.name.strip() or "there"
    top = list(assessment.weaknesses[:2])
    if top:
        lines = [f"I had a quick look at {name} and noticed a couple of things:"]
        for weakness in top:
            lines.append(f"- {weakness.label}: {weakness.detail}")
        problem = "these gaps"
    else:
        lines = [
            f"I had a quick look at {name} and wanted to reach out about "
            "improving how enquiries and bookings are handled."
        ]
        problem = "this"
    offer = campaign.offer.strip() or "automation that saves time and captures more bookings"
    goal = campaign.goal.strip() or "help you turn more enquiries into bookings"
    lines.append("")
    lines.append(
        f"We help appointment-based businesses with {offer}. Our goal is to {goal} "
        "without adding admin work for your team."
    )
    lines.append("")
    lines.append(
        f"Would you be open to a short call this week to see whether {problem} "
        "is worth fixing?"
    )
    signer = campaign.sender_name.strip() or "The team"
    lines.append("")
    lines.append(f"Best regards,\n{signer}")
    return DraftContent(
        subject=f"A quick idea for {name}",
        body="\n".join(lines).strip(),
        model="template",
        confidence=assessment.confidence,
    )


def _user_prompt(
    business: Business,
    assessment: ProspectAssessment,
    campaign: Campaign,
    signals: Sequence[Signal],
) -> str:
    lines = [
        f"Business: {business.name}",
        f"Category: {business.category or 'unknown'}",
        f"Location: {business.city or 'unknown'}, {business.country or 'unknown'}",
        f"Campaign goal: {campaign.goal or 'start a conversation'}",
        f"Offer: {campaign.offer or 'appointment automation'}",
        f"Sender name: {campaign.sender_name or 'the sender'}",
        "Weaknesses (use only these; each is evidence-backed):",
    ]
    for weakness in assessment.weaknesses:
        evidence = f' Evidence: "{weakness.evidence}"' if weakness.evidence else ""
        lines.append(
            f"- {weakness.label}: {weakness.detail} [{str(weakness.confidence)}]{evidence}"
        )
    if not assessment.weaknesses:
        lines.append("- (none recorded; keep the email general and ask a question)")
    keys = ", ".join(signal.key for signal in signals)
    lines.append(f"Recorded signal keys: {keys or '(none)'}")
    return "\n".join(lines)


def _contains_banned(text: str, banned: Sequence[str]) -> str | None:
    lowered = text.lower()
    for phrase in banned:
        if phrase and phrase.lower() in lowered:
            return phrase
    return None


def _numeric_claims(text: str, allowed: str) -> list[str]:
    """Sentences containing a number that is not present in the evidence."""
    allowed_lower = allowed.lower()
    flagged: list[str] = []
    for sentence in _SENTENCE_RE.findall(text):
        match = _NUMBER_RE.search(sentence)
        if not match:
            continue
        token = match.group(0).strip()
        if token and token.lower() not in allowed_lower:
            flagged.append(sentence.strip())
    return flagged


def validate_draft(
    content: DraftContent,
    *,
    business: Business,
    assessment: ProspectAssessment,
    campaign: Campaign,
    config: Mapping[str, Any] | None = None,
) -> ValidationResult:
    """Structural + honesty checks. Problems are blocking; claims are advisory."""
    cfg = config if config is not None else load_outreach()
    drafting = cfg.get("drafting", {})
    banned = [str(p) for p in drafting.get("banned_phrases", [])]
    placeholders = [str(p) for p in drafting.get("placeholders", [])]
    max_subject = int(drafting.get("max_subject_chars", 120))
    max_body = int(drafting.get("max_body_chars", 1800))
    min_body = int(drafting.get("min_body_chars", 120))

    problems: list[str] = []
    if not content.subject.strip():
        problems.append("Subject is empty")
    elif len(content.subject) > max_subject:
        problems.append(f"Subject exceeds {max_subject} characters")
    if not content.body.strip():
        problems.append("Body is empty")
    else:
        if len(content.body) > max_body:
            problems.append(f"Body exceeds {max_body} characters")
        if len(content.body) < min_body:
            problems.append(f"Body is shorter than {min_body} characters")

    for field_name, text in (("subject", content.subject), ("body", content.body)):
        banned_hit = _contains_banned(text, banned)
        if banned_hit:
            problems.append(f"{field_name} contains banned phrase: {banned_hit}")
        lowered = text.lower()
        for placeholder in placeholders:
            if placeholder and placeholder.lower() in lowered:
                problems.append(f"{field_name} contains placeholder text: {placeholder}")

    allowed = "\n".join(
        [business.name, campaign.offer, campaign.goal]
        + [f"{w.label} {w.detail} {w.evidence}" for w in assessment.weaknesses]
    )
    ungrounded = _numeric_claims(content.body, allowed)
    return ValidationResult(problems=tuple(problems), ungrounded=tuple(ungrounded))


__all__ = [
    "DraftContent",
    "EmailDrafter",
    "ValidationResult",
    "render_template_draft",
    "validate_draft",
]
