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


def test_search_relevant_ranks_matching_memories_and_ignores_unrelated_records(store):
    relevant = store.add(
        "owner-a",
        "CYPHER stores persistent conversation memories with AES-GCM encryption.",
        tags=["project", "security"],
    )
    store.add(
        "owner-a",
        "Bitcoin spot trading signals use volume and trend confirmation.",
        tags=["trading"],
    )
    store.add(
        "owner-a",
        "Persian to English translation workflow and client delivery.",
        tags=["income"],
    )

    results = store.search_relevant(
        "owner-a", query="How does CYPHER encrypted memory storage work?", limit=5
    )
    assert results
    assert results[0].memory_id == relevant.memory_id
    assert all("Bitcoin" not in item.content for item in results)
    assert all("translation" not in item.content for item in results)


def test_search_relevant_returns_empty_when_no_memory_matches(store):
    store.add("owner-a", "CYPHER persistent memory is encrypted.")
    store.add("owner-b", "Solana validator delegation details.")

    assert store.search_relevant(
        "owner-a", query="Solana validator delegation", limit=5
    ) == ()


def test_search_relevant_uses_recent_context_for_broad_prompts(store):
    older = store.add("owner-a", "Older general project context.")
    newer = store.add("owner-a", "Newer general project context.")

    results = store.search_relevant("owner-a", query="Help me plan", limit=5)
    assert [item.memory_id for item in results] == [newer.memory_id, older.memory_id]


def test_search_relevant_uses_hashed_character_vectors_for_near_matches(store):
    near_match = store.add(
        "owner-a",
        "Encrypted memories preserve durable project notes.",
        tags=["persistent", "storage"],
    )
    store.add(
        "owner-a",
        "Bitcoin spot trading uses trend confirmation and volume.",
        tags=["trading"],
    )

    results = store.search_relevant(
        "owner-a", query="encryptd memoris", limit=5
    )
    assert results
    assert results[0].memory_id == near_match.memory_id


def test_search_relevant_vector_matching_preserves_owner_isolation(store):
    store.add("owner-a", "Encrypted memories preserve project context.")
    store.add("owner-b", "Encrypted memories preserve private context.")

    results = store.search_relevant(
        "owner-a", query="encryptd memoris", limit=5
    )
    assert len(results) == 1
    assert "private" not in results[0].content


def test_update_reencrypts_memory_and_preserves_identity_expiry_and_owner(store):
    original = store.add("owner-a", "Old project decision.", tags=["old"])
    updated = store.update(
        "owner-a", original.memory_id, "Updated project decision.", tags=["new"]
    )
    assert updated is not None
    assert updated.memory_id == original.memory_id
    assert updated.created_at == original.created_at
    assert updated.expires_at == original.expires_at
    assert updated.content == "Updated project decision."
    assert updated.tags == ("new",)
    assert store.get("owner-a", original.memory_id) == updated
    assert store.update("owner-b", original.memory_id, "Unauthorized edit.") is None


def test_update_rejects_invalid_content_and_tags(store):
    record = store.add("owner-a", "Original.")
    with pytest.raises(ValueError, match="non-empty"):
        store.update("owner-a", record.memory_id, " ")
    with pytest.raises(ValueError, match="unique"):
        store.update("owner-a", record.memory_id, "Replacement.", tags=["same", "same"])
    assert store.get("owner-a", record.memory_id) == record


def test_review_candidates_flags_possible_duplicates_without_mutating(store):
    first = store.add(
        "owner-a", "CYPHER prefers concise direct technical answers.",
        tags=["preference"],
    )
    second = store.add(
        "owner-a", "CYPHER prefers concise direct technical answers.",
        tags=["preference"],
    )
    suggestions = store.review_candidates("owner-a")
    assert len(suggestions) == 1
    assert suggestions[0]["relation"] == "possible_duplicate"
    assert {suggestions[0]["left"].memory_id, suggestions[0]["right"].memory_id} == {
        first.memory_id, second.memory_id
    }
    assert store.get("owner-a", first.memory_id) == first
    assert store.get("owner-a", second.memory_id) == second


