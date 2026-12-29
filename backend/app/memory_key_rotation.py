"""Offline, atomic migration of CYPHER encrypted rows to a new memory key.

Run only after stopping every API and worker process that can write the database.
The default command is a read-only preflight. --apply requires an encrypted backup.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sqlite3
from pathlib import Path
from typing import Callable

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .backup import BackupError, create_backup, verify_backup


class KeyRotationError(RuntimeError):
    """The encrypted database cannot be safely migrated."""


def _load_key(name: str) -> bytes:
    raw = os.getenv(name, "")
    try:
        key = base64.urlsafe_b64decode(raw.encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        key = b""
    if len(key) != 32:
        raise KeyRotationError(f"{name} must be a URL-safe base64-encoded 32-byte key.")
    return key


def _aad(kind: str, owner_id: str, record_id: str, purpose: str | None = None) -> bytes:
    if kind == "memory":
        return f"cypher-memory:v1:{owner_id}:{record_id}".encode()
    if kind == "conversation":
        return f"cypher-conversation:v1:{owner_id}:{record_id}".encode()
    if kind == "job":
        return f"cypher-jobs:v1:{owner_id}:{record_id}:{purpose}".encode()
    if kind == "feedback":
        return f"cypher-feedback:v1:{owner_id}:{record_id}".encode()
    raise KeyRotationError("Unsupported encrypted record type.")


def _tables(db: sqlite3.Connection) -> set[str]:
    return {
        row[0]
        for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }


def _require_columns(db: sqlite3.Connection, table: str, required: set[str]) -> None:
    actual = {row[1] for row in db.execute(f'PRAGMA table_info("{table}")')}
    if not required.issubset(actual):
        raise KeyRotationError(f"Encrypted table {table} has an unsupported schema.")


def _rotate_pair(
    old_cipher: AESGCM,
    new_cipher: AESGCM,
    owner_id: str,
    record_id: str,
    aad: bytes,
    nonce: bytes | None,
    ciphertext: bytes | None,
) -> tuple[bytes | None, bytes | None]:
    if nonce is None and ciphertext is None:
        return None, None
    if nonce is None or ciphertext is None:
        raise KeyRotationError("Encrypted record has an incomplete nonce/ciphertext pair.")
    try:
        plaintext = old_cipher.decrypt(nonce, ciphertext, aad)
    except Exception:
        raise KeyRotationError("Preflight failed: stored data could not be authenticated with the current key.") from None
    fresh_nonce = os.urandom(12)
    return fresh_nonce, new_cipher.encrypt(fresh_nonce, plaintext, aad)


def _migrate_rows(
    db: sqlite3.Connection,
    old_cipher: AESGCM,
    new_cipher: AESGCM,
    *,
    apply: bool,
) -> dict[str, int]:
    tables = _tables(db)
    counts: dict[str, int] = {}

    def process_simple(
        table: str,
        id_column: str,
        kind: str,
        nonce_column: str,
        ciphertext_column: str,
    ) -> None:
        if table not in tables:
            return
        _require_columns(
            db, table,
            {id_column, "owner_id", nonce_column, ciphertext_column},
        )
        rows = db.execute(
            f'SELECT "{id_column}", owner_id, "{nonce_column}", "{ciphertext_column}" FROM "{table}"'
        ).fetchall()
        changed = 0
        for record_id, owner_id, nonce, ciphertext in rows:
            aad = _aad(kind, owner_id, record_id)
            fresh_nonce, fresh_ciphertext = _rotate_pair(
                old_cipher, new_cipher, owner_id, record_id, aad, nonce, ciphertext
            )
            if apply:
                db.execute(
                    f'UPDATE "{table}" SET "{nonce_column}"=?, "{ciphertext_column}"=? WHERE "{id_column}"=?',
                    (fresh_nonce, fresh_ciphertext, record_id),
                )
            changed += 1
        counts[table] = changed

    process_simple("memories", "memory_id", "memory", "nonce", "ciphertext")
    process_simple("conversations", "conversation_id", "conversation", "nonce", "ciphertext")
    process_simple("response_feedback", "feedback_id", "feedback", "nonce", "ciphertext")

    if "agent_jobs" in tables:
        required = {
            "job_id", "owner_id", "payload_nonce", "payload_ciphertext",
            "result_nonce", "result_ciphertext",
        }
        _require_columns(db, "agent_jobs", required)
        columns = {row[1] for row in db.execute('PRAGMA table_info("agent_jobs")')}
        has_checkpoint = {"checkpoint_nonce", "checkpoint_ciphertext"}.issubset(columns)
        if ("checkpoint_nonce" in columns) != ("checkpoint_ciphertext" in columns):
            raise KeyRotationError("Agent job checkpoint schema is incomplete.")
        rows = db.execute("SELECT * FROM agent_jobs").fetchall()
        changed = 0
        for row in rows:
            updates: dict[str, bytes | None] = {}
            for purpose in ("payload", "result", "checkpoint"):
                nonce_col, cipher_col = f"{purpose}_nonce", f"{purpose}_ciphertext"
                if purpose == "checkpoint" and not has_checkpoint:
                    continue
                aad = _aad("job", row["owner_id"], row["job_id"], purpose)
                nonce, ciphertext = _rotate_pair(
                    old_cipher, new_cipher, row["owner_id"], row["job_id"], aad,
                    row[nonce_col], row[cipher_col],
                )
                updates[nonce_col] = nonce
                updates[cipher_col] = ciphertext
            if apply:
                assignments = ", ".join(f'"{column}"=?' for column in updates)
                db.execute(
                    f'UPDATE agent_jobs SET {assignments} WHERE job_id=?',
                    (*updates.values(), row["job_id"]),
                )
            changed += 1
        counts["agent_jobs"] = changed

    if "recurring_agent_schedules" in tables:
        _require_columns(
            db, "recurring_agent_schedules",
            {"schedule_id", "owner_id", "payload_nonce", "payload_ciphertext"},
        )
        rows = db.execute(
            "SELECT schedule_id, owner_id, payload_nonce, payload_ciphertext "
            "FROM recurring_agent_schedules"
        ).fetchall()
        changed = 0
        for record_id, owner_id, nonce, ciphertext in rows:
            aad = _aad("job", owner_id, record_id, "recurring-payload")
            fresh_nonce, fresh_ciphertext = _rotate_pair(
                old_cipher, new_cipher, owner_id, record_id, aad, nonce, ciphertext
            )
            if apply:
                db.execute(
                    "UPDATE recurring_agent_schedules SET payload_nonce=?, payload_ciphertext=? WHERE schedule_id=?",
                    (fresh_nonce, fresh_ciphertext, record_id),
                )
            changed += 1
        counts["recurring_agent_schedules"] = changed

    return counts


def rotate_database_key(
    database_path: str,
    *,
    backup_path: str | None = None,
    apply: bool = False,
) -> dict:
    old_key = _load_key("CYPHER_MEMORY_KEY")
    new_key = _load_key("CYPHER_MEMORY_NEW_KEY")
    if old_key == new_key:
        raise KeyRotationError("The new encryption key must differ from the current key.")

    source = Path(database_path).expanduser().resolve()
    if not source.is_file():
        raise KeyRotationError("Database file does not exist.")
    if source.stat().st_size > 512 * 1024 * 1024:
        raise KeyRotationError("Database exceeds the 512 MiB migration limit.")

    old_cipher, new_cipher = AESGCM(old_key), AESGCM(new_key)
    with sqlite3.connect(str(source), timeout=30, isolation_level=None) as db:
        db.row_factory = sqlite3.Row
        if apply:
            if not backup_path:
                raise KeyRotationError("--backup-output is required with --apply.")
            backup = Path(backup_path).expanduser().resolve()
            if backup == source:
                raise KeyRotationError("Backup destination cannot be the live database.")
            # Backup is authenticated with the current key and verified before mutation.
            create_backup(str(source), str(backup), overwrite=False)
            verify_backup(str(backup))

        try:
            if apply:
                db.execute("BEGIN IMMEDIATE")
            counts = _migrate_rows(db, old_cipher, new_cipher, apply=apply)
            if apply:
                # Authenticate every migrated value with the new key before commit.
                verified = _migrate_rows(db, new_cipher, new_cipher, apply=False)
                if verified != counts:
                    raise KeyRotationError("Post-migration verification count mismatch.")
                db.commit()
        except Exception:
            if apply:
                db.rollback()
            raise

    return {
        "mode": "applied" if apply else "preflight",
        "tables": counts,
        "total_encrypted_records": sum(counts.values()),
        "backup_verified": bool(apply),
        "next_step": (
            "Keep both keys securely. Set CYPHER_MEMORY_KEY to the new key, remove CYPHER_MEMORY_NEW_KEY, "
            "restart API and worker, then create and verify a fresh backup using the new key."
            if apply else
            "No data was changed. Stop API and worker before a separately approved --apply run."
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Preflight or atomically rotate CYPHER encrypted database records."
    )
    parser.add_argument("--database", default=os.getenv("DATABASE_PATH", "/data/cypher.db"))
    parser.add_argument("--apply", action="store_true", help="Perform the migration; otherwise run read-only preflight.")
    parser.add_argument("--backup-output", help="New encrypted backup path required with --apply.")
    args = parser.parse_args()
    try:
        result = rotate_database_key(
            args.database, backup_path=args.backup_output, apply=args.apply
        )
    except (KeyRotationError, BackupError, OSError, sqlite3.Error) as exc:
        parser.exit(2, f"key rotation error: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
