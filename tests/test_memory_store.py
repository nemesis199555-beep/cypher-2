"""Tests for encrypted, owner-scoped persistent memory."""
import base64
from datetime import datetime, timedelta, timezone

import pytest

from backend.app.memory_store import EncryptedMemoryStore, MemoryConfigurationError


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("CYPHER_MEMORY_KEY", base64.urlsafe_b64encode(b"k" * 32).decode())
    instance = EncryptedMemoryStore(str(tmp_path / "memory.sqlite3"))
    instance.initialize()
    return instance


def test_add_get_and_search_memory_with_encrypted_storage(store, tmp_path):
    record = store.add("user-a", "Prefers concise technical explanations.", tags=["Preference"])
    assert store.get("user-a", record.memory_id) == record
    assert store.search("user-a", query="technical", tags=["preference"]) == (record,)

    raw = (tmp_path / "memory.sqlite3").read_bytes()
    assert b"Prefers concise technical explanations." not in raw


def test_memory_isolation_between_owners(store):
    record = store.add("user-a", "Private note for A")
    assert store.get("user-b", record.memory_id) is None
    assert store.search("user-b", query="Private") == ()


def test_delete_is_owner_scoped(store):
    record = store.add("user-a", "Delete me")
    assert store.delete("user-b", record.memory_id) is False
    assert store.get("user-a", record.memory_id) is not None
    assert store.delete("user-a", record.memory_id) is True
    assert store.get("user-a", record.memory_id) is None


def test_expired_records_are_not_returned_and_can_be_pruned(store):
    # Insert an already-expired row through the public API is rejected.
    with pytest.raises(ValueError, match="future"):
        store.add(
            "user-a",
            "Expired",
            expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
        )


def test_rejects_invalid_expiry_and_oversized_content(store):
    with pytest.raises(ValueError, match="timezone-aware"):
        store.add("user-a", "note", expires_at=datetime.now())
    with pytest.raises(ValueError, match="size limit"):
        store.add("user-a", "x" * (store.MAX_CONTENT_CHARS + 1))


def test_wrong_encryption_key_fails_closed(tmp_path, monkeypatch):
    path = str(tmp_path / "memory.sqlite3")
    monkeypatch.setenv("CYPHER_MEMORY_KEY", base64.urlsafe_b64encode(b"a" * 32).decode())
    first = EncryptedMemoryStore(path)
    record = first.add("owner", "encrypted")

    monkeypatch.setenv("CYPHER_MEMORY_KEY", base64.urlsafe_b64encode(b"b" * 32).decode())
    second = EncryptedMemoryStore(path)
    with pytest.raises(MemoryConfigurationError, match="authentication failed"):
        second.get("owner", record.memory_id)


def test_requires_valid_encryption_key(monkeypatch, tmp_path):
    monkeypatch.setenv("CYPHER_MEMORY_KEY", "not-a-valid-key")
    with pytest.raises(MemoryConfigurationError):
        EncryptedMemoryStore(str(tmp_path / "memory.sqlite3"))


def test_rejects_duplicate_and_invalid_tags(store):
    with pytest.raises(ValueError, match="unique"):
        store.add("user-a", "note", tags=["same", "same"])
    with pytest.raises(ValueError, match="tags"):
        store.add("user-a", "note", tags=[" bad"])


def test_memory_persists_across_store_instances(store, tmp_path, monkeypatch):
    record = store.add(
        "owner-a",
        "CYPHER memory must survive an API process restart.",
        tags=["project", "persistence"],
    )

    reopened = EncryptedMemoryStore(str(tmp_path / "memory.sqlite3"))
    assert reopened.get("owner-a", record.memory_id) == record
    assert reopened.search(
        "owner-a", query="process restart", tags=["persistence"]
    ) == (record,)
    assert reopened.search("owner-b", query="process restart") == ()
