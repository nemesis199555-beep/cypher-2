"""Security and integration tests for one-time account recovery codes."""
import sqlite3

from backend.app import main


def _register(client, email="recover@example.com"):
    response = client.post("/v1/auth/register", json={
        "email": email,
        "password": "old-strong-password-123",
    })
    assert response.status_code == 201
    return response.json()


def test_recovery_codes_are_one_time_and_revoke_existing_sessions(client):
    account = _register(client)
    headers = {"Authorization": f"Bearer {account['access_token']}"}

    issued = client.post("/v1/auth/recovery-codes", headers=headers)
    assert issued.status_code == 200
    codes = issued.json()["codes"]
    assert len(codes) == 10
    assert all(len(code.replace("-", "")) == 32 for code in codes)

    database = main.settings.database_path
    with sqlite3.connect(database) as db:
        stored = db.execute("SELECT code_digest FROM auth_recovery_codes").fetchall()
    assert len(stored) == 10
    assert all(code.replace("-", "") not in row[0] for code in codes for row in stored)

    recovered = client.post("/v1/auth/recover", json={
        "email": account["email"],
        "code": codes[0],
        "new_password": "new-strong-password-456",
    })
    assert recovered.status_code == 200
    assert recovered.json()["status"] == "recovered"

    # Recovery increments token_version, invalidating every previous bearer token.
    assert client.get("/v1/auth/me", headers=headers).status_code == 401
    login = client.post("/v1/auth/login", json={
        "email": account["email"],
        "password": "new-strong-password-456",
    })
    assert login.status_code == 200
    assert client.get("/v1/auth/me", headers={
        "Authorization": f"Bearer {login.json()['access_token']}"
    }).status_code == 200

    # All remaining codes are revoked after a successful recovery.
    reused = client.post("/v1/auth/recover", json={
        "email": account["email"],
        "code": codes[1],
        "new_password": "another-strong-password-789",
    })
    assert reused.status_code == 400


def test_recovery_code_generation_replaces_previous_set(client):
    account = _register(client)
    headers = {"Authorization": f"Bearer {account['access_token']}"}
    first = client.post("/v1/auth/recovery-codes", headers=headers).json()["codes"]
    second = client.post("/v1/auth/recovery-codes", headers=headers).json()["codes"]
    response = client.post("/v1/auth/recover", json={
        "email": account["email"],
        "code": first[0],
        "new_password": "new-strong-password-456",
    })
    assert response.status_code == 400
    assert len(second) == 10


def test_recovery_failure_does_not_disclose_account_existence(client):
    known = client.post("/v1/auth/recover", json={
        "email": "recover@example.com",
        "code": "0" * 32,
        "new_password": "new-strong-password-456",
    })
    unknown = client.post("/v1/auth/recover", json={
        "email": "nobody@example.com",
        "code": "0" * 32,
        "new_password": "new-strong-password-456",
    })
    assert known.status_code == unknown.status_code == 400
    assert known.json()["detail"] == unknown.json()["detail"]


def test_recovery_requires_authentication_to_issue_codes(client):
    response = client.post("/v1/auth/recovery-codes")
    assert response.status_code == 401
