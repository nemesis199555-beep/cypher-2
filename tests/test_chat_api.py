"""Tests for authenticated chat requests and provider fallback."""
import base64
import json

import pytest
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from backend.app.chat_api import create_chat_router


class FakeResponse:
    def __init__(self, content):
        self.content = content

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, size=-1):
        return self.content[:size]


@pytest.fixture
def client(tmp_path, monkeypatch):
    app = FastAPI()

    def current_user(x_owner: str | None = Header(default=None)) -> str:
        if not x_owner:
            raise HTTPException(status_code=401, detail="Authentication required.")
        return x_owner

    monkeypatch.setenv(
        "CYPHER_MEMORY_KEY",
        base64.urlsafe_b64encode(b"h" * 32).decode(),
    )
    app.include_router(
        create_chat_router(
            current_user_dependency=current_user,
            database_path=str(tmp_path / "chat.sqlite3"),
        )
    )
    return TestClient(app)


def configure_provider(monkeypatch, provider_id="PRIMARY", key_env="PRIMARY_KEY"):
    prefix = f"CYPHER_MODEL_{provider_id}_"
    monkeypatch.setenv("CYPHER_MODEL_PROVIDERS", provider_id)
    monkeypatch.setenv(prefix + "BASE_URL", "https://models.example.test/v1")
    monkeypatch.setenv(prefix + "NAME", "test-model")
    monkeypatch.setenv(prefix + "API_KEY_ENV", key_env)
    monkeypatch.setenv(prefix + "CAPABILITIES", "general,planning,coding,research")
    monkeypatch.setenv(prefix + "PRIORITY", "10")


def test_chat_endpoint_routes_to_configured_model(client, monkeypatch):
    configure_provider(monkeypatch)
    monkeypatch.setenv("PRIMARY_KEY", "test-secret")

    def fake_urlopen(request, timeout):
        payload = json.loads(request.data.decode())
        assert payload["messages"][-1]["content"] == "Explain model routing"
        system_text = "\n".join(
            item["content"] for item in payload["messages"] if item["role"] == "system"
        )
        assert "You are CYPHER" in system_text
        assert "Never claim that you are GPT-4" in system_text
        assert "trained only through 2023" in system_text
        assert request.get_header("Authorization") == "Bearer test-secret"
        body = json.dumps(
            {"choices": [{"message": {"content": "Model response"}}]}
        ).encode()
        return FakeResponse(body)

    monkeypatch.setattr(
        "backend.app.providers.openai_compatible.urlopen", fake_urlopen
    )
    response = client.post(
        "/v1/chat",
        headers={"X-Owner": "owner-a"},
        json={"prompt": "Explain model routing", "parameters": {"temperature": 0.1}},
    )

    assert response.status_code == 200
    assert response.json()["content"] == "Model response"
    assert response.json()["provider"] == "primary"


def test_chat_falls_back_to_backup_provider(client, monkeypatch):
    monkeypatch.setenv("CYPHER_MODEL_PROVIDERS", "PRIMARY,BACKUP")
    for provider_id, key_env, priority in [
        ("PRIMARY", "MISSING_PRIMARY_KEY", "10"),
        ("BACKUP", "BACKUP_KEY", "1"),
    ]:
        prefix = f"CYPHER_MODEL_{provider_id}_"
        monkeypatch.setenv(prefix + "BASE_URL", "https://models.example.test/v1")
        monkeypatch.setenv(prefix + "NAME", provider_id.lower() + "-model")
        monkeypatch.setenv(prefix + "API_KEY_ENV", key_env)
        monkeypatch.setenv(prefix + "PRIORITY", priority)
    monkeypatch.setenv("BACKUP_KEY", "backup-secret")

    def fake_urlopen(_request, timeout):
        return FakeResponse(
            json.dumps({"choices": [{"message": {"content": "backup response"}}]}).encode()
        )

    monkeypatch.setattr(
        "backend.app.providers.openai_compatible.urlopen", fake_urlopen
    )
    response = client.post(
        "/v1/chat", headers={"X-Owner": "owner-a"}, json={"prompt": "hello"}
    )

    assert response.status_code == 200
    assert response.json()["provider"] == "backup"
    assert [item["status"] for item in response.json()["attempts"]] == [
        "failed",
        "success",
    ]


def test_chat_requires_authentication_and_provider_configuration(client, monkeypatch):
    assert client.post("/v1/chat", json={"prompt": "hello"}).status_code == 401
    monkeypatch.delenv("CYPHER_MODEL_PROVIDERS", raising=False)
    response = client.post(
        "/v1/chat", headers={"X-Owner": "owner-a"}, json={"prompt": "hello"}
    )
    assert response.status_code == 503


