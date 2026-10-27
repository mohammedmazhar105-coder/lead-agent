"""Persistent job store (SQLite).

Lives in its own database (``data/dashboard/jobs.db`` by default) so the
engine schema is never touched and progress survives page reloads / restarts.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import IO, Any

from app.dashboard.jobs.model import Job, JobStatus
from app.database.repository import utc_now
from app.logging_utils import get_logger

logger = get_logger(__name__)

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id               TEXT PRIMARY KEY,
    type             TEXT NOT NULL,
    status           TEXT NOT NULL,
    params_json      TEXT NOT NULL DEFAULT '{}',
    done             INTEGER NOT NULL DEFAULT 0,
    total            INTEGER NOT NULL DEFAULT 0,
    message          TEXT NOT NULL DEFAULT '',
    result_json      TEXT,
    error            TEXT NOT NULL DEFAULT '',
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    created_at       TEXT NOT NULL DEFAULT '',
    started_at       TEXT NOT NULL DEFAULT '',
    finished_at      TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at DESC);
"""


def _lock_handle(handle: IO[bytes]) -> None:
    """Take a non-blocking exclusive lock on the first byte of ``handle``."""
    if sys.platform == "win32":
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_handle(handle: IO[bytes]) -> None:
    if sys.platform == "win32":
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _safe_rollback(connection: sqlite3.Connection) -> None:
    """Best-effort rollback; a locked database can refuse even this."""
    try:
        connection.rollback()
    except sqlite3.Error:
        pass


def _create_schema(connection: sqlite3.Connection) -> None:
    """Create the schema, retrying while another startup holds a write lock.

    Two dashboards can start at the same instant and both need the schema.
    SQLite's busy timeout covers most contention, but a losing connection can
    also fail (or fail to roll back) with ``database is locked``, so retry
    briefly. This runs before any journal-mode change: the schema is required,
    while WAL is only an optimisation.
    """
    for attempt in range(100):
        try:
            connection.executescript(_SCHEMA)
            connection.commit()
            return
        except sqlite3.OperationalError as exc:
            _safe_rollback(connection)
            if "locked" not in str(exc) or attempt == 99:
                raise
            time.sleep(0.05)


def _initialize(connection: sqlite3.Connection, *, owns_jobs: bool) -> None:
    connection.execute("PRAGMA busy_timeout = 5000")
    _create_schema(connection)
    if not owns_jobs:
        # A loser must not force a mode change on a database another process
        # is opening.
        return
    try:
        connection.execute("PRAGMA journal_mode = WAL")
        connection.commit()
    except sqlite3.OperationalError as exc:
        _safe_rollback(connection)
        if "locked" not in str(exc):
            raise
        # Another startup still holds a lock. The schema is usable in the
        # default journal mode, so do not turn a transient race into a failed
        # dashboard start; WAL will be retried by the next owner.
        logger.warning("dashboard.jobs_wal_switch_deferred")


