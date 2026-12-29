"""Single-use account recovery codes for CYPHER accounts."""
from __future__ import annotations

import hashlib
import re
import secrets
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from typing import Callable

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from .auth_rate_limit import (
    clear_account_login_failures,
    login_retry_after,
    record_login_failure,
)


CODE_COUNT = 10
_CODE_RE = re.compile(r"^[A-F0-9]{32}$")


class RecoveryRequest(BaseModel):
    email: str = Field(min_length=5, max_length=254)
    code: str = Field(min_length=32, max_length=39)
    new_password: str = Field(min_length=12, max_length=256)


def _normalize_email(value: str) -> str:
    email = value.strip().lower()
    if email.count("@") != 1 or "." not in email.rsplit("@", 1)[-1]:
        return ""
    return email


def _normalize_code(value: str) -> str:
    normalized = value.replace("-", "").replace(" ", "").strip().upper()
    return normalized if _CODE_RE.fullmatch(normalized) else ""


def _digest(code: str) -> str:
    return hashlib.sha256(code.encode("ascii")).hexdigest()


def initialize_recovery_codes(db: sqlite3.Connection) -> None:
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS auth_recovery_codes (
            code_digest TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            created_at TEXT NOT NULL
        )
        """
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_auth_recovery_codes_user ON auth_recovery_codes(user_id)"
    )
    db.commit()


def create_recovery_router(
    current_user_dependency: Callable,
    database_path: Callable[[], str],
    jwt_secret: Callable[[], str],
) -> APIRouter:
    router = APIRouter()

    @router.post("/v1/auth/recovery-codes")
    def create_codes(user_id: str = Depends(current_user_dependency)) -> dict:
        codes = [secrets.token_hex(16).upper() for _ in range(CODE_COUNT)]
        created_at = datetime.now(timezone.utc).isoformat()
        with closing(_connect(database_path())) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM auth_recovery_codes WHERE user_id = ?", (user_id,))
            db.executemany(
                "INSERT INTO auth_recovery_codes(code_digest, user_id, created_at) VALUES (?, ?, ?)",
                [(_digest(code), user_id, created_at) for code in codes],
            )
            db.commit()
        formatted = ["-".join(code[i:i + 8] for i in range(0, 32, 8)) for code in codes]
        return {
            "codes": formatted,
            "count": len(formatted),
            "warning": "These codes are shown once. Store them offline; generating a new set invalidates the previous set.",
        }

    @router.post("/v1/auth/recover")
    def recover(payload: RecoveryRequest, request: Request) -> dict:
        email = _normalize_email(payload.email)
        code = _normalize_code(payload.code)
        client_ip = request.client.host if request.client else "unknown"
        if not email:
            email = "invalid@example.invalid"
        with closing(_connect(database_path())) as db:
            retry_after = login_retry_after(db, email, client_ip, jwt_secret())
            if retry_after is not None:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Too many recovery attempts. Try again later.",
                    headers={"Retry-After": str(retry_after)},
                )

            db.execute("BEGIN IMMEDIATE")
            user = db.execute(
                "SELECT id FROM users WHERE email = ?",
                (email,),
            ).fetchone()
            row = None
            if user is not None and code:
                row = db.execute(
                    "SELECT code_digest FROM auth_recovery_codes WHERE user_id = ? AND code_digest = ?",
                    (user["id"], _digest(code)),
                ).fetchone()

            if user is None or row is None:
                record_login_failure(db, email, client_ip, jwt_secret())
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Recovery details are invalid or unavailable.",
                )

            from .auth import hash_password
            new_hash = hash_password(payload.new_password)
            db.execute(
                "UPDATE users SET password_hash = ?, token_version = token_version + 1 WHERE id = ?",
                (new_hash, user["id"]),
            )
            db.execute("DELETE FROM auth_recovery_codes WHERE user_id = ?", (user["id"],))
            clear_account_login_failures(db, email, client_ip, jwt_secret())

        return {
            "status": "recovered",
            "message": "Password changed. Sign in again with the new password.",
        }

    return router


def _connect(path: str) -> sqlite3.Connection:
    if not isinstance(path, str) or not path:
        raise ValueError("A database path is required.")
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    return db
