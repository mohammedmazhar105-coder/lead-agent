from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from app.dashboard.jobs import make_handlers
from app.dashboard.jobs import store as job_store_module
from app.dashboard.jobs.model import JobStatus
from app.dashboard.jobs.runner import JobContext, JobRunner
from app.dashboard.jobs.store import JobStore as DirectJobStore
from app.dashboard.jobs.store import _initialize

REPO_ROOT = Path(__file__).resolve().parents[2]


def _wait(app, job_id: str, timeout: float = 10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = app.job_store.get(job_id)
        if job is not None and job.status.terminal:
            return job
        time.sleep(0.02)
    raise AssertionError(f"job {job_id} did not finish: {app.job_store.get(job_id)}")


# --- JobStore --------------------------------------------------------------


def test_store_create_get_list_update(tmp_path):
    store = DirectJobStore(tmp_path / "jobs.db")
    try:
        job = store.create("id1", "score", {"scope": "all"})
        assert job.status is JobStatus.QUEUED
        assert store.get("id1") is not None
        assert store.get("missing") is None
        store.update("id1", status=JobStatus.RUNNING, done=3, total=5, message="hi")
        stored = store.get("id1")
        assert stored.done == 3
        assert stored.message == "hi"
        assert len(store.list()) == 1
    finally:
        store.close()


def test_store_update_result_and_cancel(tmp_path):
    store = DirectJobStore(tmp_path / "jobs.db")
    try:
        store.create("id2", "analyze")
        store.update("id2", result={"ok": True})
        assert store.get("id2").result == {"ok": True}
        assert store.request_cancel("id2") is True
        assert store.is_cancel_requested("id2") is True
        assert store.request_cancel("nope") is False
        assert store.delete("id2") is True
        assert store.delete("id2") is False
    finally:
        store.close()


def test_store_update_rejects_unknown_field(tmp_path):
    store = DirectJobStore(tmp_path / "jobs.db")
    try:
        store.create("id3", "score")
        with pytest.raises(ValueError):
            store.update("id3", bogus=1)
    finally:
        store.close()


def test_store_list_clamps_limit(tmp_path):
    store = DirectJobStore(tmp_path / "jobs.db")
    try:
        for i in range(3):
            store.create(f"j{i}", "score")
        assert len(store.list(limit=0)) == 1  # clamped to >= 1
    finally:
        store.close()


def test_store_recovers_interrupted_jobs_without_touching_terminal(tmp_path):
    """A restart must fail orphaned jobs, never rewrite finished history."""
    store = DirectJobStore(tmp_path / "jobs.db")
    try:
        for job_id, status in (
            ("queued", JobStatus.QUEUED),
            ("running", JobStatus.RUNNING),
            ("succeeded", JobStatus.SUCCEEDED),
            ("failed", JobStatus.FAILED),
            ("cancelled", JobStatus.CANCELLED),
        ):
            store.create(job_id, "score")
            if status is not JobStatus.QUEUED:
                store.update(job_id, status=status, finished_at="2026-01-01T00:00:00Z")

        assert store.recover_interrupted() == 2

        for job_id in ("queued", "running"):
            recovered = store.get(job_id)
            assert recovered.status is JobStatus.FAILED
            assert "interrupted" in recovered.error
            assert recovered.finished_at
        assert store.get("succeeded").status is JobStatus.SUCCEEDED
        assert store.get("failed").status is JobStatus.FAILED
        assert store.get("cancelled").status is JobStatus.CANCELLED
        assert store.get("succeeded").finished_at == "2026-01-01T00:00:00Z"

        # Recovery is idempotent: a second startup finds nothing to do.
        assert store.recover_interrupted() == 0
    finally:
        store.close()


# --- ownership: only the live owner may recover ----------------------------


def test_live_owner_jobs_are_never_recovered_by_another_store(tmp_path):
    path = tmp_path / "jobs.db"
    owner = DirectJobStore(path)
    owner.create("live", "research")
    owner.update("live", status=JobStatus.RUNNING, started_at="2026-01-01T00:00:00Z")
    try:
        assert owner.owns_jobs is True

        second = DirectJobStore(path)
        runner = JobRunner(second)
        try:
            assert second.owns_jobs is False
            # Explicit recovery is refused, not just the startup call, so a
            # second dashboard can never rewrite the live process's history.
            assert second.recover_interrupted() == 0
            assert owner.get("live").status is JobStatus.RUNNING
            # A non-owner must also refuse to start work: running the same job
            # in two processes would duplicate research and overwrite state.
            with pytest.raises(RuntimeError, match="does not own"):
                runner.submit("research")
            # The refusal happens before persistence, so no orphan row exists.
            assert len(owner.list()) == 1
        finally:
            runner.shutdown()
            second.close()

        assert owner.get("live").status is JobStatus.RUNNING
    finally:
        owner.close()

    # Only after the owner is gone may the next startup recover its work.
    restarted = DirectJobStore(path)
    runner = JobRunner(restarted)
    try:
        recovered = restarted.get("live")
        assert recovered.status is JobStatus.FAILED
        assert "interrupted" in recovered.error
    finally:
        runner.shutdown()
        restarted.close()


class _LockedStartupConnection:
    """Minimal connection double whose locks also block rollback/WAL."""

    def __init__(self, *, wal_locked: bool = False) -> None:
        self.scripts = 0
        self.commits = 0
        self._wal_locked = wal_locked
        self._first_script_failed = False

    def execute(self, sql: str, *args):  # noqa: ANN002, ANN003, ANN201
        if self._wal_locked and "journal_mode" in sql:
            raise sqlite3.OperationalError("database is locked")
        return self

    def executescript(self, script: str) -> None:
        self.scripts += 1
        if not self._first_script_failed:
            self._first_script_failed = True
            if not self._wal_locked:
                raise sqlite3.OperationalError("database is locked")

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        raise sqlite3.OperationalError("database is locked")


def test_initialize_retries_even_when_rollback_is_locked(monkeypatch):
    monkeypatch.setattr(job_store_module.time, "sleep", lambda _seconds: None)
    connection = _LockedStartupConnection()

    _initialize(connection, owns_jobs=False)  # type: ignore[arg-type]

    assert connection.scripts == 2
    assert connection.commits >= 1


def test_initialize_tolerates_a_locked_wal_switch(monkeypatch):
    monkeypatch.setattr(job_store_module.time, "sleep", lambda _seconds: None)
    connection = _LockedStartupConnection(wal_locked=True)

    _initialize(connection, owns_jobs=True)  # type: ignore[arg-type]

    # The schema is still usable; WAL is an optimisation, not a startup gate.
    assert connection.scripts == 1
    assert connection.commits >= 1


def test_concurrent_startup_has_exactly_one_owner(tmp_path):
    path = tmp_path / "jobs.db"
    barrier = threading.Barrier(2)
    stores: list[DirectJobStore] = []
    errors: list[BaseException] = []
    guard = threading.Lock()

    def open_store() -> None:
        try:
            barrier.wait(timeout=5)
            store = DirectJobStore(path)
            with guard:
                stores.append(store)
        except BaseException as exc:  # noqa: BLE001 - surfaced by the test
            with guard:
                errors.append(exc)

    threads = [threading.Thread(target=open_store) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    try:
        assert not errors
        assert len(stores) == 2
        assert sum(store.owns_jobs for store in stores) == 1
    finally:
        for store in stores:
            store.close()


def test_crashed_process_jobs_are_recovered_on_next_start(tmp_path):
    path = tmp_path / "jobs.db"
    script = (
        "import os, sys\n"
        "from app.dashboard.jobs.model import JobStatus\n"
        "from app.dashboard.jobs.store import JobStore\n"
        "store = JobStore(sys.argv[1])\n"
        "assert store.owns_jobs\n"
        "store.create('crashed', 'research')\n"
        "store.update('crashed', status=JobStatus.RUNNING)\n"
        "os._exit(0)  # abrupt exit: no close, no lock release, no cleanup\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script, str(path)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr

    restarted = DirectJobStore(path)
    runner = JobRunner(restarted)
    try:
        assert restarted.owns_jobs is True
        recovered = restarted.get("crashed")
        assert recovered.status is JobStatus.FAILED
        assert "interrupted" in recovered.error
    finally:
        runner.shutdown()
        restarted.close()


def test_clean_shutdown_then_restart_preserves_finished_job(tmp_path):
    path = tmp_path / "jobs.db"
    store = DirectJobStore(path)
    runner = JobRunner(store)
    runner.register("ok", lambda ctx, params: {"value": params.get("x")})
    job = None
    try:
        job = runner.submit("ok", {"x": 1})
        deadline = time.time() + 5
        while not store.get(job.id).status.terminal and time.time() < deadline:
            time.sleep(0.02)
        runner.shutdown(wait=True)
        assert store.get(job.id).status is JobStatus.SUCCEEDED
    finally:
        store.close()

    assert job is not None
    restarted = DirectJobStore(path)
    restarted_runner = JobRunner(restarted)
    try:
        finished = restarted.get(job.id)
        assert finished is not None
        assert finished.status is JobStatus.SUCCEEDED
        assert finished.result == {"value": 1}
    finally:
        restarted_runner.shutdown()
        restarted.close()


# --- JobRunner -------------------------------------------------------------


def test_runner_startup_recovers_orphaned_jobs(tmp_path):
    store = DirectJobStore(tmp_path / "jobs.db")
    store.create("orphan", "score")
    store.update("orphan", status=JobStatus.RUNNING, started_at="2026-01-01T00:00:00Z")
    runner = JobRunner(store)
    try:
        recovered = store.get("orphan")
        assert recovered.status is JobStatus.FAILED
        assert "interrupted" in recovered.error
    finally:
        runner.shutdown()
        store.close()


def test_runner_unknown_type_raises(tmp_path):
    store = DirectJobStore(tmp_path / "jobs.db")
    runner = JobRunner(store)
    try:
        with pytest.raises(ValueError):
            runner.submit("nope", {})
        assert runner.known_types() == []
    finally:
        runner.shutdown()
        store.close()


def test_runner_success(tmp_path):
    store = DirectJobStore(tmp_path / "jobs.db")
    runner = JobRunner(store)
    runner.register("ok", lambda ctx, params: {"value": params.get("x")})
    try:
        job = runner.submit("ok", {"x": 7})
        deadline = time.time() + 5
        while not store.get(job.id).status.terminal and time.time() < deadline:
            time.sleep(0.02)
        result = store.get(job.id)
        assert result.status is JobStatus.SUCCEEDED
        assert result.result == {"value": 7}
    finally:
        runner.shutdown()
        store.close()


def test_runner_failure_isolated(tmp_path):
    store = DirectJobStore(tmp_path / "jobs.db")
    runner = JobRunner(store)

    def boom(ctx, params):
        raise RuntimeError("kaboom")

    runner.register("boom", boom)
    try:
        job = runner.submit("boom", {})
        deadline = time.time() + 5
        while not store.get(job.id).status.terminal and time.time() < deadline:
            time.sleep(0.02)
        result = store.get(job.id)
        assert result.status is JobStatus.FAILED
        assert "kaboom" in result.error
    finally:
        runner.shutdown()
        store.close()


def test_runner_cancellation(tmp_path):
    store = DirectJobStore(tmp_path / "jobs.db")
    runner = JobRunner(store)

    def slow(ctx, params):
        for _ in range(500):
            if ctx.cancel_requested():
                return {"cancelled": True}
            time.sleep(0.01)
        return {"cancelled": False}

    runner.register("slow", slow)
    try:
        job = runner.submit("slow", {})
        time.sleep(0.05)
        store.request_cancel(job.id)
        deadline = time.time() + 5
        while not store.get(job.id).status.terminal and time.time() < deadline:
            time.sleep(0.02)
        assert store.get(job.id).status is JobStatus.CANCELLED
    finally:
        runner.shutdown()
        store.close()


def test_job_context_progress(tmp_path):
    store = DirectJobStore(tmp_path / "jobs.db")
    job = store.create("ctx", "score")
    context = JobContext(store, job.id)
    context.set_total(10)
    context.message("working")
    context.advance()
    context.advance(2, "step")
    assert context.cancel_requested() is False
    stored = store.get("ctx")
    assert stored.total == 10
    assert stored.done == 3
    assert stored.message == "step"
    store.close()


# --- handlers through the app's runner -------------------------------------


def test_score_job_handler(app, seed):
    seed(name="One", website="https://one.example")
    seed(name="Two", website="https://two.example")
    job = app.runner.submit("score", {"scope": "all"})
    finished = _wait(app, job.id)
    assert finished.status is JobStatus.SUCCEEDED
    assert finished.result["scored"] == 2


def test_analyze_rule_job_handler(app, seed):
    seed(score=True)
    job = app.runner.submit("analyze", {"scope": "all"})
    finished = _wait(app, job.id)
    assert finished.status is JobStatus.SUCCEEDED
    assert finished.result["analyzed"] == 1


def test_analyze_ai_job_fails_when_disabled(app, seed):
    seed(score=True)
    job = app.runner.submit("analyze", {"scope": "all", "use_ai": True})
    finished = _wait(app, job.id)
    assert finished.status is JobStatus.FAILED
    assert "AI analysis is not enabled" in finished.error


def test_discover_job_with_fixture_provider(app, tmp_path):
    fixture = tmp_path / "fixture.json"
    fixture.write_text(
        json.dumps(
            {
                "businesses": [
                    {"name": "Alpha", "country": "US", "city": "Austin", "category": "med spa"},
                    {"name": "Beta", "country": "US", "city": "Austin", "category": "med spa"},
                    {"name": "Gamma", "country": "UK", "city": "London", "category": "med spa"},
                ]
            }
        ),
        encoding="utf-8",
    )
    job = app.runner.submit(
        "discover",
        {"country": "US", "provider": "fixture", "fixture": str(fixture), "limit": 10},
    )
    finished = _wait(app, job.id)
    assert finished.status is JobStatus.SUCCEEDED
    assert finished.result["discovered"] == 2
    assert finished.result["new"] == 2
    with app.open_engine() as repo:
        assert len(repo.list_businesses()) == 2


def test_discover_job_rejects_unsupported_country(app):
    job = app.runner.submit("discover", {"country": "ZZ", "provider": "fixture"})
    finished = _wait(app, job.id)
    assert finished.status is JobStatus.FAILED
    assert "unsupported country" in finished.error


def test_discover_job_rejects_live_provider_with_fixture(app, tmp_path, monkeypatch):
    """A conflicting provider/fixture pair is rejected at the job layer too.

    This bypasses the dashboard HTTP endpoint (which already rejects it) and
    submits straight to the runner, proving the shared resolver in the job
    handler is what enforces the contract.
    """
    fixture = tmp_path / "fixture.json"
    fixture.write_text(
        json.dumps(
            {
                "businesses": [
                    {
                        "name": "Alpha",
                        "country": "US",
                        "city": "Austin",
                        "category": "med spa",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    calls: list[str] = []

    def _forbidden_provider(name, settings):
        calls.append(name)
        raise AssertionError("provider must not be constructed for a rejected job")

    monkeypatch.setattr(
        "app.dashboard.jobs.handlers.get_provider", _forbidden_provider
    )

    job = app.runner.submit(
        "discover",
        {"country": "US", "provider": "overpass", "fixture": str(fixture), "limit": 10},
    )
    finished = _wait(app, job.id)

    assert finished.status is JobStatus.FAILED
    assert "cannot be combined" in finished.error
    # The conflict is caught before the provider factory runs: no provider, so
    # no network request.
    assert calls == []
    # Nothing was ingested.
    with app.open_engine() as repo:
        assert repo.list_businesses() == []


def test_make_handlers_registers_all_types(engine_settings):
    handlers = make_handlers(engine_settings)
    assert set(handlers) == {"discover", "research", "score", "analyze", "contacts"}
