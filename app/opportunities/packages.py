"""Package recommendation: highest-priority package whose rules all match."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.models import LeadScore


@dataclass(frozen=True)
class PackageChoice:
    id: str
    name: str
    price_usd: int
    monthly_value_usd: int


def _condition_met(condition: dict[str, Any], score: LeadScore, location_count: int) -> bool:
    for key, value in condition.items():
        if key == "min_locations":
            if location_count < int(value):
                return False
        elif key == "min_total_score":
            if score.total < int(value):
                return False
        elif key == "min_complexity":
            if score.complexity < int(value):
                return False
        else:
            raise ValueError(f"unknown package requirement: {key}")
    return True


def _requirements_met(
    requirements: dict[str, Any], score: LeadScore, location_count: int
) -> bool:
    if not requirements:
        return True
    results: list[bool] = []
    for combinator, conditions in requirements.items():
        if combinator not in ("any", "all"):
            raise ValueError(f"unknown requirements combinator: {combinator}")
        typed = list(conditions)
        if not typed:
            results.append(True)
            continue
        evaluated = [_condition_met(c, score, location_count) for c in typed]
        results.append(any(evaluated) if combinator == "any" else all(evaluated))
    return all(results)


def select_package(
    score: LeadScore,
    location_count: int,
    packages_config: dict[str, Any],
) -> PackageChoice:
    """Pick the package with the highest priority that the lead qualifies for."""
    packages = sorted(
        packages_config.get("packages", []),
        key=lambda p: int(p.get("priority", 0)),
        reverse=True,
    )
    for package in packages:
        if _requirements_met(package.get("requirements", {}), score, location_count):
            values = packages_config.get("value_estimates", {}).get(package.get("id"), {})
            return PackageChoice(
                id=str(package.get("id", "")),
                name=str(package.get("name", "")),
                price_usd=int(package.get("price_usd", 0)),
                monthly_value_usd=int(values.get("monthly_usd", 0)),
            )
    raise ValueError("packages config has no package with matching requirements")


__all__ = ["PackageChoice", "select_package"]
