from __future__ import annotations

from app.dashboard import __main__ as dashboard_main


def test_parse_args_defaults():
    args = dashboard_main._parse_args([])
    assert args.host is None
    assert args.port is None
    assert args.any_bind is False
    assert args.verbose == 0


def test_parse_args_overrides():
    args = dashboard_main._parse_args(["--host", "0.0.0.0", "--port", "9100", "--any-bind", "-v"])
    assert args.host == "0.0.0.0"
    assert args.port == 9100
    assert args.any_bind is True
    assert args.verbose == 1


def test_build_settings_applies_overrides(monkeypatch, tmp_path):
    monkeypatch.setenv("LEAD_AGENT_DASHBOARD_JOBS_DB", str(tmp_path / "jobs.db"))
    args = dashboard_main._parse_args(["--host", "127.0.0.1", "--port", "9999"])
    engine, dashboard = dashboard_main.build_settings(args)
    assert dashboard.host == "127.0.0.1"
    assert dashboard.port == 9999
    assert dashboard.jobs_db_path == str(tmp_path / "jobs.db")
    assert engine.db_path


def test_main_refuses_unsafe_bind(monkeypatch, tmp_path):
    monkeypatch.setenv("LEAD_AGENT_DASHBOARD_HOST", "0.0.0.0")
    monkeypatch.setenv("LEAD_AGENT_DASHBOARD_JOBS_DB", str(tmp_path / "jobs.db"))
    assert dashboard_main.main([]) == 2


class _FakeServer:
    """Stands in for DashboardHTTPServer so main()'s control flow can be tested."""

    last: _FakeServer | None = None

    def __init__(self, address, app):  # noqa: ANN001
        self.address = address
        self.app = app
        self.shutdown_called = False
        self.closed = False
        _FakeServer.last = self

    def serve_forever(self) -> None:
        raise KeyboardInterrupt

    def shutdown(self) -> None:
        self.shutdown_called = True

    def server_close(self) -> None:
        self.closed = True


def test_main_runs_and_shuts_down(monkeypatch, tmp_path):
    monkeypatch.setenv("LEAD_AGENT_DASHBOARD_HOST", "127.0.0.1")
    monkeypatch.setenv("LEAD_AGENT_DASHBOARD_JOBS_DB", str(tmp_path / "jobs.db"))
    monkeypatch.setenv("LEAD_AGENT_DB_PATH", str(tmp_path / "engine.db"))
    monkeypatch.setenv("LEAD_AGENT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LEAD_AGENT_EXPORT_DIR", str(tmp_path / "exports"))

    monkeypatch.setattr(dashboard_main, "DashboardHTTPServer", _FakeServer)
    assert dashboard_main.main([]) == 0
    assert _FakeServer.last is not None
    assert _FakeServer.last.shutdown_called is True
    assert _FakeServer.last.closed is True
