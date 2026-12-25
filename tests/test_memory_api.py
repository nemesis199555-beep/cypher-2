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
