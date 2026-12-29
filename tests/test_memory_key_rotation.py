"""Tests for safe offline encrypted-data key rotation."""
import base64
import json
import sqlite3

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from backend.app.backup import verify_backup
from backend.app.memory_key_rotation import KeyRotationError, rotate_database_key


OLD = b"o" * 32
NEW = b"n" * 32


def _encoded(value):
    return base64.urlsafe_b64encode(value).decode()


def _aad(kind, owner, record, purpose=None):
    if kind == "memory":
        return f"cypher-memory:v1:{owner}:{record}".encode()
    if kind == "conversation":
        return f"cypher-conversation:v1:{owner}:{record}".encode()
    if kind == "job":
        return f"cypher-jobs:v1:{owner}:{record}:{purpose}".encode()
    if kind == "feedback":
        return f"cypher-feedback:v1:{owner}:{record}".encode()


def _insert_encrypted(db, table, id_col, record_id, owner, kind, nonce_col, cipher_col, payload, purpose=None):
    nonce = b"1" * 12
    ciphertext = AESGCM(OLD).encrypt(nonce, json.dumps(payload).encode(), _aad(kind, owner, record_id, purpose))
    db.execute(
        f'INSERT INTO "{table}" ("{id_col}", owner_id, "{nonce_col}", "{cipher_col}") VALUES (?, ?, ?, ?)',
        (record_id, owner, nonce, ciphertext),
    )


def _database(path, *, corrupt=False):
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE memories(memory_id TEXT PRIMARY KEY, owner_id TEXT, nonce BLOB, ciphertext BLOB)")
        db.execute("CREATE TABLE conversations(conversation_id TEXT PRIMARY KEY, owner_id TEXT, nonce BLOB, ciphertext BLOB)")
        db.execute("CREATE TABLE response_feedback(feedback_id TEXT PRIMARY KEY, owner_id TEXT, nonce BLOB, ciphertext BLOB)")
        db.execute("""CREATE TABLE agent_jobs(
            job_id TEXT PRIMARY KEY, owner_id TEXT, payload_nonce BLOB, payload_ciphertext BLOB,
            result_nonce BLOB, result_ciphertext BLOB, checkpoint_nonce BLOB, checkpoint_ciphertext BLOB
        )""")
        db.execute("""CREATE TABLE recurring_agent_schedules(
            schedule_id TEXT PRIMARY KEY, owner_id TEXT, payload_nonce BLOB, payload_ciphertext BLOB
        )""")
        _insert_encrypted(db, "memories", "memory_id", "m1", "u1", "memory", "nonce", "ciphertext", {"content":"remember", "tags":[]})
        _insert_encrypted(db, "conversations", "conversation_id", "c1", "u1", "conversation", "nonce", "ciphertext", [])
        _insert_encrypted(db, "response_feedback", "feedback_id", "f1", "u1", "feedback", "nonce", "ciphertext", {"note":"good"})
        job_nonce = b"2" * 12
        job_cipher = AESGCM(OLD).encrypt(job_nonce, json.dumps({"goal":"do work"}).encode(), _aad("job", "u1", "j1", "payload"))
        result_nonce = b"3" * 12
        result_cipher = AESGCM(OLD).encrypt(result_nonce, json.dumps({"ok":True}).encode(), _aad("job", "u1", "j1", "result"))
        checkpoint_nonce = b"4" * 12
        checkpoint_cipher = AESGCM(OLD).encrypt(checkpoint_nonce, json.dumps({"step":1}).encode(), _aad("job", "u1", "j1", "checkpoint"))
        if corrupt:
            job_cipher = b"invalid-ciphertext"
        db.execute("INSERT INTO agent_jobs VALUES(?,?,?,?,?,?,?,?)", ("j1","u1",job_nonce,job_cipher,result_nonce,result_cipher,checkpoint_nonce,checkpoint_cipher))
        sched_nonce = b"5" * 12
        sched_cipher = AESGCM(OLD).encrypt(sched_nonce, json.dumps({"goal":"repeat"}).encode(), _aad("job","u1","s1","recurring-payload"))
        db.execute("INSERT INTO recurring_agent_schedules VALUES(?,?,?,?)", ("s1","u1",sched_nonce,sched_cipher))


