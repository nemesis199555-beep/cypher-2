"""HTTP tests for authenticated, owner-scoped memory endpoints."""
import base64

import pytest
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from backend.app.memory_api import create_memory_router


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "CYPHER_MEMORY_KEY",
        base64.urlsafe_b64encode(b"m" * 32).decode(),
    )
    app = FastAPI()

    def current_user(x_owner: str | None = Header(default=None)) -> str:
        if not x_owner:
            raise HTTPException(status_code=401, detail="Authentication required.")
        return x_owner

    app.include_router(
        create_memory_router(
            current_user_dependency=current_user,
            database_path=str(tmp_path / "memory-api.sqlite3"),
        )
    )
    return TestClient(app)


def test_memory_crud_and_owner_isolation(client):
    created = client.post(
        "/v1/memory",
        headers={"X-Owner": "owner-a"},
        json={"content": "My preferred language is Persian.", "tags": ["profile"]},
    )
    assert created.status_code == 201
    memory = created.json()
    memory_id = memory["memory_id"]

    fetched = client.get(
        f"/v1/memory/{memory_id}", headers={"X-Owner": "owner-a"}
    )
    assert fetched.status_code == 200
    assert fetched.json()["content"] == "My preferred language is Persian."

    other_owner = client.get(
        f"/v1/memory/{memory_id}", headers={"X-Owner": "owner-b"}
    )
    assert other_owner.status_code == 404

    searched = client.get(
        "/v1/memory",
        headers={"X-Owner": "owner-a"},
        params={"query": "persian", "tags": "profile"},
    )
    assert len(searched.json()["items"]) == 1

    deleted = client.delete(
        f"/v1/memory/{memory_id}", headers={"X-Owner": "owner-a"}
    )
    assert deleted.status_code == 204
    assert client.get(
        f"/v1/memory/{memory_id}", headers={"X-Owner": "owner-a"}
    ).status_code == 404


def test_memory_requires_authentication(client):
    response = client.get("/v1/memory")
    assert response.status_code == 401


def test_memory_returns_service_unavailable_without_encryption_key(client, monkeypatch):
    monkeypatch.delenv("CYPHER_MEMORY_KEY", raising=False)
    response = client.get("/v1/memory", headers={"X-Owner": "owner-a"})
    assert response.status_code == 503


def test_memory_validation_errors_are_client_errors(client):
    response = client.post(
        "/v1/memory",
        headers={"X-Owner": "owner-a"},
        json={"content": "", "tags": []},
    )
    assert response.status_code == 422


def test_memory_update_endpoint_is_authenticated_and_owner_scoped(client):
    created = client.post(
        "/v1/memory",
        headers={"X-Owner": "owner-a"},
        json={"content": "Original memory", "tags": ["old"]},
    )
    memory_id = created.json()["memory_id"]
    updated = client.put(
        f"/v1/memory/{memory_id}",
        headers={"X-Owner": "owner-a"},
        json={"content": "Corrected memory", "tags": ["current"]},
    )
    assert updated.status_code == 200
    assert updated.json()["content"] == "Corrected memory"
    assert updated.json()["tags"] == ["current"]
    assert client.put(
        f"/v1/memory/{memory_id}",
        headers={"X-Owner": "owner-b"},
        json={"content": "Attempted takeover", "tags": []},
    ).status_code == 404
    assert client.get(
        f"/v1/memory/{memory_id}", headers={"X-Owner": "owner-a"}
    ).json()["content"] == "Corrected memory"


def test_memory_update_rejects_invalid_payload(client):
    created = client.post(
        "/v1/memory", headers={"X-Owner": "owner-a"},
        json={"content": "Original", "tags": []},
    )
    response = client.put(
        f"/v1/memory/{created.json()['memory_id']}",
        headers={"X-Owner": "owner-a"},
        json={"content": "", "tags": []},
    )
    assert response.status_code == 422


def test_memory_review_endpoint_returns_suggestions_without_mutating(client):
    headers = {"X-Owner": "owner-a"}
    first = client.post(
        "/v1/memory", headers=headers,
        json={"content": "CYPHER prefers concise direct technical answers.", "tags": ["preference"]},
    ).json()
    second = client.post(
        "/v1/memory", headers=headers,
        json={"content": "CYPHER prefers concise direct technical answers.", "tags": ["preference"]},
    ).json()

    response = client.get("/v1/memory/review", headers=headers)
    assert response.status_code == 200
    assert response.json()["items"][0]["relation"] == "possible_duplicate"
    assert client.get(
        f"/v1/memory/{first['memory_id']}", headers=headers
    ).json()["content"] == first["content"]
    assert client.get(
        f"/v1/memory/{second['memory_id']}", headers=headers
    ).json()["content"] == second["content"]


def test_memory_review_endpoint_requires_authentication(client):
    assert client.get("/v1/memory/review").status_code == 401


def test_memory_lifecycle_review_endpoint_is_authenticated_and_read_only(client):
    headers = {"X-Owner": "owner-a"}
    created = client.post(
        "/v1/memory", headers=headers,
        json={"content": "Temporary reminder", "tags": []},
    ).json()
    response = client.get("/v1/memory/lifecycle-review", headers=headers)
    assert response.status_code == 200
    assert response.json() == {"items": []}
    assert client.get(
        f"/v1/memory/{created['memory_id']}", headers=headers
    ).status_code == 200
    assert client.get("/v1/memory/lifecycle-review").status_code == 401


def test_memory_lifecycle_review_validates_thresholds(client):
    response = client.get(
        "/v1/memory/lifecycle-review",
        headers={"X-Owner": "owner-a"},
        params={"stale_after_days": 0},
    )
    assert response.status_code == 422
