"""Deterministic rubric for reviewing sales drafts.

The rubric scores the six qualities the review step cares about:

* **grounding** — claims are traceable to recorded evidence;
* **personalization** — the subject and greeting fit the named recipient;
* **relevance** — the draft talks about the recorded situation, not a generic
  pitch;
* **clarity** — short, concrete, free of placeholders and repetition;
* **cta** — one clear, low-pressure next step;
* **compliance** — no banned/manipulative language and no unsupported numbers.

Scores are deterministic: the same draft, brief and allowed text always produce
the same result. The rubric is a review aid, not a substitute for the blocking
checks in :func:`app.sales.drafter.validate_sales_draft`; a draft with any
blocking problem can never be marked as passing.

It deliberately does not measure business outcomes. Nothing here can claim a
reply, booking or conversion rate: those require recorded outcome data.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.sales.drafter import SalesDraft, validate_sales_draft, word_count
from app.sales.strategy import SalesBrief

DIMENSIONS: tuple[str, ...] = (
    "grounding",
    "personalization",
    "relevance",
    "clarity",
    "cta",
    "compliance",
)

# A draft may pass review at this overall score when it has no blocking issue.
PASS_SCORE = 70


@dataclass(frozen=True)
class DimensionScore:
    name: str
    score: int
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class DraftEvaluation:
    dimensions: tuple[DimensionScore, ...]
    blocking: tuple[str, ...] = ()

    @property
    def overall(self) -> float:
        if not self.dimensions:
            return 0.0
        return round(
            sum(item.score for item in self.dimensions) / len(self.dimensions), 2
        )

    @property
    def passed(self) -> bool:
        return not self.blocking and self.overall >= PASS_SCORE

    def score_for(self, name: str) -> DimensionScore | None:
        for item in self.dimensions:
            if item.name == name:
                return item
        return None

    def as_dict(self) -> dict[str, object]:
        return {
            "overall": self.overall,
            "passed": self.passed,
            "blocking": list(self.blocking),
            "dimensions": {
                item.name: {"score": item.score, "reasons": list(item.reasons)}
                for item in self.dimensions
            },
        }


def _clamp(score: int) -> int:
    return max(0, min(100, score))


def _matching(problems: tuple[str, ...], *needles: str) -> tuple[str, ...]:
    lowered = [(problem, problem.lower()) for problem in problems]
    return tuple(
        problem
        for problem, text in lowered
        if any(needle in text for needle in needles)
    )


def _recorded_keys(brief: SalesBrief) -> set[str]:
    keys: set[str] = set()
    for claim in (brief.observation, brief.problem, brief.impact, brief.capability):
        for ref in claim.evidence:
            keys.add(ref.key)
    return keys


def _first_name(brief: SalesBrief) -> str:
    if brief.recipient is None:
        return ""
    parts = brief.recipient.full_name.split()
    return parts[0] if parts else ""


def _grounding(
    draft: SalesDraft,
    brief: SalesBrief,
    problems: tuple[str, ...],
    recorded_keys: set[str],
) -> DimensionScore:
    score = 100
    reasons: list[str] = []
    keys = set(draft.analysis.evidence_keys)
    if not keys:
        score -= 40
        reasons.append("no evidence keys are cited")
    fabricated = keys - recorded_keys
    if fabricated:
        score -= 30 * len(fabricated)
        reasons.append("unrecorded evidence keys: " + ", ".join(sorted(fabricated)))
    for problem in _matching(
        problems, "unsupported", "unrecorded url", "unknown claim"
    ):
        score -= 30
        reasons.append(problem)
    if not brief.observation.grounded:
        reasons.append("no observation was recorded for this business")
    return DimensionScore("grounding", _clamp(score), tuple(reasons))


def _personalization(
    draft: SalesDraft, brief: SalesBrief, problems: tuple[str, ...]
) -> DimensionScore:
    score = 0
    reasons: list[str] = []
    if not _matching(problems, "subject is not personalised"):
        score += 30
    else:
        reasons.append("subject is generic")
    if not _matching(problems, "open with a greeting"):
        score += 20
    else:
        reasons.append("body has no greeting")
    if brief.recipient is not None and brief.recipient.named:
        name = _first_name(brief)
        if not _matching(problems, "named recipient"):
            score += 30
        else:
            reasons.append(f"named recipient {name} is not greeted")
        if name and name.lower() in draft.body.lower():
            score += 20
        else:
            reasons.append("recipient name is absent from the body")
    else:
        # Nothing was recorded to personalise with; do not penalise the draft.
        score += 50
    return DimensionScore("personalization", _clamp(score), tuple(reasons))


def _relevance(
    draft: SalesDraft, brief: SalesBrief, recorded_keys: set[str]
) -> DimensionScore:
    score = 0
    reasons: list[str] = []
    keys = set(draft.analysis.evidence_keys)
    if not recorded_keys:
        score += 50
        reasons.append("no evidence was recorded; nothing to be relevant to")
    elif keys & recorded_keys:
        score += 50
    else:
        reasons.append("the draft does not reference a recorded signal")
    if not (keys - recorded_keys):
        score += 25
    else:
        reasons.append("the draft cites evidence that was not recorded")
    body = draft.body.lower()
    context = (
        brief.business.name.lower().strip(),
        (brief.business.category or "").lower().strip(),
    )
    if any(token and token in body for token in context):
        score += 25
    else:
        reasons.append("the body does not mention the business or its category")
    return DimensionScore("relevance", _clamp(score), tuple(reasons))


def _clarity(draft: SalesDraft, problems: tuple[str, ...]) -> DimensionScore:
    score = 0
    reasons: list[str] = []
    count = word_count(draft.body)
    if 50 <= count <= 90:
        score += 40
    elif 35 <= count <= 130:
        score += 20
        reasons.append(f"body is outside the 50-90 word target ({count} words)")
    else:
        reasons.append(f"body is {count} words, outside the hard limit")
    if not _matching(problems, "repeats a sentence"):
        score += 20
    else:
        reasons.append("body repeats a sentence")
    if not _matching(problems, "placeholder"):
        score += 20
    else:
        reasons.append("body contains placeholder text")
    subject = draft.subject.strip()
    if subject and len(subject) <= 80 and not _matching(problems, "identical"):
        score += 20
    else:
        reasons.append("subject is missing, too long or identical to the body")
    return DimensionScore("clarity", _clamp(score), tuple(reasons))


def _cta(draft: SalesDraft, problems: tuple[str, ...]) -> DimensionScore:
    missing = _matching(problems, "call to action")
    if missing:
        return DimensionScore("cta", 0, missing)
    if draft.body.count("?") > 2:
        return DimensionScore(
            "cta", 70, ("more than one question competes for an answer",)
        )
    return DimensionScore("cta", 100)


def _compliance(problems: tuple[str, ...]) -> DimensionScore:
    score = 100
    reasons: list[str] = []
    penalties = (
        (("banned phrase",), 40),
        (("placeholder",), 40),
        (("unsupported",), 30),
        (("repeats a sentence",), 20),
        (("identical",), 20),
        (("open with a greeting",), 10),
        (("call to action",), 20),
    )
    seen: set[str] = set()
    for needles, penalty in penalties:
        hits = _matching(problems, *needles)
        for hit in hits:
            if hit in seen:
                continue
            seen.add(hit)
            score -= penalty
            reasons.append(hit)
    return DimensionScore("compliance", _clamp(score), tuple(reasons))


def evaluate_sales_draft(
    draft: SalesDraft,
    *,
    brief: SalesBrief,
    allowed_text: str = "",
) -> DraftEvaluation:
    """Score a draft with the deterministic six-dimension rubric."""
    problems = validate_sales_draft(
        draft, brief=brief, allowed_text=allowed_text
    )
    recorded_keys = _recorded_keys(brief)
    fabricated = set(draft.analysis.evidence_keys) - recorded_keys
    blocking = tuple(
        dict.fromkeys(
            (
                *problems,
                *(
                    f"fabricated evidence key: {key}"
                    for key in sorted(fabricated)
                ),
            )
        )
    )
    dimensions = (
        _grounding(draft, brief, problems, recorded_keys),
        _personalization(draft, brief, problems),
        _relevance(draft, brief, recorded_keys),
        _clarity(draft, problems),
        _cta(draft, problems),
        _compliance(problems),
    )
    return DraftEvaluation(dimensions=dimensions, blocking=blocking)


__all__ = [
    "DIMENSIONS",
    "PASS_SCORE",
    "DimensionScore",
    "DraftEvaluation",
    "evaluate_sales_draft",
]
