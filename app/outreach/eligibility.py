"""Prospect eligibility and evidence-backed business weakness analysis.

A weakness is only reported when a recorded signal (or the recorded absence of
a website) supports it; the confidence of the weakness is the confidence of
that evidence, and is never upgraded. Eligibility is a deterministic decision
made from those weaknesses and the lead score alone.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from app.config.defaults import load_outreach
from app.models import Business, Confidence, LeadScore, Signal
from app.outreach.models import EligibilityStatus, ProspectAssessment, Weakness

_RANK = {Confidence.UNKNOWN: 0, Confidence.INFERRED: 1, Confidence.VERIFIED: 2}


def _weakness_rules(config: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    rules: dict[str, Mapping[str, Any]] = {}
    for rule in config.get("weakness_rules", []):
        if isinstance(rule, Mapping) and rule.get("signal_key"):
            rules[str(rule["signal_key"])] = rule
    return rules


def _no_website_weakness(config: Mapping[str, Any]) -> Weakness:
    spec = config.get("eligibility", {}).get("no_website_weakness", {})
    return Weakness(
        key="no_website",
        label=str(spec.get("label", "No website found")),
        detail=str(
            spec.get(
                "weakness",
                "No website was found, so customers cannot book online",
            )
        ),
        severity=str(spec.get("severity", "high")),
        # Absence is only asserted from discovery, so it is inferred, not seen.
        confidence=Confidence.INFERRED,
        evidence="Discovery record has no website URL",
        source_url="",
    )


def find_weaknesses(
    business: Business,
    signals: Sequence[Signal],
    *,
    config: Mapping[str, Any] | None = None,
) -> list[Weakness]:
    """Return evidence-backed weaknesses for a business, strongest first."""
    cfg = config if config is not None else load_outreach()
    rules = _weakness_rules(cfg)
    found: dict[str, Weakness] = {}
    for signal in signals:
        rule = rules.get(signal.key)
        if rule is None or signal.key in found:
            continue
        found[signal.key] = Weakness(
            key=signal.key,
            label=str(rule.get("label", signal.key)),
            detail=str(rule.get("weakness", "")),
            severity=str(rule.get("severity", "medium")),
            confidence=signal.confidence,
            evidence=signal.evidence,
            source_url=signal.source_url,
        )
    if not business.website.strip() and "no_website" not in found:
        found["no_website"] = _no_website_weakness(cfg)
    return sorted(
        found.values(),
        key=lambda w: (-_RANK[w.confidence], w.key),
    )


def assess_prospect(
    business: Business,
    score: LeadScore | None,
    signals: Sequence[Signal],
    *,
    config: Mapping[str, Any] | None = None,
) -> ProspectAssessment:
    """Decide whether a business may enter the outreach workflow."""
    cfg = config if config is not None else load_outreach()
    eligibility_cfg = cfg.get("eligibility", {})
    min_score = int(eligibility_cfg.get("min_total_score", 0))
    require_weakness = bool(eligibility_cfg.get("require_weakness", True))
    total = score.total if score is not None else 0

    weaknesses = find_weaknesses(business, signals, config=cfg)
    reasons: list[str] = []
    if total < min_score:
        reasons.append(f"Lead score {total} is below the outreach minimum {min_score}")

    if weaknesses:
        if reasons:
            return _result(business.id, EligibilityStatus.INELIGIBLE, weaknesses, reasons)
        return _result(
            business.id,
            EligibilityStatus.ELIGIBLE,
            weaknesses,
            [f"{len(weaknesses)} automation weakness(es) found"],
        )

    if require_weakness:
        reasons.append("No automation weaknesses were found")
    has_website = bool(business.website.strip())
    has_signals = bool(signals)
    if has_website and has_signals:
        return _result(business.id, EligibilityStatus.INELIGIBLE, weaknesses, reasons)
    reasons.append("Not enough recorded evidence to judge fit")
    return _result(business.id, EligibilityStatus.UNKNOWN, weaknesses, reasons)


def _result(
    business_id: int | None,
    status: EligibilityStatus,
    weaknesses: Sequence[Weakness],
    reasons: Sequence[str],
) -> ProspectAssessment:
    confidence = (
        min((w.confidence for w in weaknesses), key=lambda c: _RANK[c])
        if weaknesses
        else Confidence.UNKNOWN
    )
    return ProspectAssessment(
        business_id=int(business_id or 0),
        status=status,
        eligible=status is EligibilityStatus.ELIGIBLE,
        reasons=tuple(reasons),
        weaknesses=tuple(weaknesses),
        confidence=confidence,
    )


def summarize(weaknesses: Sequence[Weakness]) -> str:
    """A one-line summary of weaknesses for storage on a draft."""
    if not weaknesses:
        return ""
    return "; ".join(f"{w.label} ({w.severity})" for w in weaknesses[:4])


__all__ = ["assess_prospect", "find_weaknesses", "summarize"]
