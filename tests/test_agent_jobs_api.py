"""Tests for the authenticated background agent job API."""
import base64

import pytest
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from backend.app.agent_jobs_api import create_agent_jobs_router


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CYPHER_MEMORY_KEY", base64.urlsafe_b64encode(b"j" * 32).decode())
    app = FastAPI()

    def current_user(x_owner: str | None = Header(default=None)) -> str:
        if not x_owner:
            raise HTTPException(status_code=401, detail="Authentication required.")
        return x_owner

    database_path = str(tmp_path / "jobs-api.sqlite3")
    app.state.database_path = database_path
    app.include_router(
        create_agent_jobs_router(
            current_user_dependency=current_user,
            database_path=database_path,
        )
    )
    return TestClient(app)


def test_submit_list_get_and_cancel_job(client):
    created = client.post(
        "/v1/agent/jobs",
        headers={"X-Owner": "owner-a"},
        json={"goal": "Research this topic", "max_attempts": 2},
    )
    assert created.status_code == 202
    job_id = created.json()["job_id"]
    assert created.json()["status"] == "queued"

    fetched = client.get(
        f"/v1/agent/jobs/{job_id}", headers={"X-Owner": "owner-a"}
    )
    assert fetched.status_code == 200
    assert fetched.json()["payload"]["goal"] == "Research this topic"

    listed = client.get("/v1/agent/jobs", headers={"X-Owner": "owner-a"})
    assert len(listed.json()["items"]) == 1

    cancelled = client.delete(
        f"/v1/agent/jobs/{job_id}", headers={"X-Owner": "owner-a"}
    )
    assert cancelled.status_code == 204
    assert client.get(
        f"/v1/agent/jobs/{job_id}", headers={"X-Owner": "owner-a"}
    ).json()["status"] == "cancelled"


def test_jobs_are_isolated_between_owners(client):
    created = client.post(
        "/v1/agent/jobs",
        headers={"X-Owner": "owner-a"},
        json={"goal": "private task"},
    )
    job_id = created.json()["job_id"]
    assert client.get(
        f"/v1/agent/jobs/{job_id}", headers={"X-Owner": "owner-b"}
    ).status_code == 404
    assert client.delete(
        f"/v1/agent/jobs/{job_id}", headers={"X-Owner": "owner-b"}
    ).status_code == 404


def test_jobs_require_authentication_and_encryption_key(client, monkeypatch):
    assert client.get("/v1/agent/jobs").status_code == 401
    monkeypatch.delenv("CYPHER_MEMORY_KEY", raising=False)
    response = client.get("/v1/agent/jobs", headers={"X-Owner": "owner-a"})
    assert response.status_code == 503


def test_running_job_cannot_be_cancelled(client, monkeypatch):
    created = client.post(
        "/v1/agent/jobs",
        headers={"X-Owner": "owner-a"},
        json={"goal": "task"},
    )
    job_id = created.json()["job_id"]
    # Claim through the worker interface to transition it to running.
    from backend.app.job_queue import EncryptedJobQueue
    queue = EncryptedJobQueue(client.app.state.database_path)
    assert queue.claim_next("worker-a") is not None
    assert client.delete(
        f"/v1/agent/jobs/{job_id}", headers={"X-Owner": "owner-a"}
    ).status_code == 409


def test_scheduled_job_is_persisted_for_future_execution(client):
    from datetime import datetime, timedelta, timezone

    run_at = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
    created = client.post(
        "/v1/agent/jobs",
        headers={"X-Owner": "owner-a"},
        json={"goal": "run later", "run_at": run_at},
    )
    assert created.status_code == 202
    scheduled = datetime.fromisoformat(created.json()["available_at"])
    assert scheduled > datetime.now(timezone.utc)


@pytest.mark.parametrize(
    "run_at",
    [
        "2030-01-01T12:00:00",
        "2020-01-01T12:00:00+00:00",
    ],
)
def test_scheduled_job_rejects_ambiguous_or_past_times(client, run_at):
    response = client.post(
        "/v1/agent/jobs",
        headers={"X-Owner": "owner-a"},
        json={"goal": "invalid schedule", "run_at": run_at},
    )
    assert response.status_code == 422


def test_scheduled_job_rejects_times_beyond_one_year(client):
    from datetime import datetime, timedelta, timezone

    run_at = (datetime.now(timezone.utc) + timedelta(days=366)).isoformat()
    response = client.post(
        "/v1/agent/jobs",
        headers={"X-Owner": "owner-a"},
        json={"goal": "too far", "run_at": run_at},
    )
    assert response.status_code == 422


def test_recurring_schedule_api_create_list_pause_resume_delete(client):
    created = client.post(
        "/v1/agent/jobs/recurring",
        headers={"X-Owner": "owner-a"},
        json={"goal": "daily research", "interval_seconds": 86400, "max_attempts": 2},
    )
    assert created.status_code == 201
    schedule_id = created.json()["schedule_id"]
    assert created.json()["enabled"] is True
    assert created.json()["goal"] == "daily research"

    listed = client.get(
        "/v1/agent/jobs/recurring", headers={"X-Owner": "owner-a"}
    )
    assert listed.status_code == 200
    assert listed.json()["items"][0]["schedule_id"] == schedule_id

    paused = client.patch(
        f"/v1/agent/jobs/recurring/{schedule_id}",
        headers={"X-Owner": "owner-a"},
        json={"enabled": False},
    )
    assert paused.status_code == 200
    assert paused.json()["enabled"] is False

    resumed = client.patch(
        f"/v1/agent/jobs/recurring/{schedule_id}",
        headers={"X-Owner": "owner-a"},
        json={"enabled": True},
    )
    assert resumed.status_code == 200
    assert resumed.json()["enabled"] is True

    deleted = client.delete(
        f"/v1/agent/jobs/recurring/{schedule_id}",
        headers={"X-Owner": "owner-a"},
    )
    assert deleted.status_code == 204


def test_recurring_schedule_api_validates_interval_and_owner_scope(client):
    response = client.post(
        "/v1/agent/jobs/recurring",
        headers={"X-Owner": "owner-a"},
        json={"goal": "bad interval", "interval_seconds": 10},
    )
    assert response.status_code == 422

    created = client.post(
        "/v1/agent/jobs/recurring",
        headers={"X-Owner": "owner-a"},
        json={"goal": "private", "interval_seconds": 3600},
    )
    schedule_id = created.json()["schedule_id"]
    hidden = client.patch(
        f"/v1/agent/jobs/recurring/{schedule_id}",
        headers={"X-Owner": "owner-b"},
        json={"enabled": False},
    )
    assert hidden.status_code == 404
