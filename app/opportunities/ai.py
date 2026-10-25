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
from app.opportunities.grounding import validate_claims
from app.opportunities.packages import select_package
from app.opportunities.rules import AnalysisContext

logger = get_logger(__name__)

_SYSTEM_PROMPT = (
    "You are a B2B automation consultant. Analyze a lead using ONLY the "
    "provided evidence. Every pain_point and every opportunity MUST end with "
    "exactly one citation in parentheses containing a signal key copied "
    "verbatim from the 'Allowed signal keys' list. Never invent facts, tools, "
    "numbers, events or signal keys; a claim whose citation is missing or not "
    "in the allowed list is discarded.\n"
    "\n"
    "Worked example:\n"
    "Allowed signal keys: call_to_book\n"
    "Evidence:\n"
    "- call_to_book [VERIFIED]: Please call us to book an appointment\n"
    'Output: {"pain_points": ["Customers must phone in to book, adding '
    'friction (call_to_book)"], "opportunities": ["Add online booking to '
    'capture after-hours demand (call_to_book)"], "recommended_solution": '
    '"Automate booking with an online scheduler (call_to_book)"}\n'
    "\n"
    'Respond with JSON only, matching this shape: {"pain_points": '
    '["... (signal_key)"], "opportunities": ["... (signal_key)"], '
    '"recommended_solution": "... (signal_key)"}'
)

_FENCE_RE = re.compile(r"```[a-zA-Z0-9_-]*\s*\n?(.*?)\n?```", re.DOTALL)

_JSON_DECODER = json.JSONDecoder()

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}

# At most one retry for unusable output (empty content or malformed JSON).
# Timeouts and HTTP errors are never retried: they are configuration or
# resource problems that a second identical call would not fix.
_MAX_ATTEMPTS = 2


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


def _loads_json_object(text: str) -> dict[str, Any] | None:
    """Return the dict when ``text`` is exactly one JSON object, else None."""
    if not text:
        return None
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _scan_json_object(text: str) -> dict[str, Any] | None:
    """Return the first balanced JSON object embedded anywhere in ``text``."""
    index = text.find("{")
    while index != -1:
        try:
            parsed, _ = _JSON_DECODER.raw_decode(text[index:])
        except ValueError:
            index = text.find("{", index + 1)
            continue
        if isinstance(parsed, dict):
            return parsed
        index = text.find("{", index + 1)
    return None


def _parse_ai_json(content: object) -> dict[str, Any]:
    """Parse model output as JSON, tolerating markdown fences and extra prose.

    Local models may wrap the object in a ```json fence and surround it with
    explanatory text, so we try the fenced block, then the whole response, then
    the first balanced JSON object embedded anywhere in the text. Non-object or
    unparseable output raises a controlled :class:`ValueError`.
    """
    if not isinstance(content, str):
        raise ValueError("AI response was not valid JSON: missing content")
    text = content.strip()

    match = _FENCE_RE.search(text)
    if match:
        fenced = _loads_json_object(match.group(1).strip())
        if fenced is not None:
            return fenced

    whole = _loads_json_object(text)
    if whole is not None:
        return whole

    scanned = _scan_json_object(text)
    if scanned is not None:
        return scanned

    detail = "no JSON object found"
    if text:
        try:
            json.loads(text)
        except ValueError as exc:
            detail = str(exc)
    raise ValueError(f"AI response was not valid JSON: {detail}")


def _cache_path(settings: Settings, prompt: str) -> Path | None:
    """Cache file for this prompt, or None when caching is disabled."""
    if not settings.ai_cache_enabled:
        return None
    digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    return Path(settings.cache_dir) / "ai" / f"{digest}.json"


def _cache_read(path: Path) -> str | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    content = data.get("content")
    return content if isinstance(content, str) else None


def _cache_write(path: Path, content: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"content": content, "created_at": utc_now()}),
            encoding="utf-8",
        )
    except OSError as exc:
        logger.warning("ai.cache_write_failed path=%s error=%s", path, exc)


