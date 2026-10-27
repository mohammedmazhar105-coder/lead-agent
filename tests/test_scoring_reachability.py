"""P1 audit: scoring reachability, config integrity and duplicate-safety.

These tests pin the findings from the scoring audit:

* every fact named in ``components_rules`` is producible from real evidence;
* every signal key referenced by ``signal_to_fact`` has an extraction rule
  (no inert aliases that imply capability the pipeline cannot deliver);
* duplicate signals never inflate a component score;
* the configured bands (POSSIBLE / WARM / HOT) are reachable from the
  confidence the extractor actually assigns.
"""

from __future__ import annotations

from app.config.defaults import (
    load_categories,
    load_scoring,
    load_signal_rules,
)
from app.models import Business, Classification, Confidence, Signal, SignalCategory
from app.scoring.engine import Fact, build_facts, compute_score

# Facts produced directly in code from the business/location record rather than
# from an extracted signal. Keep in sync with ``build_facts``.
_DIRECT_FACTS = {
    "target_category_exact",
    "target_category_related",
    "country_supported",
    "has_website",
    "has_contact",
    "multiple_locations",
}


def _signal_keys() -> set[str]:
    return {str(rule["key"]) for rule in load_signal_rules()}


def _signal_to_fact() -> dict[str, list[str]]:
    return {
        str(fact): [str(k) for k in keys]
        for fact, keys in load_scoring().get("signal_to_fact", {}).items()
    }


def _points_for(facts: dict[str, Fact]) -> int:
    return compute_score(facts, load_scoring(), business_id=1).total


def test_every_component_fact_is_producible() -> None:
    """No scoring rule may depend on a fact nothing can ever produce."""
    scoring = load_scoring()
    signal_keys = _signal_keys()
    fact_targets = set(_signal_to_fact())
    for rules in scoring["components_rules"].values():
        for rule in rules:
            fact = str(rule["fact"])
            assert (
                fact in _DIRECT_FACTS
                or fact in fact_targets
                or fact in signal_keys
            ), f"fact {fact!r} has no producer"


def test_signal_to_fact_references_only_emitted_signals() -> None:
    """Each alias in signal_to_fact must be emitted by a rule or metadata."""
    emitted = _signal_keys() | {"multiple_locations"}
    for fact, keys in _signal_to_fact().items():
        for key in keys:
            assert key in emitted, f"alias {key!r} for {fact!r} is never emitted"


def _signal(key: str, confidence: Confidence, source_url: str = "https://a.example/") -> Signal:
    return Signal(
        business_id=1,
        category=SignalCategory.OPERATIONAL,
        key=key,
        value=key,
        evidence=f"{key} evidence",
        confidence=confidence,
        source_url=source_url,
    )


def test_duplicate_signals_same_key_do_not_inflate() -> None:
    """The same key observed on two pages is one fact, scored once."""
    business = Business(name="A")
    first = _signal("call_to_book", Confidence.VERIFIED, "https://a.example/")
    second = _signal("call_to_book", Confidence.VERIFIED, "https://a.example/contact")
    facts = build_facts(
        business, [], [first, second], categories_config=load_categories()
    )
    score = compute_score(facts, load_scoring(), business_id=1)
    contribs = [c for c in score.contributions if c.key == "booking_friction"]
    assert len(contribs) == 1
    assert contribs[0].points == 6.0
    assert score.automation == 6


def test_two_keys_mapping_to_same_fact_count_once() -> None:
    """call_to_book + manual_booking_language collapse to one booking_friction."""
    business = Business(name="A")
    facts = build_facts(
        business,
        [],
        [
            _signal("call_to_book", Confidence.VERIFIED),
            _signal("manual_booking_language", Confidence.INFERRED),
        ],
        categories_config=load_categories(),
    )
    assert facts["booking_friction"].confidence == Confidence.VERIFIED
    score = compute_score(facts, load_scoring(), business_id=1)
    contribs = [c for c in score.contributions if c.key == "booking_friction"]
    assert len(contribs) == 1
    assert score.automation == 6


def test_same_key_rows_upgrade_keeps_strongest_confidence() -> None:
    """An INFERRED row from before a rule-confidence upgrade never masks the
    later VERIFIED row: the fact keeps VERIFIED, scores once at the VERIFIED
    multiplier (1.0, not 0.5)."""
    business = Business(name="A")
    older_inferred = _signal(
        "call_to_book", Confidence.INFERRED, "https://a.example/contact"
    )
    newer_verified = _signal(
        "call_to_book", Confidence.VERIFIED, "https://a.example/booking"
    )
    facts = build_facts(
        business, [], [older_inferred, newer_verified], categories_config=load_categories()
    )
    assert facts["booking_friction"].confidence == Confidence.VERIFIED
    score = compute_score(facts, load_scoring(), business_id=1)
    contribs = [c for c in score.contributions if c.key == "booking_friction"]
    assert len(contribs) == 1
    assert contribs[0].points == 6.0
    assert score.automation == 6
    # Contrast: scored at INFERRED the same fact would be worth half (3).
    inferred_facts = build_facts(
        business, [], [older_inferred], categories_config=load_categories()
    )
    assert compute_score(inferred_facts, load_scoring(), business_id=1).automation == 3


def test_bands_are_reachable_from_theoretical_all_verified_facts() -> None:
    """All four components at their rules give a full 100 (HOT)."""
    scoring = load_scoring()
    facts = {
        str(rule["fact"]): Fact(True, Confidence.VERIFIED, "evidence")
        for rules in scoring["components_rules"].values()
        for rule in rules
    }
    score = compute_score(facts, scoring, business_id=1)
    assert score.fit == 25
    assert score.complexity == 25
    assert score.automation == 25
    assert score.buying == 25
    assert score.total == 100
    assert score.classification == Classification.HOT


def test_natural_confidence_ceiling_reaches_hot() -> None:
    """Using each fact's real extraction confidence the bands stay reachable."""
    scoring = load_scoring()
    signal_conf = {str(r["key"]): str(r["confidence"]) for r in load_signal_rules()}

    facts: dict[str, Fact] = {}
    for rules in scoring["components_rules"].values():
        for rule in rules:
            fact = str(rule["fact"])
            if fact in facts:
                continue
            confidences = [
                signal_conf[key]
                for key in scoring.get("signal_to_fact", {}).get(fact, [])
                if key in signal_conf
            ]
            confidence = (
                Confidence.VERIFIED
                if not confidences
                else Confidence(max(confidences, key=["UNKNOWN", "INFERRED", "VERIFIED"].index))
            )
            facts[fact] = Fact(True, confidence, "evidence")

    score = compute_score(facts, scoring, business_id=1)
    # automation is confidence-limited: only booking_friction is VERIFIED.
    assert score.automation == 16
    assert score.buying == 23
    assert score.total >= 80
    assert score.classification == Classification.HOT


def test_possible_band_reachable_from_fit_and_complexity_alone() -> None:
    """25 fit points + a fully evidenced complexity component reaches POSSIBLE."""
    scoring = load_scoring()
    facts = {
        fact: Fact(True, Confidence.VERIFIED, "evidence")
        for fact in (
            "target_category_exact",
            "country_supported",
            "has_website",
            "has_contact",
            "multiple_locations",
            "staff_visible",
            "online_booking",
            "appointment_based",
            "hours_detail",
            "services_rich",
        )
    }
    score = compute_score(facts, scoring, business_id=1)
    assert score.total == 50
    assert score.classification == Classification.POSSIBLE
