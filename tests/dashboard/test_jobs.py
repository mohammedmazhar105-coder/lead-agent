from __future__ import annotations

import json
import time

import pytest

from app.dashboard.jobs import make_handlers
from app.dashboard.jobs.model import JobStatus
from app.dashboard.jobs.runner import JobContext, JobRunner
from app.dashboard.jobs.store import JobStore as DirectJobStore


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


# --- JobRunner -------------------------------------------------------------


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