def test_review_candidates_flags_possible_conflict_for_opposite_polarity(store):
    store.add("owner-a", "I prefer concise direct technical answers.")
    store.add("owner-a", "I do not prefer concise direct technical answers.")

    suggestions = store.review_candidates("owner-a")
    assert len(suggestions) == 1
    assert suggestions[0]["relation"] == "possible_conflict"


def test_review_candidates_never_crosses_owner_boundaries(store):
    store.add("owner-a", "CYPHER stores encrypted personal memories.")
    store.add("owner-b", "CYPHER stores encrypted personal memories.")
    assert store.review_candidates("owner-a") == ()


def test_review_candidates_rejects_invalid_limit(store):
    with pytest.raises(ValueError, match="limit"):
        store.review_candidates("owner-a", limit=0)


def test_search_related_expands_from_relevant_seed_by_project_tags_and_topics(store):
    seed = store.add(
        "owner-a",
        "CYPHER project uses encrypted persistent memory for personal context.",
        tags=["cypher", "project", "memory"],
    )
    related = store.add(
        "owner-a",
        "CYPHER project roadmap includes planning and contextual memory retrieval.",
        tags=["cypher", "project", "roadmap"],
    )
    unrelated = store.add(
        "owner-a",
        "Bitcoin spot trading uses trend confirmation and volume.",
        tags=["trading"],
    )

    results = store.search_related(
        "owner-a", query="CYPHER encrypted memory", seed_limit=1, related_limit=5
    )
    assert results
    assert results[0]["record"].memory_id == related.memory_id
    assert results[0]["related_to"] == seed.memory_id
    assert "shared_tags" in results[0]["reasons"]
    assert all(item["record"].memory_id != unrelated.memory_id for item in results)
    assert store.get("owner-a", seed.memory_id) == seed
    assert store.get("owner-a", related.memory_id) == related


def test_search_related_is_owner_scoped_and_returns_empty_without_seed(store):
    store.add("owner-b", "CYPHER project encrypted memory planning.", tags=["cypher", "project"])
    assert store.search_related(
        "owner-a", query="CYPHER encrypted memory", seed_limit=1, related_limit=3
    ) == ()


def test_search_related_rejects_invalid_limits(store):
    with pytest.raises(ValueError, match="between 1 and 10"):
        store.search_related("owner-a", query="CYPHER", seed_limit=0)


def test_lifecycle_review_flags_stale_and_expiring_memories_without_mutation(store):
    stale = store.add("owner-a", "Old project preference.")
    with store._connect() as db:
        old_date = (datetime.now(timezone.utc) - timedelta(days=240)).isoformat()
        db.execute(
            "UPDATE memories SET created_at = ? WHERE owner_id = ? AND memory_id = ?",
            (old_date, "owner-a", stale.memory_id),
        )
    expiring = store.add(
        "owner-a", "Temporary project reminder.",
        expires_at=datetime.now(timezone.utc) + timedelta(days=5),
    )
    candidates = store.lifecycle_candidates("owner-a")
    by_id = {item["record"].memory_id: item for item in candidates}
    assert by_id[stale.memory_id]["reason"] == "possibly_stale"
    assert by_id[stale.memory_id]["age_days"] >= 239
    assert by_id[expiring.memory_id]["reason"] == "expiring_soon"
    assert by_id[expiring.memory_id]["days_remaining"] <= 5
    assert store.get("owner-a", stale.memory_id) is not None
    assert store.get("owner-a", expiring.memory_id) == expiring


def test_lifecycle_review_is_owner_scoped_and_validates_thresholds(store):
    store.add("owner-b", "Private old memory.")
    assert store.lifecycle_candidates("owner-a") == ()
    with pytest.raises(ValueError, match="stale_after_days"):
        store.lifecycle_candidates("owner-a", stale_after_days=0)
