from __future__ import annotations

import re
from pathlib import Path

from app.config.defaults import load_categories, load_packages, load_scoring
from app.config.settings import Settings, load_dotenv

EXPECTED_TABLES = {
    "businesses",
    "locations",
    "sources",
    "signals",
    "lead_scores",
    "opportunities",
    "research_outcomes",
}


def test_settings_defaults() -> None:
    settings = Settings.from_env(env={})
    assert settings.db_path == "data/lead_agent.db"
    assert settings.discovery_provider == "overpass"
    assert settings.ai_enabled is False
    assert settings.respect_robots is True
    assert settings.max_pages_per_site == 5
    assert settings.request_delay_seconds >= 0


def test_settings_default_user_agent_identifies_project_without_placeholder() -> None:
    settings = Settings.from_env(env={})
    ua = settings.user_agent.lower()
    assert "lead-agent" in ua
    assert "you@example.com" not in ua


def test_settings_env_overrides() -> None:
    settings = Settings.from_env(
        env={
            "LEAD_AGENT_DB_PATH": "custom/my.db",
            "LEAD_AGENT_AI_ENABLED": "true",
            "LEAD_AGENT_MAX_PAGES_PER_SITE": "3",
            "LEAD_AGENT_REQUEST_DELAY_SECONDS": "2.5",
        }
    )
    assert settings.db_path == "custom/my.db"
    assert settings.ai_enabled is True
    assert settings.max_pages_per_site == 3
    assert settings.request_delay_seconds == 2.5


def test_settings_read_ai_endpoint_env() -> None:
    settings = Settings.from_env(
        env={
            "LEAD_AGENT_AI_BASE_URL": "http://localhost:11434/v1",
            "LEAD_AGENT_AI_TIMEOUT": "240",
            "LEAD_AGENT_AI_MODEL": "qwen3:4b",
        }
    )
    assert settings.ai_base_url == "http://localhost:11434/v1"
    assert settings.ai_timeout == 240
    assert settings.ai_model == "qwen3:4b"


def test_settings_ai_timeout_defaults_to_generous_value() -> None:
    settings = Settings.from_env(env={})
    assert settings.ai_timeout >= 60


def test_settings_ai_defaults_are_bounded() -> None:
    settings = Settings.from_env(env={})
    assert settings.ai_timeout == 600
    assert settings.ai_max_tokens == 1024
    assert settings.ai_max_calls == 10


def test_settings_ai_defaults_to_local_ollama() -> None:
    settings = Settings.from_env(env={})
    assert settings.ai_base_url.startswith("http://localhost:11434")
    assert "openai.com" not in settings.ai_base_url
    assert settings.ai_model == "ibm/granite4.2:8b"
    assert settings.ai_small_model


def test_settings_read_ai_small_model_env() -> None:
    settings = Settings.from_env(env={"LEAD_AGENT_AI_SMALL_MODEL": "llama3.2:3b"})
    assert settings.ai_small_model == "llama3.2:3b"


def test_settings_response_size_cap_defaults() -> None:
    settings = Settings.from_env(env={})
    assert settings.max_response_bytes > 0


def test_settings_read_response_size_cap_env() -> None:
    settings = Settings.from_env(env={"LEAD_AGENT_MAX_RESPONSE_BYTES": "12345"})
    assert settings.max_response_bytes == 12345


def test_settings_read_ai_cache_env() -> None:
    settings = Settings.from_env(env={"LEAD_AGENT_AI_CACHE_ENABLED": "true"})
    assert settings.ai_cache_enabled is True


def test_settings_ai_cache_disabled_by_default() -> None:
    settings = Settings.from_env(env={})
    assert settings.ai_cache_enabled is False


def test_ai_flag_missing_or_malformed_fails_closed() -> None:
    for env in (
        {},
        {"LEAD_AGENT_AI_ENABLED": ""},
        {"LEAD_AGENT_AI_ENABLED": "maybe"},
        {"LEAD_AGENT_AI_ENABLED": "2"},
        {"LEAD_AGENT_AI_ENABLED": "tru"},
    ):
        assert Settings.from_env(env=env).ai_enabled is False


def test_ai_flag_accepts_only_explicit_truthy_values() -> None:
    for raw in ("1", "true", "TRUE", "yes", "on"):
        assert Settings.from_env(
            env={"LEAD_AGENT_AI_ENABLED": raw}
        ).ai_enabled is True


