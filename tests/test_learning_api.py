"""HTTP tests for owner-scoped learning dashboard metrics."""
import pytest
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from backend.app.evolution_engine import EvolutionJournal
from backend.app.learning_api import create_learning_router


@pytest.fixture
def learning_client(tmp_path):
    path = str(tmp_path / "learning.sqlite3")
    app = FastAPI()

    def current_user(x_owner: str | None = Header(default=None)) -> str:
        if not x_owner:
            raise HTTPException(status_code=401, detail="Authentication required.")
        return x_owner

    app.include_router(create_learning_router(
        current_user_dependency=current_user, database_path=path
    ))
    return TestClient(app), path


def test_learning_summary_and_history_are_owner_scoped(learning_client):
    client, path = learning_client
    journal = EvolutionJournal(path)
    journal.initialize()
    journal.record_evaluation(
        "owner-a", status="partial", score=70, completed_steps=2,
        failed_steps=1, blocked_steps=0, warning_codes=["step_failed"],
    )
    journal.record_evaluation(
        "owner-a", status="passed", score=100, completed_steps=3,
        failed_steps=0, blocked_steps=0,
    )
    journal.record_evaluation(
        "owner-b", status="failed", score=0, completed_steps=0,
        failed_steps=1, blocked_steps=2, warning_codes=["step_failed", "step_blocked"],
    )

    response = client.get("/v1/learning/summary", headers={"X-Owner": "owner-a"})
    assert response.status_code == 200
    payload = response.json()
    assert payload["summary"]["total_runs"] == 2
    assert payload["summary"]["average_score"] == 85
    assert len(payload["history"]) == 2
    assert all(item["status"] != "failed" for item in payload["history"])
    assert "run_id" in payload["history"][0]
    assert "prompt" not in payload["history"][0]


def test_learning_endpoint_requires_auth_and_valid_limit(learning_client):
    client, _ = learning_client
    assert client.get("/v1/learning/summary").status_code == 401
    assert client.get(
        "/v1/learning/summary?limit=101", headers={"X-Owner": "owner-a"}
    ).status_code == 422