@pytest.fixture
def keys(monkeypatch):
    monkeypatch.setenv("CYPHER_MEMORY_KEY", _encoded(OLD))
    monkeypatch.setenv("CYPHER_MEMORY_NEW_KEY", _encoded(NEW))


def test_preflight_is_read_only_and_counts_every_encrypted_table(tmp_path, keys):
    path = tmp_path / "cypher.db"
    _database(path)
    with sqlite3.connect(path) as db:
        before = db.execute("SELECT ciphertext FROM memories").fetchone()[0]

    result = rotate_database_key(str(path))

    assert result["mode"] == "preflight"
    assert result["total_encrypted_records"] == 5
    assert result["tables"] == {
        "memories": 1, "conversations": 1, "response_feedback": 1,
        "agent_jobs": 1, "recurring_agent_schedules": 1,
    }
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT ciphertext FROM memories").fetchone()[0] == before


def test_apply_creates_verified_old_key_backup_and_rotates_all_rows(tmp_path, keys):
    path = tmp_path / "cypher.db"
    backup = tmp_path / "before-rotation.cypherbackup"
    _database(path)

    result = rotate_database_key(str(path), backup_path=str(backup), apply=True)

    assert result["mode"] == "applied"
    assert result["backup_verified"] is True
    assert result["total_encrypted_records"] == 5
    assert verify_backup(str(backup))["verified"] is True
    with sqlite3.connect(path) as db:
        nonce, ciphertext = db.execute("SELECT nonce, ciphertext FROM memories WHERE memory_id='m1'").fetchone()
        assert nonce != b"1" * 12
        assert AESGCM(NEW).decrypt(nonce, ciphertext, _aad("memory", "u1", "m1")).decode()
        with pytest.raises(Exception):
            AESGCM(OLD).decrypt(nonce, ciphertext, _aad("memory", "u1", "m1"))

    # A full read-only preflight with the new key proves every migrated table is readable.
    import os
    os.environ["CYPHER_MEMORY_KEY"] = _encoded(NEW)
    os.environ["CYPHER_MEMORY_NEW_KEY"] = _encoded(b"z" * 32)
    verified = rotate_database_key(str(path))
    assert verified["total_encrypted_records"] == 5


def test_corrupt_row_aborts_without_partial_database_migration(tmp_path, keys):
    path = tmp_path / "cypher.db"
    backup = tmp_path / "before-rotation.cypherbackup"
    _database(path, corrupt=True)
    with sqlite3.connect(path) as db:
        before = db.execute("SELECT payload_ciphertext FROM agent_jobs WHERE job_id='j1'").fetchone()[0]
        memory_before = db.execute("SELECT ciphertext FROM memories WHERE memory_id='m1'").fetchone()[0]

    with pytest.raises(KeyRotationError, match="Preflight failed"):
        rotate_database_key(str(path), backup_path=str(backup), apply=True)

    with sqlite3.connect(path) as db:
        assert db.execute("SELECT payload_ciphertext FROM agent_jobs WHERE job_id='j1'").fetchone()[0] == before
        assert db.execute("SELECT ciphertext FROM memories WHERE memory_id='m1'").fetchone()[0] == memory_before


def test_rejects_same_key_and_missing_backup_path(tmp_path, keys, monkeypatch):
    path = tmp_path / "cypher.db"
    _database(path)
    monkeypatch.setenv("CYPHER_MEMORY_NEW_KEY", _encoded(OLD))
    with pytest.raises(KeyRotationError, match="must differ"):
        rotate_database_key(str(path))
    monkeypatch.setenv("CYPHER_MEMORY_NEW_KEY", _encoded(NEW))
    with pytest.raises(KeyRotationError, match="required"):
        rotate_database_key(str(path), apply=True)
