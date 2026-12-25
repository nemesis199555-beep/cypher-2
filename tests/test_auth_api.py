"""Integration tests for the CYPHER authentication API."""
import pytest
from fastapi.testclient import TestClient

from backend.app import main
from backend.app.config import Settings


@pytest.fixture
def client(tmp_path, monkeypatch):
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
