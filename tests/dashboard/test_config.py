from __future__ import annotations

import pytest

from app.dashboard.config import ANY_BIND_HOSTS, DashboardSettings
from app.dashboard.security import BindGuardError, check_bind


def test_defaults():
    settings = DashboardSettings()
    assert settings.host == "127.0.0.1"
    assert settings.port == 8765
    assert settings.password == ""
    assert settings.wal is True


def test_from_env_reads_all_knobs():
    env = {
        "LEAD_AGENT_DASHBOARD_HOST": "192.168.1.10",
        "LEAD_AGENT_DASHBOARD_PORT": "9000",
        "LEAD_AGENT_DASHBOARD_PASSWORD": "s3cret",
        "LEAD_AGENT_DASHBOARD_ALLOW_ANY_BIND": "true",
        "LEAD_AGENT_DASHBOARD_SESSION_TTL_SECONDS": "120",
        "LEAD_AGENT_DASHBOARD_SECURE_COOKIES": "yes",
        "LEAD_AGENT_DASHBOARD_JOBS_DB": "other/jobs.db",
        "LEAD_AGENT_DASHBOARD_MAX_WORKERS": "4",
        "LEAD_AGENT_DASHBOARD_LOGIN_MAX_ATTEMPTS": "3",
        "LEAD_AGENT_DASHBOARD_LOGIN_WINDOW_SECONDS": "60",
        "LEAD_AGENT_DASHBOARD_API_RATE_LIMIT": "50",
        "LEAD_AGENT_DASHBOARD_API_RATE_WINDOW_SECONDS": "30",
        "LEAD_AGENT_DASHBOARD_WAL": "false",
    }
    settings = DashboardSettings.from_env(env)
    assert settings.host == "192.168.1.10"
    assert settings.port == 9000
    assert settings.password == "s3cret"
    assert settings.allow_any_bind is True
    assert settings.session_ttl_seconds == 120
    assert settings.secure_cookies is True
    assert settings.jobs_db_path == "other/jobs.db"
    assert settings.max_workers == 4
    assert settings.login_max_attempts == 3
    assert settings.api_rate_window_seconds == 30
    assert settings.wal is False


def test_from_env_invalid_int_falls_back():
    settings = DashboardSettings.from_env({"LEAD_AGENT_DASHBOARD_PORT": "not-a-number"})
    assert settings.port == 8765


def test_from_env_blank_treated_as_default():
    settings = DashboardSettings.from_env({"LEAD_AGENT_DASHBOARD_PASSWORD": ""})
    assert settings.password == ""


def test_max_workers_floor():
    settings = DashboardSettings.from_env({"LEAD_AGENT_DASHBOARD_MAX_WORKERS": "0"})
    assert settings.max_workers == 1


def test_any_bind_hosts_membership():
    assert "0.0.0.0" in ANY_BIND_HOSTS
    assert "127.0.0.1" not in ANY_BIND_HOSTS


def test_check_bind_loopback_ok_without_password():
    check_bind("127.0.0.1", "", False)
    check_bind("localhost", "", False)


def test_check_bind_non_loopback_requires_password():
    with pytest.raises(BindGuardError):
        check_bind("192.168.1.10", "", False)


def test_check_bind_non_loopback_with_password_ok():
    check_bind("192.168.1.10", "pw", False)


def test_check_bind_any_bind_requires_flag():
    with pytest.raises(BindGuardError):
        check_bind("0.0.0.0", "pw", False)


def test_check_bind_any_bind_requires_password():
    with pytest.raises(BindGuardError):
        check_bind("0.0.0.0", "", True)


def test_check_bind_any_bind_ok():
    check_bind("0.0.0.0", "pw", True)
