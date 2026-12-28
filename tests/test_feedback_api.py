"""Tests for encrypted, owner-scoped assistant response feedback."""
import base64
from hashlib import sha256

import pytest
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from backend.app.chat_api import create_chat_router
from backend.app.conversation_store import EncryptedConversationStore
from backend.app.feedback_store import EncryptedFeedbackStore


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CYPHER_MEMORY_KEY", base64.urlsafe_b64encode(b"f" * 32).decode())
    app = FastAPI()

    def current_user(x_owner: str | None = Header(default=None)) -> str:
        if not x_owner:
            raise HTTPException(status_code=401, detail="Authentication required.")
        return x_owner

    path = str(tmp_path / "feedback.sqlite3")
    app.include_router(create_chat_router(current_user_dependency=current_user, database_path=path))
    conversation = EncryptedConversationStore(path)
    conversation.initialize()
    created = conversation.create("owner-a")
    conversation.append_turn("owner-a", created.conversation_id, "question", "answer worth rating")
    return TestClient(app), path, created.conversation_id


def test_feedback_is_authenticated_and_bound_to_owned_response(client):
    http, _path, conversation_id = client
    digest = sha256(b"answer worth rating").hexdigest()
    body = {"conversation_id": conversation_id, "response_hash": digest, "rating": "down",
            "category": "clarity", "note": "Please explain the steps more clearly."}

    assert http.post("/v1/chat/feedback", json=body).status_code == 401
    foreign = http.post("/v1/chat/feedback", headers={"X-Owner": "owner-b"}, json=body)
    assert foreign.status_code == 404

    saved = http.post("/v1/chat/feedback", headers={"X-Owner": "owner-a"}, json=body)
    assert saved.status_code == 201
    assert saved.json()["rating"] == "down"
    duplicate = http.post("/v1/chat/feedback", headers={"X-Owner": "owner-a"}, json=body)
    assert duplicate.status_code == 409


def test_feedback_rejects_unverified_response_and_invalid_category(client):
    http, _path, conversation_id = client
    wrong = {"conversation_id": conversation_id, "response_hash": sha256(b"not in chat").hexdigest(), "rating": "up"}
    assert http.post("/v1/chat/feedback", headers={"X-Owner": "owner-a"}, json=wrong).status_code == 404
    wrong["response_hash"] = sha256(b"answer worth rating").hexdigest()
    wrong["category"] = "grant-admin"
    assert http.post("/v1/chat/feedback", headers={"X-Owner": "owner-a"}, json=wrong).status_code == 422


def test_feedback_notes_are_encrypted_and_owner_scoped(client):
    _http, path, _conversation_id = client
    store = EncryptedFeedbackStore(path)
    digest = sha256(b"response").hexdigest()
    store.record("owner-a", "conversation-1", digest, "down", "tone", "Use a more neutral tone.")
    context = store.recent_context("owner-a")
    assert context["counts"] == {"down": 1}
    assert context["recent"][0]["note"] == "Use a more neutral tone."
    assert store.recent_context("owner-b") == {"counts": {}, "recent": []}

    import sqlite3
    with sqlite3.connect(path) as db:
        raw = db.execute("SELECT ciphertext FROM response_feedback").fetchone()[0]
    assert b"Use a more neutral tone." not in raw
