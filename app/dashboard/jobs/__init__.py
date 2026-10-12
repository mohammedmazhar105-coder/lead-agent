"""Background job subsystem (model, store, runner, engine-backed handlers)."""

from __future__ import annotations

from app.dashboard.jobs.handlers import make_handlers
from app.dashboard.jobs.model import Job, JobStatus
from app.dashboard.jobs.runner import JobContext, JobFunc, JobRunner
from app.dashboard.jobs.store import JobStore

__all__ = [
    "Job",
    "JobContext",
    "JobFunc",
    "JobRunner",
    "JobStatus",
    "JobStore",
    "make_handlers",
]