def fetch_ai_json(
    settings: Settings,
    *,
    system_prompt: str,
    user_prompt: str,
    temperature: float = 0,
    model: str = "",
    session: Any = None,
    budget: AiCallBudget | None = None,
) -> dict[str, Any]:
    """Request exactly one JSON object from the configured endpoint.

    This is the shared AI transport. It centralises the behaviour every AI
    caller must share:

    * the local-endpoint rules (no API key for Ollama/LM Studio, and
      ``reasoning_effort: "none"`` only for local servers, which reject
      unknown fields);
    * the optional response cache (off by default);
    * the hard per-run call budget;
    * a single retry for *unusable output* only. Timeouts and non-200
      responses are never retried: a second identical call would not fix a
      configuration or resource problem.

    Transport errors, HTTP errors and unusable output raise a controlled
    :class:`ValueError`; a partially-parsed object is never returned.
    """
    if not settings.ai_enabled:
        raise ValueError("AI is not enabled (set LEAD_AGENT_AI_ENABLED=true)")
    if not settings.ai_api_key and not _is_local_endpoint(settings.ai_base_url):
        raise ValueError("AI requires an API key (LEAD_AGENT_AI_API_KEY)")

    if session is None:
        import requests

        session = requests.Session()

    payload: dict[str, Any] = {
        "model": model or settings.ai_model,
        "temperature": temperature,
        "max_tokens": settings.ai_max_tokens,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    # Local OpenAI-compatible servers (Ollama) can disable the reasoning trace
    # of thinking models; without this, qwen3-class models exhaust max_tokens
    # on reasoning and return HTTP 200 with empty content. Cloud endpoints
    # reject unknown reasoning fields, so gate on local.
    if _is_local_endpoint(settings.ai_base_url):
        payload["reasoning_effort"] = "none"
    headers = {"Content-Type": "application/json"}
    if settings.ai_api_key:
        headers["Authorization"] = f"Bearer {settings.ai_api_key}"

    cache_path = _cache_path(settings, user_prompt)
    content: str | None = None
    if cache_path is not None:
        content = _cache_read(cache_path)
    fetched = content is None
    parsed: dict[str, Any] | None = None
    if not fetched:
        assert content is not None
        parsed = _parse_ai_json(content)
    else:
        attempts = 0
        while True:
            if budget is not None:
                budget.consume()
            try:
                response = session.post(
                    f"{settings.ai_base_url.rstrip('/')}/chat/completions",
                    json=payload,
                    headers=headers,
                    timeout=settings.ai_timeout,
                )
            except Exception as exc:  # noqa: BLE001 - surface as a clean domain error
                raise ValueError(f"AI request failed: {exc}") from exc
            if response.status_code != 200:
                raise ValueError(f"AI request failed with status {response.status_code}")

            attempts += 1
            reason = ""
            try:
                data = response.json()
                content = data["choices"][0]["message"]["content"]
            except (ValueError, KeyError, IndexError, TypeError) as exc:
                content = ""
                reason = f"malformed response envelope ({exc})"
            if not reason:
                if not isinstance(content, str) or not content.strip():
                    reason = "empty content (HTTP 200 but no usable output)"
                else:
                    try:
                        parsed = _parse_ai_json(content)
                    except ValueError as exc:
                        reason = str(exc)
                        parsed = None
            if parsed is not None:
                break
            if attempts >= _MAX_ATTEMPTS:
                raise ValueError(f"AI request failed after {attempts} attempt(s): {reason}")
            logger.warning(
                "ai.unusable_output attempt=%s/%s reason=%s retrying",
                attempts,
                _MAX_ATTEMPTS,
                reason,
            )
    if fetched and cache_path is not None and isinstance(content, str):
        _cache_write(cache_path, content)
    assert parsed is not None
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
        # The shared transport owns the request, the optional cache, the call
        # budget and the single retry for unusable output.
        parsed = fetch_ai_json(
            settings,
            system_prompt=_SYSTEM_PROMPT,
            user_prompt=prompt,
            temperature=0,
            session=self.session,
            budget=budget,
        )

        raw_pains = parsed.get("pain_points", [])
        raw_opportunities = parsed.get("opportunities", [])
        raw_solution = parsed.get("recommended_solution", "")
        if not isinstance(raw_pains, list) or not isinstance(raw_opportunities, list):
            raise ValueError("AI response was not valid JSON: unexpected field types")
        if not isinstance(raw_solution, str):
            raise ValueError("AI response was not valid JSON: unexpected field types")

        grounded_pains, ungrounded = validate_claims(
            [str(p) for p in raw_pains], signals=context.signals
        )
        grounded_opportunities, ungrounded_opps = validate_claims(
            [str(o) for o in raw_opportunities], signals=context.signals
        )
        ungrounded.extend(ungrounded_opps)
        grounded_solution, ungrounded_solution = validate_claims(
            [raw_solution] if raw_solution else [], signals=context.signals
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
        keys = [signal.key for signal in context.signals]
        allowed = ", ".join(keys) if keys else "(none - return empty lists)"
        lines = [
            f"Business: {context.business.name}",
            f"Category: {context.business.category or 'unknown'}",
            f"Location count: {len(context.locations)}",
            f"Score: {context.score.total} ({str(context.score.classification)})",
            f"Allowed signal keys (cite exactly one per claim, copied verbatim): {allowed}",
            "Every pain_point and every opportunity must end with (signal_key).",
            "Evidence (signal key, confidence, text):",
        ]
        for signal in context.signals:
            lines.append(
                f"- {signal.key} [{str(signal.confidence)}]: {signal.evidence}"
            )
        return "\n".join(lines)


# Public aliases so other modules (e.g. the outreach drafter and the sales
# drafter) can reuse the same tolerant JSON parsing, local-endpoint detection
# and HTTP transport without duplicating the logic or importing private names.
parse_ai_json = _parse_ai_json
is_local_endpoint = _is_local_endpoint

__all__ = [
    "AIAnalyzer",
    "AiCallBudget",
    "fetch_ai_json",
    "is_local_endpoint",
    "parse_ai_json",
]
