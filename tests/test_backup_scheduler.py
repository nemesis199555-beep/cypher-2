"""Tests for scheduled encrypted backups and retention."""
import base64
import os
import sqlite3

import pytest

from backend.app.backup import verify_backup
from backend.app.backup_scheduler import BackupScheduler


@pytest.fixture
def database(tmp_path, monkeypatch):
    monkeypatch.setenv("CYPHER_MEMORY_KEY", base64.urlsafe_b64encode(b"z" * 32).decode())
    path = tmp_path / "cypher.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT NOT NULL)")
        db.execute("INSERT INTO users VALUES ('owner-1', 'owner@example.test')")
    return path


def test_scheduler_creates_and_verifies_backup(database, tmp_path):
    scheduler = BackupScheduler(str(database), str(tmp_path / "backups"), 3600, 3)
    result = scheduler.run_once()
    path = tmp_path / "backups" / os.path.basename(result["path"])
    assert result["verified"] is True
    assert path.is_file()
    assert verify_backup(str(path))["verified"] is True
    assert path.stat().st_mode & 0o777 == 0o600


def test_scheduler_retains_only_newest_verified_backups(database, tmp_path):
    directory = tmp_path / "backups"
    scheduler = BackupScheduler(str(database), str(directory), 3600, 2)
    for index in range(4):
        result = scheduler.run_once()
        os.utime(result["path"], (1000 + index, 1000 + index))
    remaining = sorted(directory.glob("cypher-*.cypherbackup"))
    assert len(remaining) == 2
    assert verify_backup(str(remaining[-1]))["verified"] is True
    assert verify_backup(str(remaining[0]))["verified"] is True


def test_scheduler_preserves_unverified_files_during_retention(database, tmp_path):
    directory = tmp_path / "backups"
    scheduler = BackupScheduler(str(database), str(directory), 3600, 2)
    result = scheduler.run_once()
    corrupt = directory / "cypher-corrupt.cypherbackup"
    corrupt.write_bytes(b"not-a-backup")
    os.utime(result["path"], (1000, 1000))
    scheduler.run_once()
    assert corrupt.exists()


@pytest.mark.parametrize(
    "interval,retention",
    [(0, 3), (59, 3), (3600, 1), (True, 3), (3600, False)],
)
def test_scheduler_rejects_unsafe_settings(tmp_path, interval, retention):
    with pytest.raises(ValueError):
        BackupScheduler(str(tmp_path / "db.sqlite"), str(tmp_path / "backups"), interval, retention)