class _JobStoreLock:
    """Cross-process advisory lock marking the owning job-store process.

    Recovering ``QUEUED``/``RUNNING`` rows is only safe in the one process that
    may run them. A lock file beside the jobs database gives every process a
    cheap, OS-enforced way to prove it is that process. The lock is held for
    the lifetime of the store and released when it closes (or when the process
    dies, which is exactly the crash case recovery exists for).
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._handle: IO[bytes] | None = None
        self.owns = False

    def acquire(self) -> bool:
        try:
            handle = open(self._path, "a+b")
        except OSError:
            logger.warning("dashboard.jobs_lock_open_failed path=%s", self._path)
            return False
        try:
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                # Some platforms cannot lock past EOF; make the byte real.
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            _lock_handle(handle)
        except OSError:
            handle.close()
            return False
        self._handle = handle
        self.owns = True
        return True

    def release(self) -> None:
        handle = self._handle
        if handle is None:
            return
        self._handle = None
        self.owns = False
        try:
            _unlock_handle(handle)
        except OSError:
            pass
        finally:
            handle.close()


class JobStore:
    """Thread-safe job persistence."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # An in-memory store cannot be shared across processes, so it is always
        # its own owner. File stores must win the cross-process lock.
        self._job_lock = _JobStoreLock(
            self.path.with_name(self.path.name + ".lock")
        )
        if str(self.path) == ":memory:":
            self._job_lock.owns = True
        else:
            self._job_lock.acquire()
        self._owns_jobs = self._job_lock.owns
        try:
            self._connection = sqlite3.connect(
                str(self.path), check_same_thread=False, timeout=5.0
            )
            self._connection.row_factory = sqlite3.Row
            self._lock = threading.Lock()
            _initialize(self._connection, owns_jobs=self._owns_jobs)
        except Exception:
            connection = getattr(self, "_connection", None)
            if connection is not None:
                connection.close()
            self._job_lock.release()
            raise

    @property
    def owns_jobs(self) -> bool:
        """Whether this process may recover (and thus run) this store's jobs."""
        return self._owns_jobs

    def create(
        self, job_id: str, job_type: str, params: dict[str, Any] | None = None
    ) -> Job:
        created = utc_now()
        with self._lock:
            self._connection.execute(
                """
                INSERT INTO jobs (id, type, status, params_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    job_type,
                    str(JobStatus.QUEUED),
                    json.dumps(params or {}),
                    created,
                ),
            )
            self._connection.commit()
        return Job(
            id=job_id,
            type=job_type,
            status=JobStatus.QUEUED,
            params=dict(params or {}),
            created_at=created,
        )

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
        return _row_to_job(row) if row else None

    def list(self, limit: int = 50) -> list[Job]:
        limit = max(1, min(500, int(limit)))
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM jobs ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [_row_to_job(row) for row in rows]

    def update(self, job_id: str, **fields: Any) -> None:
        columns: list[str] = []
        values: list[Any] = []
        for key, value in fields.items():
            if key == "params":
                columns.append("params_json = ?")
                values.append(json.dumps(value))
            elif key == "result":
                columns.append("result_json = ?")
                values.append(None if value is None else json.dumps(value))
            elif key == "status":
                columns.append("status = ?")
                values.append(str(value))
            elif key == "cancel_requested":
                columns.append("cancel_requested = ?")
                values.append(1 if value else 0)
            elif key in {"done", "total"}:
                columns.append(f"{key} = ?")
                values.append(int(value))
            elif key in {"message", "error", "started_at", "finished_at"}:
                columns.append(f"{key} = ?")
                values.append(str(value))
            else:
                raise ValueError(f"unsupported job field: {key!r}")
        if not columns:
            return
        values.append(job_id)
        with self._lock:
            self._connection.execute(
                f"UPDATE jobs SET {', '.join(columns)} WHERE id = ?", tuple(values)
            )
            self._connection.commit()

    def request_cancel(self, job_id: str) -> bool:
        if self.get(job_id) is None:
            return False
        self.update(job_id, cancel_requested=True)
        return True

    def is_cancel_requested(self, job_id: str) -> bool:
        with self._lock:
            row = self._connection.execute(
                "SELECT cancel_requested FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
        return bool(row and row["cancel_requested"])

    def recover_interrupted(self) -> int:
        """Fail jobs left non-terminal by a previous process.

        The runner calls this once, before accepting new work, because a
        ``QUEUED``/``RUNNING`` row at process start can no longer make
        progress: its thread pool died with the old process. Terminal rows are
        never touched, so recovery is idempotent and cannot rewrite history.

        Recovery is refused unless this store owns the cross-process job lock.
        That is what keeps a second dashboard started against the same database
        from marking the live owner's jobs as interrupted. If the owner is
        still running, this returns ``0`` and changes nothing.
        """
        if not self._owns_jobs:
            logger.info("dashboard.jobs_recovery_skipped reason=not_owner")
            return 0
        detail = "interrupted by process restart; re-run the job"
        with self._lock:
            cursor = self._connection.execute(
                """
                UPDATE jobs
                   SET status = ?, error = ?, finished_at = ?
                 WHERE status IN (?, ?)
                """,
                (
                    str(JobStatus.FAILED),
                    detail,
                    utc_now(),
                    str(JobStatus.QUEUED),
                    str(JobStatus.RUNNING),
                ),
            )
            self._connection.commit()
        return cursor.rowcount

    def delete(self, job_id: str) -> bool:
        with self._lock:
            cursor = self._connection.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
            self._connection.commit()
        return cursor.rowcount > 0

    def close(self) -> None:
        with self._lock:
            self._connection.close()
        self._job_lock.release()
        self._owns_jobs = False


def _row_to_job(row: sqlite3.Row) -> Job:
    return Job(
        id=row["id"],
        type=row["type"],
        status=JobStatus(row["status"]),
        params=json.loads(row["params_json"] or "{}"),
        done=int(row["done"]),
        total=int(row["total"]),
        message=row["message"],
        result=json.loads(row["result_json"]) if row["result_json"] else None,
        error=row["error"],
        created_at=row["created_at"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
    )


__all__ = ["JobStore"]
