"""Sales draft generation: grounded AI path + deterministic offline path.

Two paths, clearly distinguished and never confused:

* :class:`SalesDrafter` calls the existing OpenAI-compatible endpoint (local
  Ollama by default) and returns a :class:`SalesDraft` whose analysis passed
  strict validation. A failed, malformed, or ungrounded response **raises**; it
  is never silently replaced by — or mislabelled as — an AI draft.
* :func:`render_sales_template` is the deterministic, offline path. It restates
  recorded evidence only and is explicitly labelled ``template``.

Both paths reuse ``parse_ai_json`` / ``is_local_endpoint`` from
:mod:`app.opportunities.ai` and the recorded :class:`~app.sales.strategy.SalesBrief`
so no facts, numbers, or capabilities are invented.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.config.settings import Settings
from app.models import Confidence
from app.opportunities.ai import AiCallBudget, fetch_ai_json, is_local_endpoint
from app.sales.analysis import SalesAnalysis, validate_analysis
from app.sales.strategy import ClaimState, SalesBrief

# Short, premium profile: aim for 50–90 words, hard-fail outside 35–130 so a
# drifting model is caught rather than approved.
_MIN_WORDS = 35
_MAX_WORDS = 130
_TARGET_MIN_WORDS = 50
_TARGET_MAX_WORDS = 90

# Phrase families that are never allowed, regardless of evidence. These mirror
# the outreach drafting config and add the "empty superlative"/"fake urgency"
# patterns called out in the sales-engine brief.
_BANNED_PHRASES: tuple[str, ...] = (
    "guaranteed",
    "risk-free",
    "act now",
    "limited time offer",
    "make money",
    "100% free",
    "no obligation",
    "click here",
    "dear sir or madam",
    "to whom it may concern",
    "revolutionize",
    "game-changer",
    "game changer",
    "industry-leading",
    "world-class",
    "best-in-class",
    "cutting-edge",
    "skyrocket",
    "double your",
    "triple your",
    "instantly grow",
    "lose money",
    "losing money",
    "you are losing",
    "missed bookings",
    "competitors are",
    "before it's too late",
    "today only",
    "expires today",
)

_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_WORD_RE = re.compile(r"[A-Za-z0-9']+")

# A placeholder means the draft was never finished. Only bracketed/generic
# tokens are matched, so a business whose real name contains "Company" is not
# falsely flagged.
_PLACEHOLDER_RE = re.compile(
    r"(\[[^\]\n]{1,40}\]"
    r"|\{\{?[^{}\n]{1,40}\}?\}"
    r"|<[^>\n]{1,40}>"
    r"|\blorem ipsum\b"
    r"|\bTBD\b"
    r"|\bTODO\b"
    r"|\bXXX\b"
    r"|\byour company name\b"
    r"|\bfirst name\b"
    r"|\binsert (?:name|company|value|detail)\b)",
    re.IGNORECASE,
)
_GREETING_RE = re.compile(
    r"^\s*(?:hi|hello|hey|dear|good (?:morning|afternoon|evening))\b",
    re.IGNORECASE,
)
_GREETING_NAME_RE = re.compile(
    r"^\s*(?:hi|hello|hey|dear)\s+([A-Za-z][A-Za-z'’\-]*)", re.IGNORECASE
)
# One low-friction ask. Deliberately conservative: a body with none of these
# has no clear next step for the reader.
_CTA_RE = re.compile(
    r"(?:"
    r"would you (?:be open|like|mind|consider)"
    r"|are you (?:open|interested)"
    r"|could we|can we|shall we"
    r"|do you have (?:\d+|a few|ten|fifteen|twenty|thirty) minutes"
    r"|(?:short|quick|brief) (?:call|chat|conversation)"
    r"|\b(?:15|20|30)[ -]minute (?:call|chat|conversation)"
    r"|book a (?:call|time|slot)"
    r"|schedule a (?:call|time)"
    r"|let me know"
    r"|\breply\b"
    r"|worth (?:a|your time)"
    r")",
    re.IGNORECASE,
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
# Numbers that assert a business outcome. These must be traceable to recorded
# evidence; durations such as "15-minute" are deliberately not matched.
_MONEY_RE = re.compile(
    r"(?:[$£€]\s?\d[\d,]*(?:\.\d+)?"
    r"|\b\d[\d,]*(?:\.\d+)?\s?(?:dollars?|pounds?|euros?|usd|gbp|eur)\b)",
    re.IGNORECASE,
)
_PERCENT_RE = re.compile(r"\b\d+(?:\.\d+)?\s?%")
_MULTIPLIER_RE = re.compile(r"\b\d+(?:\.\d+)?\s?x\b", re.IGNORECASE)


@dataclass(frozen=True)
class SalesDraft:
    """A generated draft plus its validated structured analysis."""

    subject: str
    body: str
    model: str
    confidence: Confidence
    analysis: SalesAnalysis
    warnings: tuple[str, ...] = ()

    @property
    def is_template(self) -> bool:
        return self.model == "template"


def word_count(text: str) -> int:
    return len(_WORD_RE.findall(text))


def _banned_hit(text: str) -> str | None:
    lowered = text.lower()
    for phrase in _BANNED_PHRASES:
        if phrase in lowered:
            return phrase
    return None


def _normalise(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def _subject_is_personalised(subject: str, brief: SalesBrief) -> bool:
    """The subject names the business or the known recipient.

    When no name was recorded there is nothing to personalise with, so the
    check is skipped rather than failing a draft for missing input.
    """
    lowered = subject.lower()
    business_name = brief.business.name.strip()
    if business_name and business_name.lower() in lowered:
        return True
    recipient = brief.recipient
    if recipient is not None and recipient.full_name.strip():
        first_name = recipient.full_name.split()[0]
        if first_name.lower() in lowered or recipient.full_name.strip().lower() in lowered:
            return True
    return not business_name and (
        recipient is None or not recipient.full_name.strip()
    )


def validate_sales_draft(
    draft: SalesDraft,
    *,
    brief: SalesBrief,
    allowed_text: str = "",
) -> tuple[str, ...]:
    """Structural + honesty checks; returns blocking problems (empty = ok).

    * banned / manipulative phrases (including fabricated urgency and invented
      losses) are rejected;
    * the body must open with a greeting, address a named recipient by name and
      contain one clear call to action;
    * the subject must name the business or recipient and must not duplicate
      the body;
    * placeholder tokens, repeated sentences and a body outside the short-form
      word budget are rejected;
    * any URL, money amount, percentage or multiplier must appear in the
      recorded evidence (no invented sources or results).
    """
    problems: list[str] = []
    subject = draft.subject.strip()
    body = draft.body.strip()
    if not subject:
        problems.append("Subject is empty")
    if not body:
        problems.append("Body is empty")

    for field_name, text in (("subject", subject), ("body", body)):
        hit = _banned_hit(text)
        if hit:
            problems.append(f"{field_name} contains banned phrase: {hit}")

    if subject and body and _normalise(subject) == _normalise(body):
        problems.append("Subject and body are identical")

    for field_name, text in (("subject", subject), ("body", body)):
        placeholder = _PLACEHOLDER_RE.search(text)
        if placeholder:
            problems.append(
                f"{field_name} contains placeholder text: {placeholder.group(0)}"
            )

    if body and not _GREETING_RE.match(body):
        problems.append("Body must open with a greeting")

    recipient = brief.recipient
    if body and recipient is not None and recipient.named:
        parts = recipient.full_name.split()
        first_name = parts[0] if parts else ""
        if first_name:
            greeting = _GREETING_NAME_RE.match(body)
            if greeting is None or greeting.group(1).lower() != first_name.lower():
                problems.append(
                    f"Body must greet the named recipient as {first_name}"
                )

    if body and not _CTA_RE.search(body):
        problems.append("Body is missing a clear call to action")

    if subject and not _subject_is_personalised(subject, brief):
        problems.append("Subject is not personalised to the business or recipient")

    if body:
        sentences = [
            _normalise(part)
            for part in _SENTENCE_SPLIT_RE.split(body)
            if len(_WORD_RE.findall(part)) >= 6
        ]
        if len(sentences) != len(set(sentences)):
            problems.append("Body repeats a sentence")

    count = word_count(draft.body)
    if body and not (_MIN_WORDS <= count <= _MAX_WORDS):
        problems.append(
            f"Body must be {_MIN_WORDS}-{_MAX_WORDS} words (has {count}); "
            f"target {_TARGET_MIN_WORDS}-{_TARGET_MAX_WORDS}"
        )

    allowed_lower = allowed_text.lower()
    for url in _URL_RE.findall(draft.body):
        if url.rstrip(".,)").lower() not in allowed_lower:
            problems.append(f"Body cites an unrecorded URL: {url}")

    for pattern, label in (
        (_MONEY_RE, "money"),
        (_PERCENT_RE, "percentage"),
        (_MULTIPLIER_RE, "multiplier"),
    ):
        for match in pattern.finditer(draft.body):
            token = match.group(0)
            if _normalise(token) not in allowed_lower:
                problems.append(
                    f"Body states an unsupported {label} claim: {token}"
                )

    for state_field, claim in (
        ("observation", brief.observation),
        ("capability", brief.capability),
    ):
        if (
            claim.state is ClaimState.UNKNOWN
            and claim.text.lower() in draft.body.lower()
        ):
            problems.append(
                f"{state_field} restates an UNKNOWN claim as if it were a fact"
            )

    return tuple(problems)


def _allowed_text(brief: SalesBrief) -> str:
    parts = [brief.business.name, brief.business.website, brief.business.domain]
    for claim in (brief.observation, brief.problem, brief.impact, brief.capability):
        parts.append(claim.text)
        for ref in claim.evidence:
            parts.extend([ref.evidence, ref.source_url, ref.key])
    if brief.recipient is not None:
        parts.extend(
            [
                brief.recipient.full_name,
                brief.recipient.title,
                brief.recipient.company_affiliation,
                brief.recipient.evidence,
                brief.recipient.source_url,
            ]
        )
    return "\n".join(p for p in parts if p)


_SYSTEM_PROMPT = (
    "You write short, honest B2B cold emails for OppleAI, an appointment-"
    "automation consultancy that serves salons, spas, med spas and wellness "
    "businesses. Write for a premium, credible, professional audience.\n"
    "Rules:\n"
    "- Use ONLY the supplied evidence. Never invent facts, numbers, losses, "
    "bookings, staffing issues, testimonials, credentials or guarantees.\n"
    "- Distinguish what was observed from what is only a possibility; phrase "
    "anything unproven as a question or a potential opportunity.\n"
    "- State at most one problem and one OppleAI capability, only if evidence "
    "supports them.\n"
    "- The body must be 50-90 words: one verified observation, one potential "
    "problem/opportunity, one credible capability, one low-friction invitation "
    "to a short call.\n"
    "- No generic praise, no feature lists, no empty superlatives, no fake "
    "urgency or scarcity unless a documented limitation is supplied, no "
    "invented competitor activity, no placeholder tokens such as [First Name].\n"
    "- Open with a greeting; address the named decision-maker by name if one is "
    "supplied, otherwise keep it neutral.\n"
    "- Make the subject specific to the business or recipient, and end with one "
    "clear, low-pressure call to action.\n"
    "Respond with JSON only:\n"
    '{"subject": "...", "body": "...", "observation": "...", "problem": "...", '
    '"capability": "...", "evidence_keys": ["..."], "principle_keys": ["..."], '
    '"unresolved": ["..."]}'
)


def _user_prompt(brief: SalesBrief) -> str:
    lines: list[str] = [
        f"Business: {brief.business.name}",
        f"Category: {brief.business.category or 'unknown'}",
        f"Location: {brief.business.city or 'unknown'}, "
        f"{brief.business.country or 'unknown'}",
    ]
    if brief.recipient is not None:
        lines.append(
            "Recipient: "
            + (brief.recipient.full_name or "general contact")
            + (f" ({brief.recipient.title})" if brief.recipient.title else "")
            + f" [email status: {brief.recipient.email_status}]"
        )
    else:
        lines.append("Recipient: none discovered")
    lines.append("Evidence (use only these; cite their keys):")
    refs: list[str] = []
    for claim in (brief.observation, brief.problem, brief.impact, brief.capability):
        for ref in claim.evidence:
            refs.append(
                f"- {ref.key} [{ref.confidence}]: {ref.evidence}"
                + (f" ({ref.source_url})" if ref.source_url else "")
            )
    lines.extend(refs or ["- (none recorded; keep the email hypothetical)"])
    lines.append(
        "Recorded observation state: " + str(brief.observation.state)
    )
    lines.append(
        "Selected principles (use only these keys): "
        + ", ".join(p.key for p in brief.principles)
    )
    lines.append("Allowed evidence keys: " + ", ".join(sorted({r.key for r in _all_refs(brief)})))
    return "\n".join(lines)


def _all_refs(brief: SalesBrief) -> list[Any]:
    refs: list[Any] = []
    for claim in (brief.observation, brief.problem, brief.impact, brief.capability):
        refs.extend(claim.evidence)
    return refs


class SalesDrafter:
    """Generate one grounded sales draft through an OpenAI-compatible endpoint."""

    def __init__(
        self,
        settings: Settings,
        *,
        session: Any = None,
        budget: AiCallBudget | None = None,
    ) -> None:
        self.settings = settings
        self._session = session
        # Optional per-run call budget, shared with the existing AI path.
        self._budget = budget

    @property
    def session(self) -> Any:
        if self._session is None:
            import requests

            self._session = requests.Session()
        return self._session

    def draft(self, brief: SalesBrief) -> SalesDraft:
        settings = self.settings
        if not settings.ai_enabled:
            raise ValueError(
                "AI sales drafting is not enabled (set LEAD_AGENT_AI_ENABLED=true)"
            )
        if not settings.ai_api_key and not is_local_endpoint(settings.ai_base_url):
            raise ValueError(
                "AI sales drafting requires an API key (LEAD_AGENT_AI_API_KEY)"
            )

        allowed = _allowed_text(brief)
        prompt = _user_prompt(brief)
        # The shared transport owns the request, the optional cache, the call
        # budget and the single retry for unusable output. A transport failure
        # raises: it is never silently replaced by a template draft.
        parsed = fetch_ai_json(
            settings,
            system_prompt=_SYSTEM_PROMPT,
            user_prompt=prompt,
            temperature=0.3,
            session=self.session,
            budget=self._budget,
        )
        analysis = validate_analysis(parsed, brief=brief)
        draft = SalesDraft(
            subject=analysis.subject,
            body=analysis.body,
            model=settings.ai_model,
            confidence=Confidence.INFERRED,
            analysis=analysis,
        )
        problems = validate_sales_draft(draft, brief=brief, allowed_text=allowed)
        return SalesDraft(
            subject=draft.subject,
            body=draft.body,
            model=draft.model,
            confidence=draft.confidence,
            analysis=draft.analysis,
            warnings=problems,
        )


def render_sales_template(brief: SalesBrief) -> SalesDraft:
    """Deterministic, offline sales draft from recorded evidence only.

    Explicitly labelled ``template`` so it can never be mistaken for AI output.
    It states a problem only when there is a grounded observation, and always
    frames the impact as a possibility.
    """
    name = brief.business.name.strip() or "there"
    salutation = (
        f"Hi {brief.recipient.full_name.split()[0]},"
        if brief.recipient is not None and brief.recipient.named
        else "Hello,"
    )
    lines = [salutation, ""]

    if brief.observation.grounded:
        lines.append(f"I had a quick look at {name}, where {brief.observation.text}.")
    else:
        lines.append(
            f"I wanted to reach out about how {name} handles enquiries and "
            "bookings. I have not been able to review your current setup yet, so "
            "I am keeping this general rather than assuming anything."
        )

    if brief.problem.grounded:
        lines.append(f"If I have read that right, {brief.problem.text}.")

    if brief.capability_evidence:
        lines.append(
            f"OppleAI provides {brief.capability.text} for appointment-based businesses."
        )
    elif not brief.observation.grounded:
        lines.append(
            "OppleAI helps appointment-based businesses automate booking and "
            "follow-up so enquiries do not slip through."
        )

    lines.append("")
    lines.append(
        "Would you be open to a short 15-minute call? If not, no problem at all."
    )
    body = "\n".join(lines).strip()

    observation = brief.observation.text if brief.observation.grounded else (
        "No observation was available; the email is framed as a general question."
    )
    analysis = SalesAnalysis(
        subject=f"A quick idea for {name}",
        body=body,
        observation=observation,
        problem=brief.problem.text,
        capability=brief.capability.text,
        evidence_keys=tuple(
            dict.fromkeys(
                ref.key
                for claim in (brief.observation, brief.problem, brief.capability)
                for ref in claim.evidence
            )
        ),
        principle_keys=tuple(p.key for p in brief.principles),
        unresolved=brief.unresolved,
        confidence=Confidence.INFERRED if brief.observation.grounded else Confidence.UNKNOWN,
    )
    draft = SalesDraft(
        subject=analysis.subject,
        body=body,
        model="template",
        confidence=analysis.confidence,
        analysis=analysis,
    )
    problems = validate_sales_draft(draft, brief=brief, allowed_text=_allowed_text(brief))
    return SalesDraft(
        subject=draft.subject,
        body=draft.body,
        model=draft.model,
        confidence=draft.confidence,
        analysis=draft.analysis,
        warnings=problems,
    )


def choose_drafter(settings: Settings) -> str:
    """Which path will run: ``ai`` when enabled, otherwise ``template``."""
    return "ai" if settings.ai_enabled else "template"


def generate_sales_draft(
    brief: SalesBrief,
    settings: Settings,
    *,
    drafter: SalesDrafter | None = None,
) -> SalesDraft:
    """Generate a draft, using AI when enabled and the template otherwise.

    A failed AI call raises; it is never silently substituted with a template.
    """
    if settings.ai_enabled:
        engine = drafter or SalesDrafter(settings)
        return engine.draft(brief)
    return render_sales_template(brief)


__all__ = [
    "SalesDraft",
    "SalesDrafter",
    "choose_drafter",
    "generate_sales_draft",
    "render_sales_template",
    "validate_sales_draft",
    "word_count",
]
