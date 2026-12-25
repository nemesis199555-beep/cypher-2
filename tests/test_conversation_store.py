"""Tests for encrypted, owner-isolated chat conversation history."""
import base64
import pytest

from backend.app.conversation_store import (
    ConversationStoreError,
    EncryptedConversationStore,
)


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("CYPHER_MEMORY_KEY", base64.urlsafe_b64encode(b"c" * 32).decode())
    instance = EncryptedConversationStore(str(tmp_path / "conversations.sqlite3"))
    instance.initialize()
    return instance


def test_create_append_and_retrieve_conversation(store, tmp_path):
    conversation = store.create("owner-a")
    updated = store.append_turn(
        "owner-a", conversation.conversation_id, "Hello", "Hi there"
    )
    assert [item["role"] for item in updated.messages] == ["user", "assistant"]
    assert store.get("owner-a", conversation.conversation_id) == updated

    raw = (tmp_path / "conversations.sqlite3").read_bytes()
    assert b"Hello" not in raw
    assert b"Hi there" not in raw


def test_conversation_history_is_owner_scoped(store):
    conversation = store.create("owner-a")
    store.append_turn("owner-a", conversation.conversation_id, "private", "response")
    assert store.get("owner-b", conversation.conversation_id) is None
    with pytest.raises(LookupError):
        store.append_turn("owner-b", conversation.conversation_id, "x", "y")


def test_conversation_trims_to_maximum_messages(store):
    conversation = store.create("owner-a")
    for index in range(25):
        store.append_turn(
            "owner-a",
            conversation.conversation_id,
            f"user-{index}",
            f"assistant-{index}",
        )
    result = store.get("owner-a", conversation.conversation_id)
    assert len(result.messages) == store.MAX_MESSAGES
    assert result.messages[0]["content"] == "user-5"


def test_delete_conversation_is_owner_scoped(store):
    conversation = store.create("owner-a")
    assert store.delete("owner-b", conversation.conversation_id) is False
    assert store.delete("owner-a", conversation.conversation_id) is True
    assert store.get("owner-a", conversation.conversation_id) is None


def test_wrong_key_fails_closed(tmp_path, monkeypatch):
    path = str(tmp_path / "conversations.sqlite3")
    monkeypatch.setenv("CYPHER_MEMORY_KEY", base64.urlsafe_b64encode(b"a" * 32).decode())
    first = EncryptedConversationStore(path)
    conversation = first.create("owner")
    first.append_turn("owner", conversation.conversation_id, "hello", "world")

    monkeypatch.setenv("CYPHER_MEMORY_KEY", base64.urlsafe_b64encode(b"b" * 32).decode())
    second = EncryptedConversationStore(path)
    with pytest.raises(ConversationStoreError):
        second.get("owner", conversation.conversation_id)
