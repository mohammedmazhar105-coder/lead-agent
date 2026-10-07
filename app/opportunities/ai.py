"""Optional AI analysis over an OpenAI-compatible endpoint.

Disabled by default. Claims are never trusted as-is: every returned claim is
grounded against recorded signals and evidence, ungrounded claims are moved to
``ungrounded_claims``, and AI output is capped at INFERRED confidence.
"""

from __future__ import annotations

import json
from typing import Any

from app.config.settings import Settings
from app.database.repository import utc_now
from app.logging_utils import get_logger
from app.models import AnalysisType, Confidence, Opportunity
from app.opportunities.grounding import ground_claims
from app.opportunities.packages import select_package
from app.opportunities.rules import AnalysisContext

logger = get_logger(__name__)

_SYSTEM_PROMPT = (
    "You are a B2B automation consultant. Analyze a lead using ONLY the "
    "provided evidence. Every claim must cite a signal key from the evidence "
    "list in parentheses, e.g. '(call_to_book)'. Never invent facts, tools, "
    "numbers or events not present in the evidence. Respond with JSON: "
    '{"pain_points": [...], "opportunities": [...], "recommended_solution": "..."}'
)


class AIAnalyzer:
    def __init__(self, settings: Settings, *, session: Any = None) -> None:
        self.settings = settings
        self._session = session

    @property
    def session(self) -> Any:
        if self._session is None:
            import requests

            self._session = requests.Session()
        return self._session

    def analyze(self, context: AnalysisContext) -> Opportunity:
        settings = self.settings
        if not settings.ai_enabled:
            raise ValueError("AI analysis is not enabled (set LEAD_AGENT_AI_ENABLED=true)")
        if not settings.ai_api_key:
            raise ValueError("AI analysis requires an API key (LEAD_AGENT_AI_API_KEY)")

        choice = select_package(context.score, len(context.locations), context.packages_config)
        payload = {
            "model": settings.ai_model,
            "temperature": 0,
            "max_tokens": settings.ai_max_tokens,
            "messages": [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": self._evidence_prompt(context)},
            ],
        }
        try:
            response = self.session.post(
                f"{settings.ai_base_url.rstrip('/')}/chat/completions",
                json=payload,
                headers={
                    "Authorization": f"Bearer {settings.ai_api_key}",
                    "Content-Type": "application/json",
                },
                timeout=settings.http_timeout,
            )
        except Exception as exc:  # noqa: BLE001 - surface as a clean domain error
            raise ValueError(f"AI request failed: {exc}") from exc
        if response.status_code != 200:
            raise ValueError(f"AI request failed with status {response.status_code}")

        try:
            data = response.json()
            content = data["choices"][0]["message"]["content"]
            parsed = json.loads(content)
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ValueError(f"AI response was not valid JSON: {exc}") from exc

        raw_pains = parsed.get("pain_points", [])
        raw_opportunities = parsed.get("opportunities", [])
        raw_solution = parsed.get("recommended_solution", "")
        if not isinstance(raw_pains, list) or not isinstance(raw_opportunities, list):
            raise ValueError("AI response was not valid JSON: unexpected field types")
        if not isinstance(raw_solution, str):
            raise ValueError("AI response was not valid JSON: unexpected field types")

        signal_keys = [signal.key for signal in context.signals]
        evidence = [signal.evidence for signal in context.signals]

        grounded_pains, ungrounded = ground_claims(
            [str(p) for p in raw_pains], signal_keys=signal_keys, evidence=evidence
        )
        grounded_opportunities, ungrounded_opps = ground_claims(
            [str(o) for o in raw_opportunities], signal_keys=signal_keys, evidence=evidence
        )
        ungrounded.extend(ungrounded_opps)
        grounded_solution, ungrounded_solution = ground_claims(
            [raw_solution] if raw_solution else [], signal_keys=signal_keys, evidence=evidence
        )
        ungrounded.extend(ungrounded_solution)

        solution = (
            grounded_solution[0]
            if grounded_solution
            else f"{choice.name} automation package"
        )
        grounded_count = len(grounded_pains) + len(grounded_opportunities)
        claimed_count = len(raw_pains) + len(raw_opportunities)
        confidence = (
            Confidence.INFERRED if grounded_count else Confidence.UNKNOWN
        )
        logger.info(
            "ai.analyze grounded=%s ungrounded=%s", grounded_count, len(ungrounded)
        )

        return Opportunity(
            business_id=context.business.id,
            analysis_type=AnalysisType.AI,
            pain_points=tuple(grounded_pains),
            opportunities=tuple(grounded_opportunities),
            recommended_solution=solution,
            recommended_package=choice.name,
            package_price_usd=choice.price_usd,
            estimated_monthly_value_usd=choice.monthly_value_usd,
            confidence=confidence,
            reasoning=(
                f"AI analysis grounded {grounded_count} of {claimed_count} claims "
                f"against {len(context.signals)} recorded signals"
            ),
            ungrounded_claims=tuple(ungrounded),
            created_at=utc_now(),
        )

    @staticmethod
    def _evidence_prompt(context: AnalysisContext) -> str:
        lines = [
            f"Business: {context.business.name}",
            f"Category: {context.business.category or 'unknown'}",
            f"Location count: {len(context.locations)}",
            f"Score: {context.score.total} ({str(context.score.classification)})",
            "Evidence (signal key, confidence, text):",
        ]
        for signal in context.signals:
            lines.append(
                f"- {signal.key} [{str(signal.confidence)}]: {signal.evidence}"
            )
        return "\n".join(lines)


__all__ = ["AIAnalyzer"]
