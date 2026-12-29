"""Persistent owner-scoped throttling for expensive authenticated API routes."""
from __future__ import annotations

import hashlib
import hmac
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass


@dataclass(frozen=True)
class RateLimit:
    bucket: str
    limit: int
    window_seconds: int


# Limits apply per authenticated owner, independent of client IP or proxy headers.
ROUTE_LIMITS = {
    ("POST", "/v1/chat"): RateLimit("chat", 10, 60),
    ("POST", "/v1/agent/run"): RateLimit("agent-run", 5, 60),
    ("POST", "/v1/agent/jobs"): RateLimit("agent-jobs", 10, 60),
    ("POST", "/v1/agent/jobs/recurring"): RateLimit("agent-recurring", 3, 60),
}


def initialize_api_rate_limits(database_path: str) -> None:
    with closing(_connect(database_path)) as db:
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS api_rate_limits (
                bucket_key TEXT PRIMARY KEY,
                window_started_at INTEGER NOT NULL,
                attempts INTEGER NOT NULL
            )
            """
        )
        db.commit()


def consume_api_rate_limit(
    database_path: str,
    owner_id: str,
    bucket: str,
    limit: int,
    window_seconds: int,
    secret: str,
    now: int | None = None,
) -> int | None:
    """Atomically consume one request; return retry seconds when over limit."""
    if not owner_id or not bucket or not secret:
        raise ValueError("A valid owner, bucket, and secret are required.")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("limit must be a positive integer.")
    if isinstance(window_seconds, bool) or not isinstance(window_seconds, int) or window_seconds < 1:
        raise ValueError("window_seconds must be a positive integer.")

    current = int(time.time()) if now is None else int(now)
    raw = f"{owner_id}:{bucket}".encode("utf-8")
    key = hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()

    with closing(_connect(database_path)) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT window_started_at, attempts FROM api_rate_limits WHERE bucket_key = ?",
            (key,),
        ).fetchone()

        if row is None or current - int(row["window_started_at"]) >= window_seconds:
            db.execute(
                """
                INSERT INTO api_rate_limits(bucket_key, window_started_at, attempts)
                VALUES (?, ?, 1)
                ON CONFLICT(bucket_key) DO UPDATE SET
                    window_started_at = excluded.window_started_at,
                    attempts = 1
                """,
                (key, current),
            )
            db.commit()
            return None

        elapsed = current - int(row["window_started_at"])
        if elapsed < 0:
            # Clock moved backwards: fail closed until the stored window expires.
            retry_after = window_seconds
            db.commit()
            return retry_after

        attempts = int(row["attempts"])
        if attempts >= limit:
            db.commit()
            return max(1, window_seconds - elapsed)

        db.execute(
            "UPDATE api_rate_limits SET attempts = attempts + 1 WHERE bucket_key = ?",
            (key,),
        )
        db.commit()
        return None


def _connect(database_path: str) -> sqlite3.Connection:
    if not isinstance(database_path, str) or not database_path:
        raise ValueError("A database path is required.")
    db = sqlite3.connect(database_path, timeout=10)
    db.row_factory = sqlite3.Row
    return db
