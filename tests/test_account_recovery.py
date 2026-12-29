"""Security and integration tests for one-time account recovery codes."""
import base64
import sqlite3

import pytest
from fastapi.testclient import TestClient

from backend.app import main
from backend.app.config import Settings


@pytest.fixture
def recovery_client(tmp_path, monkeypatch):
    monkeypatch.setenv("CYPHER_MEMORY_KEY", base64.urlsafe_b64encode(b"z" * 32).decode())
    monkeypatch.delenv("CYPHER_MODEL_PROVIDERS", raising=False)
    monkeypatch.setattr(
        main,
        "settings",
        Settings(
            jwt_secret="integration-test-secret-long-enough-123456",
            jwt_issuer="cypher-test",
            jwt_audience="cypher-test-client",
            access_token_minutes=20,
            database_path=str(tmp_path / "recovery-test.db"),
        ),
    )
    with TestClient(main.app) as client:
        yield client


def _register(client, email="recover@example.com"):
    response = client.post("/v1/auth/register", json={
        "email": email,
        "password": "old-strong-password-123",
    })
    assert response.status_code == 201
    return response.json()


def test_recovery_codes_are_one_time_and_revoke_existing_sessions(recovery_client):
    account = _register(recovery_client)
    headers = {"Authorization": f"Bearer {account['access_token']}"}
    issued = recovery_client.post("/v1/auth/recovery-codes", headers=headers)
    assert issued.status_code == 200
    codes = issued.json()["codes"]
    assert len(codes) == 10
    assert all(len(code.replace("-", "")) == 32 for code in codes)

    with sqlite3.connect(main.settings.database_path) as db:
        stored = db.execute("SELECT code_digest FROM auth_recovery_codes").fetchall()
    assert len(stored) == 10
    assert all(code.replace("-", "") not in row[0] for code in codes for row in stored)

    recovered = recovery_client.post("/v1/auth/recover", json={
        "email": account["email"],
        "code": codes[0],
        "new_password": "new-strong-password-456",
    })
    assert recovered.status_code == 200
    assert recovered.json()["status"] == "recovered"
    assert recovery_client.get("/v1/auth/me", headers=headers).status_code == 401

    login = recovery_client.post("/v1/auth/login", json={
        "email": account["email"],
        "password": "new-strong-password-456",
    })
    assert login.status_code == 200
    assert recovery_client.get("/v1/auth/me", headers={
        "Authorization": f"Bearer {login.json()['access_token']}"
    }).status_code == 200

    reused = recovery_client.post("/v1/auth/recover", json={
        "email": account["email"],
        "code": codes[1],
        "new_password": "another-strong-password-789",
    })
    assert reused.status_code == 400


def test_recovery_code_generation_replaces_previous_set(recovery_client):
    account = _register(recovery_client)
    headers = {"Authorization": f"Bearer {account['access_token']}"}
    first = recovery_client.post("/v1/auth/recovery-codes", headers=headers).json()["codes"]
    recovery_client.post("/v1/auth/recovery-codes", headers=headers)
    response = recovery_client.post("/v1/auth/recover", json={
        "email": account["email"],
        "code": first[0],
        "new_password": "new-strong-password-456",
    })
    assert response.status_code == 400


def test_recovery_failure_does_not_disclose_account_existence(recovery_client):
    known = recovery_client.post("/v1/auth/recover", json={
        "email": "recover@example.com",
        "code": "0" * 32,
        "new_password": "new-strong-password-456",
    })
    unknown = recovery_client.post("/v1/auth/recover", json={
        "email": "nobody@example.com",
        "code": "0" * 32,
        "new_password": "new-strong-password-456",
    })
    assert known.status_code == unknown.status_code == 400
    assert known.json()["detail"] == unknown.json()["detail"]


def test_recovery_requires_authentication_to_issue_codes(recovery_client):
    response = recovery_client.post("/v1/auth/recovery-codes")
    assert response.status_code == 401