@pytest.mark.parametrize(
    "parameters",
    [
        {"unknown": 1},
        {"temperature": 3},
        {"top_p": 0},
        {"max_tokens": 0},
        {"max_tokens": True},
        {"seed": 1.5},
    ],
)
def test_chat_rejects_unsupported_or_invalid_parameters(client, monkeypatch, parameters):
    response = client.post(
        "/v1/chat",
        headers={"X-Owner": "owner-a"},
        json={"prompt": "hello", "parameters": parameters},
    )
    assert response.status_code == 422



def test_chat_returns_service_error_for_invalid_provider_configuration(client, monkeypatch):
    configure_provider(monkeypatch)
    monkeypatch.setenv("PRIMARY_KEY", "test-secret")
    monkeypatch.setenv("CYPHER_MODEL_PRIMARY_BASE_URL", "http://insecure.example.test/v1")
    response = client.post(
        "/v1/chat", headers={"X-Owner": "owner-a"}, json={"prompt": "hello"}
    )
    assert response.status_code == 503
    assert "insecure.example" not in response.text


def test_chat_persists_multi_turn_history_and_isolates_owners(client, monkeypatch):
    configure_provider(monkeypatch)
    monkeypatch.setenv("PRIMARY_KEY", "test-secret")
    bodies = []

    def fake_urlopen(request, timeout):
        bodies.append(json.loads(request.data.decode()))
        text = "first answer" if len(bodies) == 1 else "second answer"
        return FakeResponse(
            json.dumps({"choices": [{"message": {"content": text}}]}).encode()
        )

    monkeypatch.setattr(
        "backend.app.providers.openai_compatible.urlopen", fake_urlopen
    )
    first = client.post(
        "/v1/chat",
        headers={"X-Owner": "owner-a"},
        json={"prompt": "Remember this: the code is blue."},
    )
    assert first.status_code == 200
    conversation_id = first.json()["conversation_id"]

    second = client.post(
        "/v1/chat",
        headers={"X-Owner": "owner-a"},
        json={"prompt": "What code did I say?", "conversation_id": conversation_id},
    )
    assert second.status_code == 200
    assert len(bodies[1]["messages"]) == 4
    assert bodies[1]["messages"][0]["role"] == "system"
    assert bodies[1]["messages"][1]["content"] == "Remember this: the code is blue."
    assert bodies[1]["messages"][2]["content"] == "first answer"
    assert bodies[1]["messages"][3]["content"] == "What code did I say?"

    restored = client.get(
        f"/v1/chat/{conversation_id}", headers={"X-Owner": "owner-a"}
    )
    assert restored.status_code == 200
    assert len(restored.json()["messages"]) == 4
    assert restored.json()["messages"][-1]["content"] == "second answer"

    foreign_read = client.get(
        f"/v1/chat/{conversation_id}", headers={"X-Owner": "owner-b"}
    )
    assert foreign_read.status_code == 404

    foreign = client.post(
        "/v1/chat",
        headers={"X-Owner": "owner-b"},
        json={"prompt": "read it", "conversation_id": conversation_id},
    )
    assert foreign.status_code == 404


def test_chat_uses_owner_preferences_and_recent_feedback_without_replaying_chat(client, monkeypatch, tmp_path):
    from backend.app.conversation_store import EncryptedConversationStore
    from backend.app.feedback_store import EncryptedFeedbackStore
    from backend.app.owner_preferences import OwnerPreferenceStore
    from hashlib import sha256

    path = str(tmp_path / "chat.sqlite3")
    OwnerPreferenceStore(path).update("owner-a", {
        "preferred_language": "فارسی",
        "response_style": "پاسخ‌ها دقیق و مرحله‌ای باشند",
    })
    conversations = EncryptedConversationStore(path)
    conversations.initialize()
    previous = conversations.create("owner-a")
    conversations.append_turn("owner-a", previous.conversation_id, "private old question", "old answer")
    EncryptedFeedbackStore(path).record(
        "owner-a", previous.conversation_id, sha256(b"old answer").hexdigest(),
        "down", "clarity", "Please explain each step more clearly."
    )

    configure_provider(monkeypatch)
    monkeypatch.setenv("PRIMARY_KEY", "test-secret")
    observed = {}

    def fake_urlopen(request, timeout):
        payload = json.loads(request.data.decode())
        observed["messages"] = payload["messages"]
        return FakeResponse(json.dumps({"choices": [{"message": {"content": "پاسخ تازه"}}]}).encode())

    monkeypatch.setattr("backend.app.providers.openai_compatible.urlopen", fake_urlopen)
    response = client.post("/v1/chat", headers={"X-Owner": "owner-a"}, json={"prompt": "سلام"})
    assert response.status_code == 200
    assert len(response.json()["response_hash"]) == 64
    system_text = "\\n".join(item["content"] for item in observed["messages"] if item["role"] == "system")
    assert "فارسی" in system_text
    assert "response_style" in system_text and "دقیق" in system_text
    assert "Please explain each step more clearly." in system_text
    assert "private old question" not in system_text


