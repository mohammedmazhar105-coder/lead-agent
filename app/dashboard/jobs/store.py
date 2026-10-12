"""Persistent job store (SQLite).

Lives in its own database (``data/dashboard/jobs.db`` by default) so the
engine schema is never touched and progress survives page reloads / restarts.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

from app.dashboard.jobs.model import Job, JobStatus
from app.database.repository import utc_now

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


class JobStore:
    """Thread-safe job persistence."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(str(self.path), check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA journal_mode = WAL")
        self._connection.execute("PRAGMA busy_timeout = 5000")
        self._lock = threading.Lock()
        with self._lock:
            self._connection.executescript(_SCHEMA)
            self._connection.commit()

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

    def delete(self, job_id: str) -> bool:
        with self._lock:
            cursor = self._connection.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
            self._connection.commit()
        return cursor.rowcount > 0

    def close(self) -> None:
        with self._lock:
            self._connection.close()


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
