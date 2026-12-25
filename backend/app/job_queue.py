"""Encrypted SQLite job queue with leases, retries, and owner isolation."""
from __future__ import annotations

import base64
import json
import os
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Mapping
from uuid import uuid4

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class JobQueueConfigurationError(RuntimeError):
    """The job queue encryption key is unavailable or invalid."""


class JobQueueError(RuntimeError):
    """A job queue state transition was rejected."""


@dataclass(frozen=True)
class JobRecord:
    job_id: str
    owner_id: str
    job_type: str
    status: str
    payload: Mapping[str, Any]
    result: Any
    checkpoint: Any
    attempts: int
    max_attempts: int
    error_type: str | None
    created_at: str
    updated_at: str
    available_at: str
    lease_owner: str | None
    lease_expires_at: str | None


class EncryptedJobQueue:
    MAX_PAYLOAD_BYTES = 64_000
    MAX_RESULT_BYTES = 128_000
    MAX_CHECKPOINT_BYTES = 128_000

    def __init__(self, database_path: str, *, key_env: str = "CYPHER_MEMORY_KEY") -> None:
        key_text = os.getenv(key_env, "")
        try:
            key = base64.urlsafe_b64decode(key_text.encode("ascii"))
        except (ValueError, UnicodeEncodeError):
            raise JobQueueConfigurationError("Job queue encryption key is invalid.") from None
        if len(key) != 32:
            raise JobQueueConfigurationError("Job queue encryption key is invalid.")
        self._cipher = AESGCM(key)
        self._database_path = database_path

    def initialize(self) -> None:
        with self._connect() as db:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS agent_jobs (
                    job_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    job_type TEXT NOT NULL,
                    status TEXT NOT NULL,
                    attempts INTEGER NOT NULL,
                    max_attempts INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    available_at TEXT NOT NULL,
                    lease_owner TEXT,
                    lease_expires_at TEXT,
                    error_type TEXT,
                    payload_nonce BLOB NOT NULL,
                    payload_ciphertext BLOB NOT NULL,
                    result_nonce BLOB,
                    result_ciphertext BLOB,
                    checkpoint_nonce BLOB,
                    checkpoint_ciphertext BLOB
                )
                """
            )
            columns = {row["name"] for row in db.execute("PRAGMA table_info(agent_jobs)").fetchall()}
            if "checkpoint_nonce" not in columns:
                db.execute("ALTER TABLE agent_jobs ADD COLUMN checkpoint_nonce BLOB")
            if "checkpoint_ciphertext" not in columns:
                db.execute("ALTER TABLE agent_jobs ADD COLUMN checkpoint_ciphertext BLOB")
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_agent_jobs_claim "
                "ON agent_jobs(status, available_at, lease_expires_at, created_at)"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_agent_jobs_owner "
                "ON agent_jobs(owner_id, created_at)"
            )

            db.execute(
                """
                CREATE TABLE IF NOT EXISTS recurring_agent_schedules (
                    schedule_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    enabled INTEGER NOT NULL,
                    interval_seconds INTEGER NOT NULL,
                    next_run_at TEXT NOT NULL,
                    max_attempts INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    last_enqueued_at TEXT,
                    payload_nonce BLOB NOT NULL,
                    payload_ciphertext BLOB NOT NULL
                )
                """
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_recurring_due "
                "ON recurring_agent_schedules(enabled, next_run_at)"
            )

    def enqueue(
        self,
        owner_id: str,
        job_type: str,
        payload: Mapping[str, Any],
        *,
        max_attempts: int = 3,
        available_at: datetime | None = None,
    ) -> JobRecord:
        self._validate_token(owner_id, "owner_id", 128)
        self._validate_token(job_type, "job_type", 64)
        if not isinstance(payload, Mapping):
            raise ValueError("Job payload must be an object.")
        if not 1 <= max_attempts <= 10:
            raise ValueError("max_attempts must be between 1 and 10.")
        now = datetime.now(timezone.utc)
        scheduled = self._format_time(available_at) if available_at else now.isoformat()
        if scheduled < now.isoformat():
            scheduled = now.isoformat()

        job_id = uuid4().hex
        payload_bytes = self._json_bytes(dict(payload), self.MAX_PAYLOAD_BYTES, "payload")
        payload_nonce = os.urandom(12)
        payload_ciphertext = self._cipher.encrypt(
            payload_nonce, payload_bytes, self._aad(owner_id, job_id, "payload")
        )
        self.initialize()
        with self._connect() as db:
            db.execute(
                """
                INSERT INTO agent_jobs (
                    job_id, owner_id, job_type, status, attempts, max_attempts,
                    created_at, updated_at, available_at, payload_nonce, payload_ciphertext
                ) VALUES (?, ?, ?, 'queued', 0, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id, owner_id, job_type, max_attempts,
                    now.isoformat(), now.isoformat(), scheduled,
                    payload_nonce, payload_ciphertext,
                ),
            )
        return self.get(owner_id, job_id)  # type: ignore[return-value]

    def create_recurring_schedule(
        self,
        owner_id: str,
        goal: str,
        *,
        interval_seconds: int,
        max_attempts: int = 3,
        start_at: datetime | None = None,
    ) -> dict[str, Any]:
        self._validate_token(owner_id, "owner_id", 128)
        if not isinstance(goal, str) or not goal.strip() or len(goal) > 4_000:
            raise ValueError("Recurring goal must contain 1 to 4000 characters.")
        if not 60 <= interval_seconds <= 31_536_000:
            raise ValueError("interval_seconds must be between 60 and 31536000.")
        if not 1 <= max_attempts <= 10:
            raise ValueError("max_attempts must be between 1 and 10.")
        now = datetime.now(timezone.utc)
        first_run = self._format_time(start_at) if start_at else (now + timedelta(seconds=interval_seconds)).isoformat()
        if first_run <= now.isoformat() or first_run > (now + timedelta(days=365)).isoformat():
            raise ValueError("First recurring run must be within the next 365 days.")
        schedule_id = uuid4().hex
        payload = self._json_bytes({"goal": goal}, self.MAX_PAYLOAD_BYTES, "recurring payload")
        nonce = os.urandom(12)
        ciphertext = self._cipher.encrypt(
            nonce, payload, self._aad(owner_id, schedule_id, "recurring-payload")
        )
        self.initialize()
        with self._connect() as db:
            db.execute(
                """
                INSERT INTO recurring_agent_schedules (
                    schedule_id, owner_id, enabled, interval_seconds, next_run_at,
                    max_attempts, created_at, payload_nonce, payload_ciphertext
                ) VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?)
                """,
                (schedule_id, owner_id, interval_seconds, first_run, max_attempts,
                 now.isoformat(), nonce, ciphertext),
            )
        return self.get_recurring_schedule(owner_id, schedule_id)

    def get_recurring_schedule(self, owner_id: str, schedule_id: str) -> dict[str, Any] | None:
        self._validate_token(owner_id, "owner_id", 128)
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM recurring_agent_schedules WHERE owner_id = ? AND schedule_id = ?",
                (owner_id, schedule_id),
            ).fetchone()
        return self._recurring_record(row) if row is not None else None

    def list_recurring_schedules(self, owner_id: str, *, limit: int = 50) -> tuple[dict[str, Any], ...]:
        self._validate_token(owner_id, "owner_id", 128)
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100.")
        with self._connect() as db:
            rows = db.execute(
                "SELECT * FROM recurring_agent_schedules WHERE owner_id = ? "
                "ORDER BY created_at DESC LIMIT ?", (owner_id, limit)
            ).fetchall()
        return tuple(self._recurring_record(row) for row in rows)

    def set_recurring_enabled(self, owner_id: str, schedule_id: str, enabled: bool) -> bool:
        self._validate_token(owner_id, "owner_id", 128)
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be boolean.")
        now = datetime.now(timezone.utc)
        with self._connect() as db:
            row = db.execute(
                "SELECT interval_seconds, next_run_at FROM recurring_agent_schedules "
                "WHERE owner_id = ? AND schedule_id = ?", (owner_id, schedule_id)
            ).fetchone()
            if row is None:
                return False
            if enabled:
                next_run = datetime.fromisoformat(row["next_run_at"])
                if next_run <= now:
                    next_run = now + timedelta(seconds=row["interval_seconds"])
                cursor = db.execute(
                    "UPDATE recurring_agent_schedules SET enabled = 1, next_run_at = ? "
                    "WHERE owner_id = ? AND schedule_id = ?",
                    (next_run.astimezone(timezone.utc).isoformat(), owner_id, schedule_id)
                )
            else:
                cursor = db.execute(
                    "UPDATE recurring_agent_schedules SET enabled = 0 "
                    "WHERE owner_id = ? AND schedule_id = ?", (owner_id, schedule_id)
                )
        return cursor.rowcount == 1

    def delete_recurring_schedule(self, owner_id: str, schedule_id: str) -> bool:
        self._validate_token(owner_id, "owner_id", 128)
        with self._connect() as db:
            cursor = db.execute(
                "DELETE FROM recurring_agent_schedules WHERE owner_id = ? AND schedule_id = ?",
                (owner_id, schedule_id)
            )
        return cursor.rowcount == 1

    def dispatch_due_recurring(self, *, limit: int = 20) -> int:
        """Atomically enqueue at most one catch-up run per due schedule."""
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100.")
        now = datetime.now(timezone.utc)
        now_text = now.isoformat()
        dispatched = 0
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                rows = db.execute(
                    "SELECT * FROM recurring_agent_schedules "
                    "WHERE enabled = 1 AND next_run_at <= ? "
                    "ORDER BY next_run_at ASC LIMIT ?", (now_text, limit)
                ).fetchall()
                for row in rows:
                    schedule_id = row["schedule_id"]
                    owner_id = row["owner_id"]
                    payload = self._decrypt_json(
                        row["payload_nonce"], row["payload_ciphertext"],
                        self._aad(owner_id, schedule_id, "recurring-payload")
                    )
                    job_id = uuid4().hex
                    job_payload = self._json_bytes(payload, self.MAX_PAYLOAD_BYTES, "payload")
                    nonce = os.urandom(12)
                    ciphertext = self._cipher.encrypt(
                        nonce, job_payload, self._aad(owner_id, job_id, "payload")
                    )
                    db.execute(
                        """
                        INSERT INTO agent_jobs (
                            job_id, owner_id, job_type, status, attempts, max_attempts,
                            created_at, updated_at, available_at, payload_nonce, payload_ciphertext
                        ) VALUES (?, ?, 'agent.run', 'queued', 0, ?, ?, ?, ?, ?, ?)
                        """,
                        (job_id, owner_id, row["max_attempts"], now_text, now_text,
                         now_text, nonce, ciphertext)
                    )
                    due = datetime.fromisoformat(row["next_run_at"]).astimezone(timezone.utc)
                    interval = timedelta(seconds=row["interval_seconds"])
                    next_run = due + interval
                    if next_run <= now:
                        missed = int((now - next_run).total_seconds() // interval.total_seconds()) + 1
                        next_run += interval * missed
                    db.execute(
                        "UPDATE recurring_agent_schedules SET next_run_at = ?, last_enqueued_at = ? "
                        "WHERE schedule_id = ? AND enabled = 1",
                        (next_run.isoformat(), now_text, schedule_id)
                    )
                    dispatched += 1
                db.commit()
            except Exception:
                db.rollback()
                raise
        return dispatched

    def _recurring_record(self, row: sqlite3.Row) -> dict[str, Any]:
        payload = self._decrypt_json(
            row["payload_nonce"], row["payload_ciphertext"],
            self._aad(row["owner_id"], row["schedule_id"], "recurring-payload")
        )
        return {
            "schedule_id": row["schedule_id"],
            "enabled": bool(row["enabled"]),
            "interval_seconds": row["interval_seconds"],
            "next_run_at": row["next_run_at"],
            "max_attempts": row["max_attempts"],
            "created_at": row["created_at"],
            "last_enqueued_at": row["last_enqueued_at"],
            "goal": payload["goal"],
        }

    def claim_next(self, worker_id: str, *, lease_seconds: int = 60) -> JobRecord | None:
        self._validate_token(worker_id, "worker_id", 128)
        if not 5 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be between 5 and 3600.")
        now = datetime.now(timezone.utc)
        now_text = now.isoformat()
        lease_until = (now + timedelta(seconds=lease_seconds)).isoformat()

        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute(
                    """
                    UPDATE agent_jobs
                    SET status = 'failed', error_type = 'LeaseExpired',
                        updated_at = ?, lease_owner = NULL, lease_expires_at = NULL
                    WHERE status = 'running' AND lease_expires_at <= ?
                      AND attempts >= max_attempts
                    """,
                    (now_text, now_text),
                )
                row = db.execute(
                    """
                    SELECT * FROM agent_jobs
                    WHERE available_at <= ? AND (
                        status = 'queued'
                        OR (status = 'running' AND lease_expires_at <= ?
                            AND attempts < max_attempts)
                    )
                    ORDER BY created_at ASC
                    LIMIT 1
                    """,
                    (now_text, now_text),
                ).fetchone()
                if row is None:
                    db.commit()
                    return None
                attempts = row["attempts"] + 1
                db.execute(
                    """
                    UPDATE agent_jobs
                    SET status = 'running', attempts = ?, updated_at = ?,
                        lease_owner = ?, lease_expires_at = ?, error_type = NULL
                    WHERE job_id = ?
                    """,
                    (attempts, now_text, worker_id, lease_until, row["job_id"]),
                )
                claimed = db.execute(
                    "SELECT * FROM agent_jobs WHERE job_id = ?", (row["job_id"],)
                ).fetchone()
                db.commit()
            except Exception:
                db.rollback()
                raise
        return self._record(claimed)

    def heartbeat(self, job_id: str, worker_id: str, *, lease_seconds: int = 60) -> bool:
        self._validate_token(worker_id, "worker_id", 128)
        if not 5 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be between 5 and 3600.")
        now = datetime.now(timezone.utc)
        lease_until = (now + timedelta(seconds=lease_seconds)).isoformat()
        with self._connect() as db:
            cursor = db.execute(
                """
                UPDATE agent_jobs SET updated_at = ?, lease_expires_at = ?
                WHERE job_id = ? AND status = 'running' AND lease_owner = ?
                  AND lease_expires_at > ?
                """,
                (now.isoformat(), lease_until, job_id, worker_id, now.isoformat()),
            )
        return cursor.rowcount == 1

    def save_checkpoint(self, job_id: str, worker_id: str, checkpoint: Any) -> JobRecord:
        """Atomically save encrypted progress while this worker owns the lease."""
        encoded = self._json_bytes(checkpoint, self.MAX_CHECKPOINT_BYTES, "checkpoint")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute(
                    "SELECT owner_id, status, lease_owner, lease_expires_at "
                    "FROM agent_jobs WHERE job_id = ?",
                    (job_id,),
                ).fetchone()
                now_text = datetime.now(timezone.utc).isoformat()
                self._assert_worker_owns(row, worker_id, now_text)
                nonce = os.urandom(12)
                ciphertext = self._cipher.encrypt(
                    nonce, encoded, self._aad(row["owner_id"], job_id, "checkpoint")
                )
                cursor = db.execute(
                    """
                    UPDATE agent_jobs
                    SET checkpoint_nonce = ?, checkpoint_ciphertext = ?, updated_at = ?
                    WHERE job_id = ? AND status = 'running' AND lease_owner = ?
                      AND lease_expires_at > ?
                    """,
                    (nonce, ciphertext, now_text, job_id, worker_id, now_text),
                )
                if cursor.rowcount != 1:
                    raise JobQueueError("Worker lease was lost before checkpoint update.")
                owner_id = row["owner_id"]
                db.commit()
            except Exception:
                db.rollback()
                raise
        return self.get(owner_id, job_id)  # type: ignore[return-value]

    def complete(self, job_id: str, worker_id: str, result: Any) -> JobRecord:
        result_bytes = self._json_bytes(result, self.MAX_RESULT_BYTES, "result")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute(
                    "SELECT owner_id, status, lease_owner, lease_expires_at "
                    "FROM agent_jobs WHERE job_id = ?",
                    (job_id,),
                ).fetchone()
                now = datetime.now(timezone.utc)
                now_text = now.isoformat()
                self._assert_worker_owns(row, worker_id, now_text)
                nonce = os.urandom(12)
                ciphertext = self._cipher.encrypt(
                    nonce, result_bytes, self._aad(row["owner_id"], job_id, "result")
                )
                cursor = db.execute(
                    """
                    UPDATE agent_jobs SET status = 'succeeded', updated_at = ?,
                        lease_owner = NULL, lease_expires_at = NULL,
                        result_nonce = ?, result_ciphertext = ?, error_type = NULL
                    WHERE job_id = ? AND status = 'running' AND lease_owner = ?
                      AND lease_expires_at > ?
                    """,
                    (now_text, nonce, ciphertext, job_id, worker_id, now_text),
                )
                if cursor.rowcount != 1:
                    raise JobQueueError("Worker lease was lost before job completion.")
                owner_id = row["owner_id"]
                db.commit()
            except Exception:
                db.rollback()
                raise
        return self.get(owner_id, job_id)  # type: ignore[return-value]

    def fail(
        self,
        job_id: str,
        worker_id: str,
        error_type: str,
        *,
        retry_delay_seconds: int = 0,
    ) -> JobRecord:
        self._validate_token(error_type, "error_type", 80)
        if not 0 <= retry_delay_seconds <= 86_400:
            raise ValueError("retry_delay_seconds must be between 0 and 86400.")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute(
                    "SELECT owner_id, status, lease_owner, lease_expires_at, attempts, max_attempts "
                    "FROM agent_jobs WHERE job_id = ?",
                    (job_id,),
                ).fetchone()
                now = datetime.now(timezone.utc)
                now_text = now.isoformat()
                self._assert_worker_owns(row, worker_id, now_text)
                retry = row["attempts"] < row["max_attempts"]
                status = "queued" if retry else "failed"
                available_at = (
                    now + timedelta(seconds=retry_delay_seconds)
                ).isoformat()
                cursor = db.execute(
                    """
                    UPDATE agent_jobs SET status = ?, updated_at = ?, available_at = ?,
                        lease_owner = NULL, lease_expires_at = NULL, error_type = ?
                    WHERE job_id = ? AND status = 'running' AND lease_owner = ?
                      AND lease_expires_at > ?
                    """,
                    (status, now_text, available_at, error_type, job_id, worker_id, now_text),
                )
                if cursor.rowcount != 1:
                    raise JobQueueError("Worker lease was lost before failure update.")
                owner_id = row["owner_id"]
                db.commit()
            except Exception:
                db.rollback()
                raise
        return self.get(owner_id, job_id)  # type: ignore[return-value]

    def get(self, owner_id: str, job_id: str) -> JobRecord | None:
        self._validate_token(owner_id, "owner_id", 128)
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM agent_jobs WHERE owner_id = ? AND job_id = ?",
                (owner_id, job_id),
            ).fetchone()
        return self._record(row) if row is not None else None

    def list_for_owner(self, owner_id: str, *, limit: int = 50) -> tuple[JobRecord, ...]:
        self._validate_token(owner_id, "owner_id", 128)
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100.")
        with self._connect() as db:
            rows = db.execute(
                "SELECT * FROM agent_jobs WHERE owner_id = ? "
                "ORDER BY created_at DESC LIMIT ?",
                (owner_id, limit),
            ).fetchall()
        return tuple(self._record(row) for row in rows)

    def cancel(self, owner_id: str, job_id: str) -> bool:
        self._validate_token(owner_id, "owner_id", 128)
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            cursor = db.execute(
                """
                UPDATE agent_jobs SET status = 'cancelled', updated_at = ?
                WHERE owner_id = ? AND job_id = ? AND status = 'queued'
                """,
                (now, owner_id, job_id),
            )
        return cursor.rowcount == 1

    def _record(self, row: sqlite3.Row) -> JobRecord:
        owner_id = row["owner_id"]
        job_id = row["job_id"]
        payload = self._decrypt_json(
            row["payload_nonce"],
            row["payload_ciphertext"],
            self._aad(owner_id, job_id, "payload"),
        )
        result = None
        if row["result_nonce"] is not None and row["result_ciphertext"] is not None:
            result = self._decrypt_json(
                row["result_nonce"],
                row["result_ciphertext"],
                self._aad(owner_id, job_id, "result"),
            )
        checkpoint = None
        if row["checkpoint_nonce"] is not None and row["checkpoint_ciphertext"] is not None:
            checkpoint = self._decrypt_json(row["checkpoint_nonce"], row["checkpoint_ciphertext"], self._aad(owner_id, job_id, "checkpoint"))
        return JobRecord(
            job_id=job_id,
            owner_id=owner_id,
            job_type=row["job_type"],
            status=row["status"],
            payload=payload,
            result=result,
            checkpoint=checkpoint,
            attempts=row["attempts"],
            max_attempts=row["max_attempts"],
            error_type=row["error_type"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            available_at=row["available_at"],
            lease_owner=row["lease_owner"],
            lease_expires_at=row["lease_expires_at"],
        )

    @staticmethod
    def _assert_worker_owns(
        row: sqlite3.Row | None, worker_id: str, now_text: str
    ) -> None:
        if (
            row is None
            or row["status"] != "running"
            or row["lease_owner"] != worker_id
            or row["lease_expires_at"] is None
            or row["lease_expires_at"] <= now_text
        ):
            raise JobQueueError("Worker does not own an active lease for this job.")

    def _decrypt_json(self, nonce: bytes, ciphertext: bytes, aad: bytes) -> Any:
        try:
            return json.loads(self._cipher.decrypt(nonce, ciphertext, aad).decode("utf-8"))
        except Exception:
            raise JobQueueConfigurationError(
                "Job queue authentication failed; check the encryption key and stored data."
            ) from None

    @staticmethod
    def _aad(owner_id: str, job_id: str, purpose: str) -> bytes:
        return f"cypher-jobs:v1:{owner_id}:{job_id}:{purpose}".encode("utf-8")

    @staticmethod
    def _json_bytes(value: Any, maximum: int, label: str) -> bytes:
        try:
            encoded = json.dumps(
                value, ensure_ascii=False, allow_nan=False, separators=(",", ":")
            ).encode("utf-8")
        except (TypeError, ValueError):
            raise ValueError(f"Job {label} must contain JSON-compatible values.") from None
        if len(encoded) > maximum:
            raise ValueError(f"Job {label} exceeds the size limit.")
        return encoded

    @staticmethod
    def _validate_token(value: str, label: str, maximum: int) -> None:
        if (
            not isinstance(value, str)
            or not value
            or len(value) > maximum
            or value.strip() != value
            or not re.fullmatch(r"[A-Za-z0-9_.:@-]+", value)
        ):
            raise ValueError(f"{label} is invalid.")

    @staticmethod
    def _format_time(value: datetime) -> str:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("available_at must be timezone-aware.")
        return value.astimezone(timezone.utc).isoformat()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        if self._database_path != ":memory:":
            Path(self._database_path).expanduser().resolve().parent.mkdir(
                parents=True, exist_ok=True
            )
        db = sqlite3.connect(self._database_path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            yield db
        finally:
            db.close()
