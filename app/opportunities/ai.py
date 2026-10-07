"""Optional AI analysis over an OpenAI-compatible endpoint.

Disabled by default. Claims are never trusted as-is: every returned claim is
grounded against recorded signals and evidence, ungrounded claims are moved to
``ungrounded_claims``, and AI output is capped at INFERRED confidence.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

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

_FENCE_RE = re.compile(r"\A```[a-zA-Z0-9_-]*\s*\n?(.*?)\n?```\s*\Z", re.DOTALL)

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}

# Reasoning models (e.g. Ollama qwen3) spend output tokens on a reasoning
# trace before the final answer; the default cap can be exhausted before any
# content is produced. This floor guarantees the retry has room for both.
_MIN_RETRY_MAX_TOKENS = 4096

# The expanded retry also requires more wall-clock time than normal requests;
# give it its own floor so local reasoning models can finish on slow hardware.
_MIN_RETRY_TIMEOUT = 1800


class AiCallBudget:
    """Hard cap on AI HTTP calls within a single CLI invocation."""

    def __init__(self, limit: int) -> None:
        self.limit = max(0, limit)
        self.used = 0

    @property
    def remaining(self) -> int:
        return max(0, self.limit - self.used)

    def consume(self) -> None:
        if self.used >= self.limit:
            raise ValueError(f"AI call budget exhausted ({self.limit} call(s) per run)")
        self.used += 1


def _is_local_endpoint(base_url: str) -> bool:
    """Local OpenAI-compatible servers (Ollama, LM Studio) need no API key."""
    try:
        host = urlparse(base_url).hostname or ""
    except ValueError:
        return False
    host = host.lower().rstrip(".")
    return host in _LOCAL_HOSTS or host.endswith(".local")


def _parse_ai_json(content: object) -> dict[str, Any]:
    """Parse model output as JSON, tolerating markdown code fences."""
    if not isinstance(content, str):
        raise ValueError("AI response was not valid JSON: missing content")
    text = content.strip()
    match = _FENCE_RE.match(text)
    if match:
        text = match.group(1).strip()
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"AI response was not valid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError("AI response was not valid JSON: unexpected field types")
    return parsed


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

    def analyze(
        self, context: AnalysisContext, *, budget: AiCallBudget | None = None
    ) -> Opportunity:
        settings = self.settings
        if not settings.ai_enabled:
            raise ValueError("AI analysis is not enabled (set LEAD_AGENT_AI_ENABLED=true)")
        if not settings.ai_api_key and not _is_local_endpoint(settings.ai_base_url):
            raise ValueError("AI analysis requires an API key (LEAD_AGENT_AI_API_KEY)")

        choice = select_package(context.score, len(context.locations), context.packages_config)
        prompt = self._evidence_prompt(context)
        payload = {
            "model": settings.ai_model,
            "temperature": 0,
            "max_tokens": settings.ai_max_tokens,
            "messages": [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
        }
        headers = {"Content-Type": "application/json"}
        if settings.ai_api_key:
            headers["Authorization"] = f"Bearer {settings.ai_api_key}"

        cache_path = self._cache_path(prompt)
        content: str | None = None
        if cache_path is not None:
            content = self._cache_read(cache_path)
        fetched = content is None
        if fetched:
            max_tokens = settings.ai_max_tokens
            timeout = settings.ai_timeout
            attempts = 0
            while True:
                if budget is not None:
                    budget.consume()
                try:
                    response = self.session.post(
                        f"{settings.ai_base_url.rstrip('/')}/chat/completions",
                        json={**payload, "max_tokens": max_tokens},
                        headers=headers,
                        timeout=timeout,
                    )
                except Exception as exc:  # noqa: BLE001 - surface as a clean domain error
                    raise ValueError(f"AI request failed: {exc}") from exc
                if response.status_code != 200:
                    raise ValueError(f"AI request failed with status {response.status_code}")

                try:
                    data = response.json()
                    content = data["choices"][0]["message"]["content"]
                    finish_reason = data["choices"][0].get("finish_reason")
                except (ValueError, KeyError, IndexError, TypeError) as exc:
                    raise ValueError(f"AI response was not valid JSON: {exc}") from exc
                attempts += 1
                if content and finish_reason != "length":
                    break
                # Reasoning models can spend the whole token budget on their
                # reasoning trace, leaving no output content. Retry once with
                # an expanded budget so the final answer fits.
                if attempts >= 2:
                    break
                max_tokens = max(settings.ai_max_tokens * 2, _MIN_RETRY_MAX_TOKENS)
                timeout = max(settings.ai_timeout, _MIN_RETRY_TIMEOUT)
        parsed = _parse_ai_json(content)
        if fetched and cache_path is not None:
            self._cache_write(cache_path, content or "")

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

    def _cache_path(self, prompt: str) -> Path | None:
        """Cache file for this evidence, or None when caching is disabled."""
        if not self.settings.ai_cache_enabled:
            return None
        digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
        return Path(self.settings.cache_dir) / "ai" / f"{digest}.json"

    @staticmethod
    def _cache_read(path: Path) -> str | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        content = data.get("content")
        return content if isinstance(content, str) else None

    @staticmethod
    def _cache_write(path: Path, content: str) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps({"content": content, "created_at": utc_now()}),
                encoding="utf-8",
            )
        except OSError as exc:
            logger.warning("ai.cache_write_failed path=%s error=%s", path, exc)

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


__all__ = ["AIAnalyzer", "AiCallBudget"]