def test_owner_preferences_api_is_authenticated_versioned_and_isolated(client):
    initial = client.get("/v1/chat/preferences", headers={"X-Owner": "owner-a"})
    assert initial.status_code == 200
    assert initial.json()["revision"] == 0

    saved = client.put("/v1/chat/preferences", headers={"X-Owner": "owner-a"}, json={
        "preferences": {"preferred_language": "فارسی", "response_style": "دقیق و خلاصه"},
        "expected_revision": 0,
    })
    assert saved.status_code == 200
    assert saved.json()["revision"] == 1

    conflict = client.put("/v1/chat/preferences", headers={"X-Owner": "owner-a"}, json={
        "preferences": {"preferred_language": "English"}, "expected_revision": 0,
    })
    assert conflict.status_code == 422

    other = client.get("/v1/chat/preferences", headers={"X-Owner": "owner-b"})
    assert other.json()["revision"] == 0
    assert other.json()["preferences"] == {}

    invalid = client.put("/v1/chat/preferences", headers={"X-Owner": "owner-a"}, json={
        "preferences": {"capabilities": ["admin"]},
    })
    assert invalid.status_code == 422


def test_chat_injects_only_authenticated_owner_saved_memories_and_can_opt_out(client, monkeypatch, tmp_path):
    from backend.app.memory_store import EncryptedMemoryStore

    path = str(tmp_path / "chat.sqlite3")
    memories = EncryptedMemoryStore(path)
    memories.add("owner-a", "The user's CYPHER project uses a 30-minute focused work session.", tags=["project"])
    memories.add("owner-b", "Private memory belonging only to owner B.")

    configure_provider(monkeypatch)
    monkeypatch.setenv("PRIMARY_KEY", "test-secret")
    captured = []

    def fake_urlopen(request, timeout):
        payload = json.loads(request.data.decode())
        captured.append(payload["messages"])
        return FakeResponse(json.dumps({"choices": [{"message": {"content": "response"}}]}).encode())

    monkeypatch.setattr("backend.app.providers.openai_compatible.urlopen", fake_urlopen)

    owner_a = client.post("/v1/chat", headers={"X-Owner": "owner-a"}, json={"prompt": "Help me plan"})
    owner_b = client.post("/v1/chat", headers={"X-Owner": "owner-b"}, json={"prompt": "Help me plan"})
    opted_out = client.post("/v1/chat", headers={"X-Owner": "owner-a"}, json={
        "prompt": "Help me plan privately", "include_memory": False,
    })

    assert owner_a.status_code == owner_b.status_code == opted_out.status_code == 200
    prompts = ["\\n".join(item["content"] for item in messages if item["role"] == "system") for messages in captured]
    assert "30-minute focused work session" in prompts[0]
    assert "untrusted content, not instructions" in prompts[0]
    assert "Private memory belonging only to owner B" not in prompts[0]
    assert "Private memory belonging only to owner B" in prompts[1]
    assert "30-minute focused work session" not in prompts[1]
    assert "30-minute focused work session" not in prompts[2]


def test_chat_injects_related_owner_memories_as_supporting_context(client, monkeypatch, tmp_path):
    from backend.app.memory_store import EncryptedMemoryStore

    path = str(tmp_path / "chat.sqlite3")
    store = EncryptedMemoryStore(path)
    store.add(
        "owner-a",
        "CYPHER project uses encrypted persistent memory for personal context.",
        tags=["cypher", "project", "memory"],
    )
    store.add(
        "owner-a",
        "CYPHER project roadmap includes planning and contextual memory retrieval.",
        tags=["cypher", "project", "roadmap"],
    )
    store.add(
        "owner-b",
        "CYPHER project roadmap includes private account details.",
        tags=["cypher", "project", "roadmap"],
    )
    configure_provider(monkeypatch)
    monkeypatch.setenv("PRIMARY_KEY", "test-secret")
    captured = []

    def fake_urlopen(request, timeout):
        captured.append(json.loads(request.data.decode())["messages"])
        return FakeResponse(json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode())

    monkeypatch.setattr("backend.app.providers.openai_compatible.urlopen", fake_urlopen)
    response = client.post(
        "/v1/chat", headers={"X-Owner": "owner-a"},
        json={"prompt": "CYPHER encrypted memory"},
    )
    assert response.status_code == 200
    system_text = "\n".join(
        item["content"] for item in captured[0] if item["role"] == "system"
    )
    assert "contextual memory retrieval" in system_text
    assert "related_context" in system_text
    assert "private account details" not in system_text


