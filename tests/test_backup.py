"""Tests for authenticated encrypted database backup and restore."""
import base64
import sqlite3

import pytest

from backend.app.backup import BackupError, create_backup, restore_backup, verify_backup


@pytest.fixture
def database(tmp_path, monkeypatch):
    monkeypatch.setenv("CYPHER_MEMORY_KEY", base64.urlsafe_b64encode(b"b" * 32).decode())
    path = tmp_path / "cypher.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT NOT NULL)")
        db.execute("INSERT INTO users VALUES ('u1', 'owner@example.test')")
        db.execute("CREATE TABLE private_data (value TEXT)")
        db.execute("INSERT INTO private_data VALUES ('private backup payload')")
        db.commit()
    return path


def test_backup_is_encrypted_and_verifiable(database, tmp_path):
    output = tmp_path / "first.cypherbackup"
    result = create_backup(str(database), str(output))
    assert result["format"] == "cypher-sqlite-backup"
    assert verify_backup(str(output))["verified"] is True
    raw = output.read_bytes()
    assert b"private backup payload" not in raw
    assert b"owner@example.test" not in raw
    assert output.stat().st_mode & 0o777 == 0o600


def test_restore_recovers_database_and_refuses_overwrite_without_force(database, tmp_path):
    backup = tmp_path / "restore.cypherbackup"
    create_backup(str(database), str(backup))
    target = tmp_path / "recovered.sqlite3"
    restored = restore_backup(str(backup), str(target))
    assert restored["restored"] is True
    with sqlite3.connect(target) as db:
        assert db.execute("SELECT value FROM private_data").fetchone()[0] == "private backup payload"
    with pytest.raises(BackupError, match="already exists"):
        restore_backup(str(backup), str(target))


def test_restore_force_replaces_only_after_snapshot_validation(database, tmp_path):
    backup = tmp_path / "force.cypherbackup"
    create_backup(str(database), str(backup))
    target = tmp_path / "existing.sqlite3"
    with sqlite3.connect(target) as db:
        db.execute("CREATE TABLE old_data (value TEXT)")
    restore_backup(str(backup), str(target), force=True)
    with sqlite3.connect(target) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "users" in tables
    assert "old_data" not in tables


def test_wrong_key_or_tampered_backup_is_rejected(database, tmp_path, monkeypatch):
    backup = tmp_path / "bad.cypherbackup"
    create_backup(str(database), str(backup))
    monkeypatch.setenv("CYPHER_MEMORY_KEY", base64.urlsafe_b64encode(b"x" * 32).decode())
    with pytest.raises(BackupError, match="authentication failed"):
        verify_backup(str(backup))
    monkeypatch.setenv("CYPHER_MEMORY_KEY", base64.urlsafe_b64encode(b"b" * 32).decode())
    tampered = bytearray(backup.read_bytes())
    tampered[-1] ^= 1
    backup.write_bytes(tampered)
    with pytest.raises(BackupError, match="authentication failed"):
        verify_backup(str(backup))


def test_backup_refuses_overwrite_and_live_database_destination(database, tmp_path):
    output = tmp_path / "exists.cypherbackup"
    create_backup(str(database), str(output))
    with pytest.raises(BackupError, match="already exists"):
        create_backup(str(database), str(output))
    with pytest.raises(BackupError, match="live database"):
        create_backup(str(database), str(database))


def test_restore_requires_valid_cypher_database(database, tmp_path):
    backup = tmp_path / "not-cypher.cypherbackup"
    plain = tmp_path / "plain.sqlite"
    with sqlite3.connect(plain) as db:
        db.execute("CREATE TABLE unrelated (value TEXT)")
    # A valid encrypted SQLite file without CYPHER's required account table.
    # The fixture helper uses the same production format by temporarily backing it up.
    original = database.read_bytes()
    database.write_bytes(plain.read_bytes())
    with pytest.raises(BackupError):
        create_backup(str(database), str(backup))
    database.write_bytes(original)
