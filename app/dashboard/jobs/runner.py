"""Thread-pool job runner with cooperative cancellation."""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any

from app.dashboard.jobs.model import Job, JobStatus
from app.dashboard.jobs.store import JobStore
from app.database.repository import utc_now
from app.logging_utils import get_logger

logger = get_logger(__name__)

JobFunc = Callable[["JobContext", dict[str, Any]], dict[str, Any] | None]


class JobContext:
    """Handed to a job function so it can report progress and check cancel."""

    def __init__(self, store: JobStore, job_id: str) -> None:
        self._store = store
        self._job_id = job_id
        self._lock = threading.Lock()

    @property
    def job_id(self) -> str:
        return self._job_id

    def set_total(self, total: int) -> None:
        self._store.update(self._job_id, total=max(0, int(total)))

    def message(self, text: str) -> None:
        self._store.update(self._job_id, message=str(text)[:500])

    def advance(self, step: int = 1, message: str | None = None) -> None:
        with self._lock:
            job = self._store.get(self._job_id)
            done = (job.done if job else 0) + max(0, int(step))
        fields: dict[str, Any] = {"done": done}
        if message is not None:
            fields["message"] = message
        self._store.update(self._job_id, **fields)

    def cancel_requested(self) -> bool:
        return self._store.is_cancel_requested(self._job_id)


class JobRunner:
    """Submits job functions to a bounded thread pool."""

    def __init__(
        self,
        store: JobStore,
        *,
        max_workers: int = 2,
        handlers: dict[str, JobFunc] | None = None,
        recover_interrupted: bool = True,
    ) -> None:
        self._store = store
        # A fresh process owns no in-flight threads, so any QUEUED/RUNNING row
        # is orphaned work from a previous process. Fail it honestly instead of
        # leaving the dashboard showing a job that can never finish. Do this
        # before the executor accepts submissions.
        if recover_interrupted:
            recovered = store.recover_interrupted()
            if recovered:
                logger.warning(
                    "dashboard.jobs_recovered_interrupted count=%s", recovered
                )
        self._executor = ThreadPoolExecutor(
            max_workers=max(1, int(max_workers)), thread_name_prefix="dashboard-job"
        )
        self._handlers: dict[str, JobFunc] = dict(handlers or {})
        self._futures: dict[str, Future] = {}
        self._lock = threading.Lock()

    def register(self, job_type: str, func: JobFunc) -> None:
        self._handlers[job_type] = func

    def known_types(self) -> list[str]:
        return sorted(self._handlers)

    def submit(self, job_type: str, params: dict[str, Any] | None = None) -> Job:
        if not self._store.owns_jobs:
            # Only the process holding the cross-process job lock may run
            # jobs. Without this, a second dashboard pointed at the same jobs
            # database could execute (or re-run) the same work concurrently.
            raise RuntimeError(
                "this dashboard does not own the jobs database; "
                "start jobs from the owning dashboard"
            )
        if job_type not in self._handlers:
            raise ValueError(f"unknown job type: {job_type!r}")
        payload = dict(params or {})
        job = self._store.create(uuid.uuid4().hex, job_type, payload)
        future = self._executor.submit(self._execute, job.id, job_type, payload)
        with self._lock:
            self._futures[job.id] = future
        return job

    def _execute(self, job_id: str, job_type: str, params: dict[str, Any]) -> None:
        self._store.update(job_id, status=JobStatus.RUNNING, started_at=utc_now())
        context = JobContext(self._store, job_id)
        try:
            result = self._handlers[job_type](context, params) or {}
        except Exception as exc:  # noqa: BLE001 - a failed job must not kill the pool
            detail = " ".join(str(exc).split())[:500] or exc.__class__.__name__
            logger.error(
                "dashboard.job_failed job_id=%s type=%s error=%s", job_id, job_type, detail
            )
            self._store.update(
                job_id, status=JobStatus.FAILED, error=detail, finished_at=utc_now()
            )
        else:
            if self._store.is_cancel_requested(job_id):
                self._store.update(
                    job_id, status=JobStatus.CANCELLED, finished_at=utc_now()
                )
            else:
                self._store.update(
                    job_id,
                    status=JobStatus.SUCCEEDED,
                    result=result,
                    finished_at=utc_now(),
                )
        finally:
            with self._lock:
                self._futures.pop(job_id, None)

    def shutdown(self, wait: bool = True) -> None:
        self._executor.shutdown(wait=wait, cancel_futures=True)


__all__ = ["JobContext", "JobFunc", "JobRunner"]
