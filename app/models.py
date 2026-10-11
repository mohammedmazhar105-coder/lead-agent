"""Domain models shared across Lead Agent packages.

These are plain dataclasses (no ORM coupling) so any storage or provider
implementation can consume them. Confidence is a first-class concept: nothing
in this system may upgrade an ``INFERRED`` observation to ``VERIFIED``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Any


class Confidence(StrEnum):
    """Evidence confidence classification.

    VERIFIED - directly observed in a named source (quote/URL retained).
    INFERRED - concluded from evidence but not directly stated.
    UNKNOWN  - no usable evidence; must never be presented as fact.
    """

    VERIFIED = "VERIFIED"
    INFERRED = "INFERRED"
    UNKNOWN = "UNKNOWN"


class SignalCategory(StrEnum):
    IDENTITY = "identity"
    SCALE = "scale"
    OPERATIONAL = "operational"
    BUYING = "buying"


class Classification(StrEnum):
    HOT = "HOT"
    WARM = "WARM"
    POSSIBLE = "POSSIBLE"
    LOW_PRIORITY = "LOW PRIORITY"


class AnalysisType(StrEnum):
    RULE = "rule"
    AI = "ai"


@dataclass(frozen=True)
class SourceRecord:
    """A retrieval event: where a batch of evidence came from."""

    id: int | None = None
    business_id: int | None = None
    source_type: str = ""
    source_url: str = ""
    provider: str = ""
    summary: str = ""
    retrieved_at: str = ""


@dataclass(frozen=True)
class Business:
    """Business identity captured during discovery."""

    id: int | None = None
    name: str = ""
    website: str = ""
    domain: str = ""
    phone: str = ""
    address: str = ""
    city: str = ""
    region: str = ""
    country: str = ""
    category: str = ""
    source: str = ""
    source_url: str = ""
    created_at: str = ""
    updated_at: str = ""


@dataclass(frozen=True)
class Location:
    id: int | None = None
    business_id: int | None = None
    name: str = ""
    address: str = ""
    city: str = ""
    region: str = ""
    country: str = ""
    latitude: float | None = None
    longitude: float | None = None
    source_url: str = ""


@dataclass(frozen=True)
class Signal:
    """An observed fact about a business with full provenance."""

    id: int | None = None
    business_id: int | None = None
    source_id: int | None = None
    category: SignalCategory = SignalCategory.IDENTITY
    key: str = ""
    value: str = ""
    evidence: str = ""
    confidence: Confidence = Confidence.UNKNOWN
    source_url: str = ""
    source_type: str = ""
    observed_at: str = ""


@dataclass(frozen=True)
class ScoreContribution:
    """One explainable line item that produced a component score."""

    component: str
    key: str
    label: str
    points: float
    confidence: Confidence
    evidence: str = ""


@dataclass(frozen=True)
class LeadScore:
    id: int | None = None
    business_id: int | None = None
    total: int = 0
    classification: Classification = Classification.LOW_PRIORITY
    fit: int = 0
    complexity: int = 0
    automation: int = 0
    buying: int = 0
    contributions: tuple[ScoreContribution, ...] = ()
    scored_at: str = ""


@dataclass(frozen=True)
class Opportunity:
    """AI or rule-based analysis output for a business."""

    id: int | None = None
    business_id: int | None = None
    analysis_type: AnalysisType = AnalysisType.RULE
    pain_points: tuple[str, ...] = ()
    opportunities: tuple[str, ...] = ()
    recommended_solution: str = ""
    recommended_package: str = ""
    package_price_usd: int = 0
    estimated_monthly_value_usd: int = 0
    confidence: Confidence = Confidence.UNKNOWN
    reasoning: str = ""
    ungrounded_claims: tuple[str, ...] = ()
    created_at: str = ""


@dataclass(frozen=True)
class ResearchOutcome:
    """A single website-research attempt with its diagnosed result.

    Persisted so every attempt is auditable, including the cases that used to
    vanish: fetches that failed, were skipped for lack of a website, or
    succeeded at the HTTP level but yielded no extractable text.
    """

    id: int | None = None
    business_id: int | None = None
    source_url: str = ""
    outcome: str = ""
    pages_fetched: int = 0
    signals_added: int = 0
    reason: str = ""
    created_at: str = ""


def to_dict(obj: Any) -> dict[str, Any]:
    """Convert a dataclass (or nested dataclass graph) to a plain dict."""
    if hasattr(obj, "__dataclass_fields__"):
        return {k: _plain(v) for k, v in asdict(obj).items()}
    raise TypeError(f"not a dataclass: {type(obj)!r}")


def _plain(value: Any) -> Any:
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, StrEnum):
        return str(value)
    return value


__all__ = [
    "AnalysisType",
    "Business",
    "Classification",
    "Confidence",
    "Location",
    "Opportunity",
    "ResearchOutcome",
    "ScoreContribution",
    "Signal",
    "SignalCategory",
    "SourceRecord",
    "LeadScore",
    "to_dict",
]
