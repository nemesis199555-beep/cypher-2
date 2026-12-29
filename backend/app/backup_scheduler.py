"""Periodic encrypted SQLite backups with verification and bounded retention."""
from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from .backup import BackupError, create_backup, verify_backup

logger = logging.getLogger(__name__)


class BackupScheduler:
    """Create one verified encrypted snapshot per interval in a persistent directory."""

    def __init__(
        self,
        database_path: str,
        backup_directory: str = "/data/backups",
        interval_seconds: int = 86_400,
        retention_count: int = 3,
    ) -> None:
        if isinstance(interval_seconds, bool) or not isinstance(interval_seconds, int) or interval_seconds < 60:
            raise ValueError("Backup interval must be at least 60 seconds.")
        if isinstance(retention_count, bool) or not isinstance(retention_count, int) or retention_count < 2:
            raise ValueError("Backup retention must keep at least two verified backups.")
        if not database_path:
            raise ValueError("A database path is required.")
        self.database_path = database_path
        self.backup_directory = Path(backup_directory).expanduser().resolve()
        self.interval_seconds = interval_seconds
        self.retention_count = retention_count
        self._stop = threading.Event()
        self._run_lock = threading.Lock()

    def run_once(self) -> dict:
        """Create, authenticate, then prune only verified backups beyond retention."""
        if not self._run_lock.acquire(blocking=False):
            raise BackupError("A scheduled backup is already running.")
        try:
            self.backup_directory.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            destination = self.backup_directory / f"cypher-{stamp}.cypherbackup"
            result = create_backup(self.database_path, str(destination))
            verified = verify_backup(str(destination))
            if not verified.get("verified"):
                raise BackupError("New backup did not pass verification.")
            self._prune_verified_backups()
            return {**result, "verified": True}
        finally:
            self._run_lock.release()

    def _prune_verified_backups(self) -> None:
        candidates: list[tuple[float, Path]] = []
        for path in self.backup_directory.glob("cypher-*.cypherbackup"):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                verify_backup(str(path))
                candidates.append((path.stat().st_mtime, path))
            except (BackupError, OSError):
                # Preserve corrupt/unreadable files for manual inspection.
                logger.warning("Skipping unverified backup during retention: %s", path.name)
        candidates.sort(key=lambda item: item[0], reverse=True)
        for _, path in candidates[self.retention_count:]:
            try:
                path.unlink()
                logger.info("Pruned old verified CYPHER backup: %s", path.name)
            except OSError:
                logger.exception("Could not prune old CYPHER backup: %s", path.name)

    def run_forever(self) -> None:
        """Back up immediately, then wait between attempts; failures do not kill the worker."""
        logger.info(
            "CYPHER backup scheduler starting; interval_seconds=%s retention=%s directory=%s",
            self.interval_seconds, self.retention_count, self.backup_directory,
        )
        while not self._stop.is_set():
            try:
                result = self.run_once()
                logger.info(
                    "CYPHER encrypted backup verified; bytes=%s created_at=%s",
                    result.get("backup_bytes"), result.get("created_at"),
                )
            except Exception:
                logger.exception("CYPHER scheduled backup failed; will retry next interval.")
            self._stop.wait(self.interval_seconds)

    def stop(self) -> None:
        self._stop.set()


def build_backup_scheduler() -> BackupScheduler:
    database_path = os.getenv("DATABASE_PATH", "/data/cypher.db")
    directory = os.getenv("CYPHER_BACKUP_DIRECTORY", "/data/backups")
    try:
        interval = int(os.getenv("CYPHER_BACKUP_INTERVAL_SECONDS", "86400"))
        retention = int(os.getenv("CYPHER_BACKUP_RETENTION_COUNT", "3"))
    except ValueError:
        raise RuntimeError("CYPHER backup interval and retention must be integers.") from None
    return BackupScheduler(database_path, directory, interval, retention)
