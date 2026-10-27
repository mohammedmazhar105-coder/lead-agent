"""Environment-based application settings.

Secrets and machine-specific paths live in ``.env`` (never committed); this
module only reads configuration, it never hard-codes credentials.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, MutableMapping
from dataclasses import dataclass
from pathlib import Path

_TRUE = {"1", "true", "yes", "on"}


def load_dotenv(path: str | Path, environ: MutableMapping[str, str] | None = None) -> None:
    """Load KEY=VALUE pairs from a .env file without overriding existing vars."""
    target = environ if environ is not None else os.environ
    file_path = Path(path)
    if not file_path.is_file():
        return
    for raw_line in file_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key and key not in target:
            target[key] = value


def _get_bool(env: Mapping, key: str, default: bool) -> bool:
    raw = env.get(key)
    if raw is None or raw == "":
        return default
    return str(raw).strip().lower() in _TRUE


def _get_int(env: Mapping, key: str, default: int) -> int:
    raw = env.get(key)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _get_float(env: Mapping, key: str, default: float) -> float:
    raw = env.get(key)
    if raw is None or raw == "":
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _get_str(env: Mapping, key: str, default: str) -> str:
    raw = env.get(key)
    return default if raw is None or raw == "" else str(raw)


@dataclass(frozen=True)
class Settings:
    """Runtime configuration for Lead Agent (all values configurable)."""

    db_path: str = "data/lead_agent.db"
    cache_dir: str = "data/cache"
    export_dir: str = "data/exports"

    discovery_provider: str = "overpass"
    fixture_file: str = ""
    user_agent: str = "lead-agent/0.1 (OSM discovery for local businesses)"
    request_delay_seconds: float = 1.0

    http_timeout: int = 15
    max_pages_per_site: int = 5
    respect_robots: bool = True
    cache_ttl_seconds: int = 604800
    # Hard cap on a single fetched response (bytes/chars). Oversized pages are
    # rejected instead of being loaded, so a hostile or broken server cannot
    # exhaust memory.
    max_response_bytes: int = 2_000_000

    # --- Contact discovery (decision-maker / public-source email lookup) ----
    # "website" researches only the business's own public pages (always the
    # primary, approved source). An optional external provider such as
    # "hunter" is disabled unless explicitly selected AND its API key is
    # configured; it is never silently used, and there is no paid fallback.
    contacts_provider: str = "website"
    # Secret for the optional external provider (env only; never logged).
    contacts_hunter_api_key: str = ""
    # Skip re-searching when a recent result exists (freshness policy).
    contacts_freshness_seconds: int = 604800
    # Opt-in: derive INFERRED addresses from an observed site pattern for
    # named people. Off by default: no address is ever fabricated silently.
    contacts_pattern_inference: bool = False

    scoring_file: str = ""
    packages_file: str = ""
    signal_rules_file: str = ""
    categories_file: str = ""

    ai_enabled: bool = False
    # Local-first: default to a local Ollama server (no API key, no cloud
    # fallback). Point ai_base_url at any OpenAI-compatible endpoint to change.
    ai_base_url: str = "http://localhost:11434/v1"
    ai_api_key: str = ""
    ai_model: str = "ibm/granite4.2:8b"
    # Smaller local model for faster/lower-resource runs (e.g. `analyze --small`).
    ai_small_model: str = "llama3.2:3b"
    ai_max_tokens: int = 1024
    ai_max_calls: int = 10
    # AI generation is not a quick HTTP fetch: local models can take minutes,
    # so AI requests get their own generous timeout instead of http_timeout.
    ai_timeout: int = 600
    # Reuse prior AI responses keyed by evidence hash (opt-in, off by default).
    ai_cache_enabled: bool = False

    # --- Outreach / email drafting (draft-first, sending off by default) -----
    # Sending real email is hard-disabled unless this is explicitly true AND a
    # campaign has been approved. Drafting and review work regardless.
    outreach_file: str = ""
    outreach_sending_enabled: bool = False
    # Require a recorded, reviewable permission (consent) record before a
    # marketing draft may be sent. Fails closed: default on.
    outreach_require_permission: bool = True
    # "fake" records sends without any network I/O; "smtp" performs real sends.
    outreach_provider: str = "fake"
    # Hard cap on real sends per campaign per calendar day (local date).
    outreach_daily_limit: int = 50
    # Optional cap per campaign per clock hour (0 disables the hourly cap).
    outreach_hourly_limit: int = 0
    # Time-zone-aware quiet hours. Both are local hours (0-23) in
    # ``outreach_timezone``. Quiet hours are disabled when start == end or when
    # either is outside 0-23; sending is refused entirely while they are active.
    outreach_quiet_hours_start: int = -1
    outreach_quiet_hours_end: int = -1
    outreach_timezone: str = "UTC"
    # Provider-aware pacing: minimum seconds between two real sends in one run.
    outreach_min_send_interval_seconds: float = 0.0
    # Bounded retries for transient (retryable) send failures, with exponential
    # backoff. Retries only ever follow a FAILED attempt, so they cannot double
    # send.
    outreach_send_max_retries: int = 2
    outreach_retry_backoff_seconds: float = 1.0
    outreach_sender_name: str = ""
    outreach_sender_email: str = ""
    outreach_reply_to: str = ""
    # CAN-SPAM style physical postal address; required to send when enforced.
    outreach_physical_address: str = ""
    # Base URL that unsubscribe links point at (a per-recipient signed token is
    # appended). Must be a public **https** address; empty (or non-HTTPS, or
    # loopback) blocks marketing sends, because the token is a bearer capability
    # and must never travel over plaintext.
    outreach_unsubscribe_base_url: str = ""
    # Secret used to sign unsubscribe tokens (HMAC-SHA256). Empty disables the
    # opt-out link, so marketing sends stay blocked until a real secret and
    # public endpoint are configured. Never commit or log this value.
    outreach_unsubscribe_secret: str = ""
    # How long a signed unsubscribe link stays valid, in days. Generous by
    # default so a recipient can always opt out of an older message.
    outreach_unsubscribe_token_ttl_days: int = 180
    outreach_smtp_host: str = ""
    outreach_smtp_port: int = 587
    outreach_smtp_username: str = ""
    outreach_smtp_password: str = ""
    outreach_smtp_use_tls: bool = True

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, dotenv_path: str = ".env") -> Settings:
        """Build settings from a mapping. ``env=None`` loads ``.env`` then os.environ."""
        if env is None:
            load_dotenv(dotenv_path)
            env = dict(os.environ)
        return cls(
            db_path=_get_str(env, "LEAD_AGENT_DB_PATH", "data/lead_agent.db"),
            cache_dir=_get_str(env, "LEAD_AGENT_CACHE_DIR", "data/cache"),
            export_dir=_get_str(env, "LEAD_AGENT_EXPORT_DIR", "data/exports"),
            discovery_provider=_get_str(env, "LEAD_AGENT_DISCOVERY_PROVIDER", "overpass"),
            fixture_file=_get_str(env, "LEAD_AGENT_FIXTURE_FILE", ""),
            user_agent=_get_str(
                env,
                "LEAD_AGENT_USER_AGENT",
                "lead-agent/0.1 (OSM discovery for local businesses)",
            ),
            request_delay_seconds=_get_float(env, "LEAD_AGENT_REQUEST_DELAY_SECONDS", 1.0),
            http_timeout=_get_int(env, "LEAD_AGENT_HTTP_TIMEOUT", 15),
            max_pages_per_site=_get_int(env, "LEAD_AGENT_MAX_PAGES_PER_SITE", 5),
            respect_robots=_get_bool(env, "LEAD_AGENT_RESPECT_ROBOTS", True),
            cache_ttl_seconds=_get_int(env, "LEAD_AGENT_CACHE_TTL_SECONDS", 604800),
            max_response_bytes=_get_int(
                env, "LEAD_AGENT_MAX_RESPONSE_BYTES", 2_000_000
            ),
            contacts_provider=_get_str(
                env, "LEAD_AGENT_CONTACTS_PROVIDER", "website"
            ),
            contacts_hunter_api_key=_get_str(
                env, "LEAD_AGENT_CONTACTS_HUNTER_API_KEY", ""
            ),
            contacts_freshness_seconds=_get_int(
                env, "LEAD_AGENT_CONTACTS_FRESHNESS_SECONDS", 604800
            ),
            contacts_pattern_inference=_get_bool(
                env, "LEAD_AGENT_CONTACTS_PATTERN_INFERENCE", False
            ),
            scoring_file=_get_str(env, "LEAD_AGENT_SCORING_FILE", ""),
            packages_file=_get_str(env, "LEAD_AGENT_PACKAGES_FILE", ""),
            signal_rules_file=_get_str(env, "LEAD_AGENT_SIGNAL_RULES_FILE", ""),
            categories_file=_get_str(env, "LEAD_AGENT_CATEGORIES_FILE", ""),
            ai_enabled=_get_bool(env, "LEAD_AGENT_AI_ENABLED", False),
            ai_base_url=_get_str(
                env, "LEAD_AGENT_AI_BASE_URL", "http://localhost:11434/v1"
            ),
            ai_api_key=_get_str(env, "LEAD_AGENT_AI_API_KEY", ""),
            ai_model=_get_str(env, "LEAD_AGENT_AI_MODEL", "ibm/granite4.2:8b"),
            ai_small_model=_get_str(
                env, "LEAD_AGENT_AI_SMALL_MODEL", "llama3.2:3b"
            ),
            ai_max_tokens=_get_int(env, "LEAD_AGENT_AI_MAX_TOKENS", 1024),
            ai_max_calls=_get_int(env, "LEAD_AGENT_AI_MAX_CALLS", 10),
            ai_timeout=_get_int(env, "LEAD_AGENT_AI_TIMEOUT", 600),
            ai_cache_enabled=_get_bool(env, "LEAD_AGENT_AI_CACHE_ENABLED", False),
            outreach_file=_get_str(env, "LEAD_AGENT_OUTREACH_FILE", ""),
            outreach_sending_enabled=_get_bool(
                env, "LEAD_AGENT_OUTREACH_SENDING_ENABLED", False
            ),
            outreach_require_permission=_get_bool(
                env, "LEAD_AGENT_OUTREACH_REQUIRE_PERMISSION", True
            ),
            outreach_provider=_get_str(env, "LEAD_AGENT_OUTREACH_PROVIDER", "fake"),
            outreach_daily_limit=_get_int(
                env, "LEAD_AGENT_OUTREACH_DAILY_LIMIT", 50
            ),
            outreach_hourly_limit=_get_int(
                env, "LEAD_AGENT_OUTREACH_HOURLY_LIMIT", 0
            ),
            outreach_quiet_hours_start=_get_int(
                env, "LEAD_AGENT_OUTREACH_QUIET_HOURS_START", -1
            ),
            outreach_quiet_hours_end=_get_int(
                env, "LEAD_AGENT_OUTREACH_QUIET_HOURS_END", -1
            ),
            outreach_timezone=_get_str(env, "LEAD_AGENT_OUTREACH_TIMEZONE", "UTC"),
            outreach_min_send_interval_seconds=_get_float(
                env, "LEAD_AGENT_OUTREACH_MIN_SEND_INTERVAL_SECONDS", 0.0
            ),
            outreach_send_max_retries=_get_int(
                env, "LEAD_AGENT_OUTREACH_SEND_MAX_RETRIES", 2
            ),
            outreach_retry_backoff_seconds=_get_float(
                env, "LEAD_AGENT_OUTREACH_RETRY_BACKOFF_SECONDS", 1.0
            ),
            outreach_sender_name=_get_str(
                env, "LEAD_AGENT_OUTREACH_SENDER_NAME", ""
            ),
            outreach_sender_email=_get_str(
                env, "LEAD_AGENT_OUTREACH_SENDER_EMAIL", ""
            ),
            outreach_reply_to=_get_str(env, "LEAD_AGENT_OUTREACH_REPLY_TO", ""),
            outreach_physical_address=_get_str(
                env, "LEAD_AGENT_OUTREACH_PHYSICAL_ADDRESS", ""
            ),
            outreach_unsubscribe_base_url=_get_str(
                env, "LEAD_AGENT_OUTREACH_UNSUBSCRIBE_BASE_URL", ""
            ),
            outreach_unsubscribe_secret=_get_str(
                env, "LEAD_AGENT_OUTREACH_UNSUBSCRIBE_SECRET", ""
            ),
            outreach_unsubscribe_token_ttl_days=_get_int(
                env, "LEAD_AGENT_OUTREACH_UNSUBSCRIBE_TOKEN_TTL_DAYS", 180
            ),
            outreach_smtp_host=_get_str(env, "LEAD_AGENT_OUTREACH_SMTP_HOST", ""),
            outreach_smtp_port=_get_int(env, "LEAD_AGENT_OUTREACH_SMTP_PORT", 587),
            outreach_smtp_username=_get_str(
                env, "LEAD_AGENT_OUTREACH_SMTP_USERNAME", ""
            ),
            outreach_smtp_password=_get_str(
                env, "LEAD_AGENT_OUTREACH_SMTP_PASSWORD", ""
            ),
            outreach_smtp_use_tls=_get_bool(
                env, "LEAD_AGENT_OUTREACH_SMTP_USE_TLS", True
            ),
        )


__all__ = ["Settings", "load_dotenv"]
