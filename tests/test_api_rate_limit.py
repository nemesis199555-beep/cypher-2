"""Persistent and API-level tests for owner-scoped request throttling."""
import base64
import sqlite3

import pytest
from fastapi.testclient import TestClient

from backend.app import main
from backend.app.api_rate_limit import consume_api_rate_limit, initialize_api_rate_limits
from backend.app.config import Settings


def test_rate_limit_is_atomic_scoped_and_expires(tmp_path):
    path = str(tmp_path / "limits.sqlite3")
    secret = "test-secret"
    initialize_api_rate_limits(path)
    assert consume_api_rate_limit(path, "owner-a", "chat", 2, 60, secret, now=100) is None
    assert consume_api_rate_limit(path, "owner-a", "chat", 2, 60, secret, now=101) is None
    assert consume_api_rate_limit(path, "owner-a", "chat", 2, 60, secret, now=102) == 58
    assert consume_api_rate_limit(path, "owner-b", "chat", 2, 60, secret, now=102) is None
    assert consume_api_rate_limit(path, "owner-a", "agent", 2, 60, secret, now=102) is None
    assert consume_api_rate_limit(path, "owner-a", "chat", 2, 60, secret, now=160) is None

    with sqlite3.connect(path) as db:
        keys = [row[0] for row in db.execute("SELECT bucket_key FROM api_rate_limits")]
    assert keys
    assert all("owner-a" not in key and "owner-b" not in key for key in keys)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CYPHER_MEMORY_KEY", base64.urlsafe_b64encode(b"r" * 32).decode())
    monkeypatch.delenv("CYPHER_MODEL_PROVIDERS", raising=False)
    monkeypatch.setattr(
        main,
        "settings",
        Settings(
            jwt_secret="integration-test-secret-long-enough-123456",
            jwt_issuer="cypher-test",
            jwt_audience="cypher-test-client",
            access_token_minutes=20,
            database_path=str(tmp_path / "cypher-rate-test.db"),
        ),
    )
    with TestClient(main.app) as test_client:
        yield test_client


def _register(client, email):
    response = client.post(
        "/v1/auth/register",
        json={"email": email, "password": "a-strong-password-123"},
    )
    assert response.status_code == 201
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_chat_rate_limit_is_enforced_per_authenticated_owner(client):
    owner_a = _register(client, "rate-a@example.com")
    owner_b = _register(client, "rate-b@example.com")

    for _ in range(10):
        # No model provider is configured, so these requests cannot incur provider cost.
        response = client.post("/v1/chat", headers=owner_a, json={"prompt": "hello"})
        assert response.status_code == 503

    blocked = client.post("/v1/chat", headers=owner_a, json={"prompt": "hello"})
    assert blocked.status_code == 429
    assert int(blocked.headers["Retry-After"]) > 0

    other_owner = client.post("/v1/chat", headers=owner_b, json={"prompt": "hello"})
    assert other_owner.status_code == 503


def test_invalid_or_missing_bearer_is_not_given_a_rate_limit_identity(client):
    response = client.post("/v1/chat", headers={"Authorization": "Bearer invalid"}, json={"prompt": "hello"})
    assert response.status_code == 401