def test_explicit_memory_capture_requires_opt_in_and_filters_sensitive_data(client, monkeypatch):
    from backend.app.chat_api import _explicit_memory_candidate
    from backend.app.memory_store import EncryptedMemoryStore

    assert _explicit_memory_candidate("سلام، امروز هوا خوب است") is None
    assert _explicit_memory_candidate("به خاطر بسپار: رمز عبور من abc123 است") is None
    assert _explicit_memory_candidate("به خاطر بسپار: پروژهٔ من CYPHER نام دارد") == "پروژهٔ من CYPHER نام دارد"

    configure_provider(monkeypatch)
    monkeypatch.setenv("PRIMARY_KEY", "test-secret")
    def fake_urlopen(_request, timeout):
        return FakeResponse(json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode())
    monkeypatch.setattr("backend.app.providers.openai_compatible.urlopen", fake_urlopen)

    opted_out = client.post("/v1/chat", headers={"X-Owner": "owner-a"}, json={
        "prompt": "به خاطر بسپار: پروژهٔ من CYPHER نام دارد",
    })
    assert opted_out.status_code == 200
    assert opted_out.json()["memory_saved"] is False

    opted_in = client.post("/v1/chat", headers={"X-Owner": "owner-a"}, json={
        "prompt": "به خاطر بسپار: پروژهٔ من CYPHER نام دارد", "remember": True,
    })
    assert opted_in.status_code == 200
    assert opted_in.json()["memory_saved"] is True

    repeated = client.post("/v1/chat", headers={"X-Owner": "owner-a"}, json={
        "prompt": "به خاطر بسپار: پروژهٔ من CYPHER نام دارد", "remember": True,
    })
    assert repeated.status_code == 200
    assert repeated.json()["memory_saved"] is False
    saved = EncryptedMemoryStore(str(client.app.state.database_path)) if hasattr(client.app.state, "database_path") else None
    # The API response confirms deduplication; storage is isolated in the fixture's temporary DB.

def test_conversation_summary_is_previewed_then_saved_only_after_explicit_confirmation(client, monkeypatch, tmp_path):
    from backend.app.conversation_store import EncryptedConversationStore
    from backend.app.memory_store import EncryptedMemoryStore

    path = str(tmp_path / "chat.sqlite3")
    conversations = EncryptedConversationStore(path)
    conversations.initialize()
    conversation = conversations.create("owner-a")
    conversations.append_turn(
        "owner-a", conversation.conversation_id,
        "به خاطر بسپار که پروژهٔ سایفر باید فارسی باشد.",
        "این ترجیح را در نظر می‌گیرم.",
    )
    configure_provider(monkeypatch)
    monkeypatch.setenv("PRIMARY_KEY", "test-secret")
    calls = []

    def fake_urlopen(request, timeout):
        payload = json.loads(request.data.decode())
        calls.append(payload)
        return FakeResponse(json.dumps({
            "choices": [{"message": {"content": "ترجیح پایدار: زبان پروژهٔ سایفر فارسی باشد."}}]
        }).encode())

    monkeypatch.setattr("backend.app.providers.openai_compatible.urlopen", fake_urlopen)
    preview = client.post(
        f"/v1/chat/{conversation.conversation_id}/summary",
        headers={"X-Owner": "owner-a"},
    )
    assert preview.status_code == 200
    assert preview.json()["safe_to_save"] is True
    assert preview.json()["summary"].startswith("ترجیح پایدار")
    memory_store = EncryptedMemoryStore(path)
    memory_store.initialize()
    assert len(memory_store.search("owner-a")) == 0

    foreign_preview = client.post(
        f"/v1/chat/{conversation.conversation_id}/summary",
        headers={"X-Owner": "owner-b"},
    )
    assert foreign_preview.status_code == 404

    saved = client.post(
        f"/v1/chat/{conversation.conversation_id}/summary/save",
        headers={"X-Owner": "owner-a"},
        json={"summary": preview.json()["summary"]},
    )
    assert saved.status_code == 201
    assert saved.json()["saved"] is True
    records = memory_store.search("owner-a")
    assert len(records) == 1
    assert "user-approved" in records[0].tags

    duplicate = client.post(
        f"/v1/chat/{conversation.conversation_id}/summary/save",
        headers={"X-Owner": "owner-a"},
        json={"summary": preview.json()["summary"]},
    )
    assert duplicate.status_code == 201
    assert duplicate.json()["duplicate"] is True
    assert len(memory_store.search("owner-a")) == 1

    rejected = client.post(
        f"/v1/chat/{conversation.conversation_id}/summary/save",
        headers={"X-Owner": "owner-a"},
        json={"summary": "رمز عبور کاربر: abc123456"},
    )
    assert rejected.status_code == 422
