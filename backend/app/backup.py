"""Authenticated, encrypted SQLite snapshot backup and restore for CYPHER."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import sqlite3
import struct
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


MAGIC = b"CYPHERBK\x01"
AAD = b"cypher-sqlite-backup:v1"
MAX_BACKUP_BYTES = 512 * 1024 * 1024
MAX_METADATA_BYTES = 16_384


class BackupError(RuntimeError):
    """Backup creation, verification, or restoration failed."""


def _cipher_from_env(key_env: str = "CYPHER_MEMORY_KEY") -> tuple[AESGCM, str]:
    text = os.getenv(key_env, "")
    try:
        key = base64.urlsafe_b64decode(text.encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        key = b""
    if len(key) != 32:
        raise BackupError(f"{key_env} must be the existing URL-safe base64 32-byte encryption key.")
    return AESGCM(key), hashlib.sha256(key).hexdigest()[:16]


def _atomic_write(path: Path, content: bytes, *, overwrite: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and not overwrite:
        raise BackupError("Destination already exists; choose another path or use --force.")
    fd, temporary = tempfile.mkstemp(prefix=".cypher-backup-", dir=str(path.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        if not overwrite and path.exists():
            raise BackupError("Destination already exists; refusing to overwrite it.")
        os.replace(temporary, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _sqlite_snapshot(database_path: Path) -> bytes:
    if not database_path.is_file():
        raise BackupError("Database file does not exist.")
    fd, temporary = tempfile.mkstemp(prefix="cypher-snapshot-", suffix=".sqlite")
    os.close(fd)
    try:
        with sqlite3.connect(str(database_path), timeout=30) as source:
            with sqlite3.connect(temporary) as target:
                source.backup(target)
                check = target.execute("PRAGMA integrity_check").fetchone()
                if not check or check[0] != "ok":
                    raise BackupError("Source database failed SQLite integrity_check.")
        size = os.path.getsize(temporary)
        if size > MAX_BACKUP_BYTES:
            raise BackupError("Database exceeds the 512 MiB backup limit.")
        return Path(temporary).read_bytes()
    except sqlite3.Error:
        raise BackupError("Could not create a consistent SQLite snapshot.") from None
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def create_backup(database_path: str, output_path: str, *, overwrite: bool = False) -> dict:
    cipher, key_fingerprint = _cipher_from_env()
    source = Path(database_path).expanduser().resolve()
    destination = Path(output_path).expanduser().resolve()
    if source == destination:
        raise BackupError("Backup destination cannot be the live database path.")
    snapshot = _sqlite_snapshot(source)
    metadata = {
        "format": "cypher-sqlite-backup",
        "version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "database_sha256": hashlib.sha256(snapshot).hexdigest(),
        "database_bytes": len(snapshot),
        "key_fingerprint": key_fingerprint,
    }
    encoded_metadata = json.dumps(metadata, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if len(encoded_metadata) > MAX_METADATA_BYTES:
        raise BackupError("Backup metadata exceeds the size limit.")
    plaintext = struct.pack(">I", len(encoded_metadata)) + encoded_metadata + snapshot
    nonce = os.urandom(12)
    encrypted = MAGIC + nonce + cipher.encrypt(nonce, plaintext, AAD)
    _atomic_write(destination, encrypted, overwrite=overwrite)
    return {**metadata, "backup_bytes": len(encrypted), "path": str(destination)}


def _decrypt_backup(backup_path: Path) -> tuple[dict, bytes]:
    cipher, key_fingerprint = _cipher_from_env()
    try:
        size = backup_path.stat().st_size
        if size < len(MAGIC) + 12 + 16 + 4 or size > MAX_BACKUP_BYTES + MAX_METADATA_BYTES + 128:
            raise BackupError("Backup file size is invalid.")
        data = backup_path.read_bytes()
        if not data.startswith(MAGIC):
            raise BackupError("Backup format or version is not supported.")
        nonce = data[len(MAGIC):len(MAGIC) + 12]
        plaintext = cipher.decrypt(nonce, data[len(MAGIC) + 12:], AAD)
    except BackupError:
        raise
    except Exception:
        raise BackupError("Backup authentication failed; check the file and CYPHER_MEMORY_KEY.") from None
    if len(plaintext) < 4:
        raise BackupError("Backup payload is truncated.")
    metadata_size = struct.unpack(">I", plaintext[:4])[0]
    if metadata_size < 2 or metadata_size > MAX_METADATA_BYTES or len(plaintext) < 4 + metadata_size:
        raise BackupError("Backup metadata is invalid.")
    try:
        metadata = json.loads(plaintext[4:4 + metadata_size].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise BackupError("Backup metadata is invalid.") from None
    snapshot = plaintext[4 + metadata_size:]
    if (
        not isinstance(metadata, dict)
        or metadata.get("format") != "cypher-sqlite-backup"
        or metadata.get("version") != 1
        or metadata.get("key_fingerprint") != key_fingerprint
        or metadata.get("database_bytes") != len(snapshot)
        or metadata.get("database_sha256") != hashlib.sha256(snapshot).hexdigest()
    ):
        raise BackupError("Backup metadata, key fingerprint, or database checksum is invalid.")
    return metadata, snapshot


def verify_backup(backup_path: str) -> dict:
    metadata, snapshot = _decrypt_backup(Path(backup_path).expanduser())
    fd, temporary = tempfile.mkstemp(prefix="cypher-verify-", suffix=".sqlite")
    os.close(fd)
    try:
        Path(temporary).write_bytes(snapshot)
        with sqlite3.connect(temporary) as db:
            check = db.execute("PRAGMA integrity_check").fetchone()
            if not check or check[0] != "ok":
                raise BackupError("Backup database failed SQLite integrity_check.")
        return {**metadata, "verified": True}
    except sqlite3.Error:
        raise BackupError("Backup is not a valid SQLite database.") from None
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def restore_backup(
    backup_path: str,
    database_path: str,
    *,
    force: bool = False,
) -> dict:
    metadata, snapshot = _decrypt_backup(Path(backup_path).expanduser())
    destination = Path(database_path).expanduser().resolve()
    backup_source = Path(backup_path).expanduser().resolve()
    if destination == backup_source:
        raise BackupError("Restore destination cannot be the backup file.")
    if destination.exists() and not force:
        raise BackupError("Database already exists; use --force only after stopping API and worker.")
    destination.parent.mkdir(parents=True, exist_ok=True)

    # Validate the decrypted snapshot before touching the destination.
    fd, temporary = tempfile.mkstemp(prefix=".cypher-restore-", suffix=".sqlite", dir=str(destination.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(snapshot)
            stream.flush()
            os.fsync(stream.fileno())
        with sqlite3.connect(temporary) as db:
            check = db.execute("PRAGMA integrity_check").fetchone()
            if not check or check[0] != "ok":
                raise BackupError("Backup database failed SQLite integrity_check.")
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "users" not in tables:
                raise BackupError("Backup does not contain a CYPHER users table.")
        if destination.exists() and not force:
            raise BackupError("Database already exists; refusing to overwrite it.")
        os.replace(temporary, destination)
        try:
            os.chmod(destination, 0o600)
        except OSError:
            pass
    except sqlite3.Error:
        raise BackupError("Backup is not a valid CYPHER SQLite database.") from None
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
    return {"restored": True, "database_path": str(destination), "database_bytes": len(snapshot), "created_at": metadata["created_at"]}


def main() -> None:
    parser = argparse.ArgumentParser(description="Create, verify, or restore encrypted CYPHER database backups.")
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create")
    create.add_argument("--database", default=os.getenv("DATABASE_PATH", "./cypher.db"))
    create.add_argument("--output", required=True)
    create.add_argument("--force", action="store_true")
    verify = sub.add_parser("verify")
    verify.add_argument("--input", required=True)
    restore = sub.add_parser("restore")
    restore.add_argument("--input", required=True)
    restore.add_argument("--database", default=os.getenv("DATABASE_PATH", "./cypher.db"))
    restore.add_argument("--force", action="store_true")
    args = parser.parse_args()
    try:
        if args.command == "create":
            result = create_backup(args.database, args.output, overwrite=args.force)
        elif args.command == "verify":
            result = verify_backup(args.input)
        else:
            result = restore_backup(args.input, args.database, force=args.force)
    except (BackupError, OSError) as exc:
        parser.exit(2, f"backup error: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
