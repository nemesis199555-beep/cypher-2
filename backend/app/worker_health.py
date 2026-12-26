"""Persistent, non-sensitive worker liveness and job metrics."""
from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any


class WorkerHealthStore:
    """Store the latest worker heartbeat without recording job payloads or secrets."""

    def __init__(self, database_path: str, *, stale_after_seconds: int = 45) -> None:
        if stale_after_seconds < 5:
            raise ValueError("stale_after_seconds must be at least 5.")
        self._database_path = database_path
        self._stale_after = stale_after_seconds

    def _connect(self) -> sqlite3.Connection:
        if self._database_path != ":memory:":
            Path(self._database_path).expanduser().resolve().parent.mkdir(
                parents=True, exist_ok=True
            )
        db = sqlite3.connect(self._database_path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def initialize(self) -> None:
        with closing(self._connect()) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS worker_health (
                    worker_id TEXT PRIMARY KEY,
                    state TEXT NOT NULL,
                    last_seen_at REAL NOT NULL,
                    last_job_id TEXT,
                    last_error_type TEXT,
                    jobs_succeeded INTEGER NOT NULL DEFAULT 0,
                    jobs_failed INTEGER NOT NULL DEFAULT 0,
                    last_completed_at REAL
                )
            """)

    def heartbeat(
        self, worker_id: str, state: str, *, job_id: str | None = None,
        error_type: str | None = None, succeeded: bool = False,
        failed: bool = False,
    ) -> None:
        allowed = {"starting", "idle", "processing", "degraded", "stopped"}
        if state not in allowed:
            raise ValueError("Invalid worker health state.")
        now = time.time()
        with closing(self._connect()) as db, db:
            db.execute("""
                INSERT INTO worker_health (
                    worker_id, state, last_seen_at, last_job_id, last_error_type,
                    jobs_succeeded, jobs_failed, last_completed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(worker_id) DO UPDATE SET
                    state=excluded.state,
                    last_seen_at=excluded.last_seen_at,
                    last_job_id=COALESCE(excluded.last_job_id, worker_health.last_job_id),
                    last_error_type=excluded.last_error_type,
                    jobs_succeeded=worker_health.jobs_succeeded + excluded.jobs_succeeded,
                    jobs_failed=worker_health.jobs_failed + excluded.jobs_failed,
                    last_completed_at=COALESCE(excluded.last_completed_at, worker_health.last_completed_at)
            """, (
                worker_id, state, now, job_id, error_type, int(succeeded),
                int(failed), now if succeeded else None,
            ))

    def snapshot(self) -> dict[str, Any]:
        with closing(self._connect()) as db:
            rows = db.execute("""
                SELECT worker_id, state, last_seen_at, last_job_id,
                       last_error_type, jobs_succeeded, jobs_failed,
                       last_completed_at
                FROM worker_health ORDER BY last_seen_at DESC
            """).fetchall()
        now = time.time()
        workers = []
        for row in rows:
            age = max(0, int(now - row["last_seen_at"]))
            state = row["state"]
            online = age <= self._stale_after and state != "stopped"
            workers.append({
                "worker_id": row["worker_id"],
                "state": state if online else "offline",
                "online": online,
                "last_seen_age_seconds": age,
                "last_job_id": row["last_job_id"],
                "last_error_type": row["last_error_type"],
                "jobs_succeeded": row["jobs_succeeded"],
                "jobs_failed": row["jobs_failed"],
                "last_completed_at": row["last_completed_at"],
            })
        return {
            "status": "healthy" if any(item["online"] for item in workers) else "offline",
            "workers": workers,
        }
