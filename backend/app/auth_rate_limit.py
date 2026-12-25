"""Persistent login throttling for the CYPHER authentication API.

Buckets are keyed with HMACs so raw client IPs and email addresses are not
stored in the rate-limit table. Only failed authentication attempts are counted.
"""
from __future__ import annotations

import hashlib
import hmac
import sqlite3
import time

WINDOW_SECONDS = 15 * 60
MAX_IP_FAILURES = 30
MAX_ACCOUNT_FAILURES = 20
MAX_ACCOUNT_IP_FAILURES = 10


def initialize_login_rate_limits(db: sqlite3.Connection) -> None:
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS auth_login_limits (
            bucket_key TEXT PRIMARY KEY,
            window_started_at INTEGER NOT NULL,
            attempts INTEGER NOT NULL
        )
        """
    )
    db.commit()


def _key(secret: str, value: str) -> str:
    return hmac.new(secret.encode("utf-8"), value.encode("utf-8"), hashlib.sha256).hexdigest()


def _buckets(email: str, client_ip: str, secret: str) -> tuple[tuple[str, int], ...]:
    return (
        (_key(secret, "ip:" + client_ip), MAX_IP_FAILURES),
        (_key(secret, "account:" + email), MAX_ACCOUNT_FAILURES),
        (_key(secret, "account-ip:" + email + ":" + client_ip), MAX_ACCOUNT_IP_FAILURES),
    )


def login_retry_after(
    db: sqlite3.Connection,
    email: str,
    client_ip: str,
    secret: str,
    now: int | None = None,
) -> int | None:
    """Return seconds until retry is allowed, or None when no bucket is blocked."""
    current = int(time.time()) if now is None else now
    retry_after = 0
    for bucket_key, limit in _buckets(email, client_ip, secret):
        row = db.execute(
            "SELECT window_started_at, attempts FROM auth_login_limits WHERE bucket_key = ?",
            (bucket_key,),
        ).fetchone()
        if row is None:
            continue
        elapsed = current - int(row["window_started_at"])
        if 0 <= elapsed < WINDOW_SECONDS and int(row["attempts"]) >= limit:
            retry_after = max(retry_after, WINDOW_SECONDS - elapsed)
    return retry_after or None


def record_login_failure(
    db: sqlite3.Connection,
    email: str,
    client_ip: str,
    secret: str,
    now: int | None = None,
) -> None:
    current = int(time.time()) if now is None else now
    for bucket_key, _limit in _buckets(email, client_ip, secret):
        row = db.execute(
            "SELECT window_started_at, attempts FROM auth_login_limits WHERE bucket_key = ?",
            (bucket_key,),
        ).fetchone()
        if row is None or current - int(row["window_started_at"]) >= WINDOW_SECONDS:
            db.execute(
                """
                INSERT INTO auth_login_limits (bucket_key, window_started_at, attempts)
                VALUES (?, ?, 1)
                ON CONFLICT(bucket_key) DO UPDATE SET
                    window_started_at = excluded.window_started_at,
                    attempts = 1
                """,
                (bucket_key, current),
            )
        else:
            db.execute(
                "UPDATE auth_login_limits SET attempts = attempts + 1 WHERE bucket_key = ?",
                (bucket_key,),
            )
    db.commit()


def clear_account_login_failures(
    db: sqlite3.Connection,
    email: str,
    client_ip: str,
    secret: str,
) -> None:
    account_keys = [bucket_key for bucket_key, _limit in _buckets(email, client_ip, secret)[1:]]
    db.executemany(
        "DELETE FROM auth_login_limits WHERE bucket_key = ?",
        ((bucket_key,) for bucket_key in account_keys),
    )
    db.commit()
