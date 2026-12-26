"""Integration tests for the CYPHER authentication API."""
import base64

import pytest
from fastapi.testclient import TestClient

from backend.app import main
from backend.app.config import Settings


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "CYPHER_MEMORY_KEY",
        base64.urlsafe_b64encode(b"z" * 32).decode(),
    )
    monkeypatch.delenv("CYPHER_MODEL_PROVIDERS", raising=False)
    monkeypatch.setattr(
        main,
        "settings",
        Settings(
            jwt_secret="integration-test-secret-long-enough-123456",
            jwt_issuer="cypher-test",
            jwt_audience="cypher-test-client",
            access_token_minutes=20,
            database_path=str(tmp_path / "cypher-test.db"),
        ),
    )
    with TestClient(main.app) as test_client:
        yield test_client


def test_health_endpoint(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_register_login_and_current_user(client):
    credentials = {"email": "Owner@Example.com", "password": "a-strong-password-123"}

    registered = client.post("/v1/auth/register", json=credentials)
    assert registered.status_code == 201
    registration_data = registered.json()
    assert registration_data["email"] == "owner@example.com"
    assert registration_data["token_type"] == "bearer"

    token = registration_data["access_token"]
    current = client.get(
        "/v1/auth/me", headers={"Authorization": f"Bearer {token}"}
    )
    assert current.status_code == 200
    assert current.json()["user_id"] == registration_data["user_id"]

    logged_in = client.post(
        "/v1/auth/login",
        json={"email": "owner@example.com", "password": credentials["password"]},
    )
    assert logged_in.status_code == 200
    assert logged_in.json()["user_id"] == registration_data["user_id"]


def test_duplicate_registration_is_rejected(client):
    credentials = {"email": "owner@example.com", "password": "a-strong-password-123"}
    assert client.post("/v1/auth/register", json=credentials).status_code == 201
    duplicate = client.post("/v1/auth/register", json=credentials)
    assert duplicate.status_code == 409


def test_invalid_login_and_missing_bearer_are_rejected(client):
    credentials = {"email": "owner@example.com", "password": "a-strong-password-123"}
    client.post("/v1/auth/register", json=credentials)

    invalid_login = client.post(
        "/v1/auth/login",
        json={"email": credentials["email"], "password": "wrong-password-123"},
    )
    assert invalid_login.status_code == 401

    missing_token = client.get("/v1/auth/me")
    assert missing_token.status_code == 401



def test_authenticated_user_can_use_persistent_memory_endpoints(client):
    credentials = {"email": "memory@example.com", "password": "a-strong-password-123"}
    registered = client.post("/v1/auth/register", json=credentials)
    assert registered.status_code == 201
    token = registered.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    created = client.post(
        "/v1/memory",
        headers=headers,
        json={"content": "Remember the project name is CYPHER.", "tags": ["project"]},
    )
    assert created.status_code == 201
    memory_id = created.json()["memory_id"]

    fetched = client.get(f"/v1/memory/{memory_id}", headers=headers)
    assert fetched.status_code == 200
    assert fetched.json()["content"] == "Remember the project name is CYPHER."

    anonymous = client.get(f"/v1/memory/{memory_id}")
    assert anonymous.status_code == 401


def test_chat_route_is_mounted_and_requires_valid_account(client):
    anonymous = client.post("/v1/chat", json={"prompt": "hello"})
    assert anonymous.status_code == 401

    registered = client.post(
        "/v1/auth/register",
        json={"email": "chat@example.com", "password": "a-strong-password-123"},
    )
    token = registered.json()["access_token"]
    response = client.post(
        "/v1/chat",
        headers={"Authorization": f"Bearer {token}"},
        json={"prompt": "hello"},
    )
    assert response.status_code == 503
    assert response.json()["detail"] == "No configured model supports this task."


def test_agent_route_is_mounted_and_requires_valid_account(client):
    anonymous = client.post("/v1/agent/run", json={"goal": "hello"})
    assert anonymous.status_code == 401

    registered = client.post(
        "/v1/auth/register",
        json={"email": "agent@example.com", "password": "a-strong-password-123"},
    )
    token = registered.json()["access_token"]
    response = client.post(
        "/v1/agent/run",
        headers={"Authorization": f"Bearer {token}"},
        json={"goal": "hello"},
    )
    assert response.status_code == 503
    assert response.json()["detail"] == "No configured model supports agent planning."


def test_agent_job_routes_are_mounted_and_owner_authenticated(client):
    registered = client.post(
        "/v1/auth/register",
        json={"email": "jobs@example.com", "password": "a-strong-password-123"},
    )
    token = registered.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    created = client.post(
        "/v1/agent/jobs",
        headers=headers,
        json={"goal": "run this in the background"},
    )
    assert created.status_code == 202
    job_id = created.json()["job_id"]

    listed = client.get("/v1/agent/jobs", headers=headers)
    assert any(item["job_id"] == job_id for item in listed.json()["items"])
    assert client.get("/v1/agent/jobs").status_code == 401


def test_pwa_is_served_from_api_origin(client):
    root = client.get("/")
    assert root.status_code == 200
    assert "CYPHER" in root.text
    script = client.get("/app.js")
    assert script.status_code == 200
    assert "v1/agent/run" in script.text

def test_login_rate_limit_blocks_repeated_failures(client):
    credentials = {"email": "limit@example.com", "password": "a-strong-password-123"}
    assert client.post("/v1/auth/register", json=credentials).status_code == 201

    for _ in range(10):
        response = client.post(
            "/v1/auth/login",
            json={"email": credentials["email"], "password": "wrong-password-123"},
        )
        assert response.status_code == 401

    blocked = client.post("/v1/auth/login", json=credentials)
    assert blocked.status_code == 429
    assert int(blocked.headers["Retry-After"]) > 0



def test_authenticated_agent_job_runs_through_worker_and_persists_result(
    client, monkeypatch
):
    """Exercise auth -> API enqueue -> real worker dispatch -> persisted result."""
    from backend.app import worker_main

    registered = client.post(
        "/v1/auth/register",
        json={"email": "worker-e2e@example.com", "password": "a-strong-password-123"},
    )
    assert registered.status_code == 201
    token = registered.json()["access_token"]
    owner_id = registered.json()["user_id"]
    headers = {"Authorization": f"Bearer {token}"}

    created = client.post(
        "/v1/agent/jobs",
        headers=headers,
        json={"goal": "produce a deterministic integration result"},
    )
    assert created.status_code == 202
    job_id = created.json()["job_id"]
    assert created.json()["status"] == "queued"

    # Use the same isolated test database as the API; no production DB or model call.
    database_path = main.settings.database_path
    monkeypatch.setenv("DATABASE_PATH", database_path)
    monkeypatch.setenv("CYPHER_WORKER_ID", "api-worker-e2e")
    captured = {}

    def fake_agent(owner, goal, path, **kwargs):
        captured.update(owner_id=owner, goal=goal, database_path=path)
        assert kwargs["resume_from"] is None
        return {
            "status": "succeeded",
            "final_response": "Integration job completed.",
            "evaluation": {"status": "success", "score": 1.0},
        }

    monkeypatch.setattr(worker_main, "run_agent_goal", fake_agent)
    worker = worker_main.build_worker()
    assert worker.run_once() is True

    completed = client.get(f"/v1/agent/jobs/{job_id}", headers=headers)
    assert completed.status_code == 200
    assert completed.json()["status"] == "succeeded"
    assert completed.json()["result"]["final_response"] == "Integration job completed."
    assert captured == {
        "owner_id": owner_id,
        "goal": "produce a deterministic integration result",
        "database_path": database_path,
    }

    health = client.get("/health/worker")
    assert health.status_code == 200
    worker_rows = health.json()["workers"]
    worker_row = next(row for row in worker_rows if row["worker_id"] == "api-worker-e2e")
    assert worker_row["jobs_succeeded"] == 1
    assert worker_row["last_job_id"] == job_id