def test_env_example_keeps_ai_off_by_default() -> None:
    root = Path(__file__).resolve().parents[1]
    text = (root / ".env.example").read_text(encoding="utf-8")
    match = re.search(r"^LEAD_AGENT_AI_ENABLED=(.*)$", text, re.MULTILINE)
    assert match is not None
    assert match.group(1).strip().lower() == "false"


def test_env_example_does_not_advertise_cloud_ai_vendors() -> None:
    """The example config must match the local/free-only AI invariant."""
    root = Path(__file__).resolve().parents[1]
    text = (root / ".env.example").read_text(encoding="utf-8").lower()
    for vendor in ("openai.com", "openrouter", "anthropic", "paid inference"):
        assert vendor not in text
    assert "local" in text


def test_load_dotenv_does_not_override_existing(tmp_path: Path) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text("LEAD_AGENT_DB_PATH=from_file.db\n", encoding="utf-8")
    environ = {"LEAD_AGENT_DB_PATH": "from_process.db"}
    load_dotenv(dotenv, environ)
    assert environ["LEAD_AGENT_DB_PATH"] == "from_process.db"
    load_dotenv(tmp_path / "missing.env", environ)
    assert environ["LEAD_AGENT_DB_PATH"] == "from_process.db"


def test_load_dotenv_sets_missing(tmp_path: Path) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text(
        "LEAD_AGENT_AI_ENABLED=true\n# comment\nLEAD_AGENT_USER_AGENT='UA 1.0'\n",
        encoding="utf-8",
    )
    environ: dict[str, str] = {}
    load_dotenv(dotenv, environ)
    assert environ["LEAD_AGENT_AI_ENABLED"] == "true"
    assert environ["LEAD_AGENT_USER_AGENT"] == "UA 1.0"
    assert "#" not in environ.get("LEAD_AGENT_USER_AGENT", "")


def test_default_packages_config() -> None:
    config = load_packages()
    packages = {p["id"]: p for p in config["packages"]}
    assert packages["basic"]["price_usd"] == 500
    assert packages["multi_location"]["price_usd"] == 1000
    assert packages["enterprise"]["price_usd"] == 1200
    assert "value_estimates" in config


def test_default_scoring_bands() -> None:
    config = load_scoring()
    bands = {b["classification"]: (b["min"], b["max"]) for b in config["bands"]}
    assert bands["HOT"] == (80, 100)
    assert bands["WARM"] == (65, 79)
    assert bands["POSSIBLE"] == (50, 64)
    assert bands["LOW PRIORITY"] == (0, 49)
    assert config["component_max"] == 25
    assert config["confidence_multipliers"]["INFERRED"] == 0.5


def test_default_categories_config() -> None:
    config = load_categories()
    assert "exact" in config["target_categories"]
    assert "med spa" in config["target_categories"]["exact"]
    assert "osm_tags" in config
    assert config["supported_countries"] == ["US", "UK"]


def test_default_categories_include_aliases() -> None:
    config = load_categories()
    aliases = config.get("category_aliases", {})
    assert aliases.get("medspa") == "med spa"
    assert aliases.get("barber shop") == "barbershop"


def test_normalize_category_maps_aliases() -> None:
    from app.config.defaults import normalize_category

    assert normalize_category("MedSpa") == "med spa"
    assert normalize_category("medical spa") == "med spa"
    assert normalize_category("Barber Shop") == "barbershop"


def test_normalize_category_canonical_and_passthrough() -> None:
    from app.config.defaults import normalize_category

    assert normalize_category("  Beauty Salon ") == "beauty salon"
    assert normalize_category("coffee shop") == "coffee shop"
    assert normalize_category("") == ""


def test_config_file_override(tmp_path: Path) -> None:
    override = tmp_path / "packages.json"
    override.write_text(
        '{"packages": [{"id": "basic", "name": "Basic", "price_usd": 42,'
        ' "priority": 1, "requirements": {}}], "value_estimates": {}}',
        encoding="utf-8",
    )
    config = load_packages(override)
    assert config["packages"][0]["price_usd"] == 42


def test_expected_tables_listed() -> None:
    assert EXPECTED_TABLES == {
        "businesses",
        "locations",
        "sources",
        "signals",
        "lead_scores",
        "opportunities",
        "research_outcomes",
    }
