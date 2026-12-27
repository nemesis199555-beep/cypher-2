"""Readiness endpoint tests: API readiness must include background worker liveness."""
from dataclasses import replace

from fastapi.testclient import TestClient

from backend.app import main


class FakeWorkerHealthStore:
    snapshot_value = {"status": "healthy", "workers": [{"worker_id": "test-worker", "online": True}]}

    def __init__(self, _database_path):
        pass

    def initialize(self):
        pass

    def snapshot(self):
        return self.snapshot_value


def test_readiness_returns_200_when_worker_is_online(monkeypatch, tmp_path):
    monkeypatch.setattr(
        main, "settings",
        replace(main.settings, database_path=str(tmp_path / "ready.sqlite3")),
    )
    monkeypatch.setattr(main, "WorkerHealthStore", FakeWorkerHealthStore)
    FakeWorkerHealthStore.snapshot_value = {
        "status": "healthy",
        "workers": [{"worker_id": "test-worker", "online": True}],
    }

    with TestClient(main.app) as client:
        response = client.get("/health/ready")

    assert response.status_code == 200
    assert response.json()["status"] == "ready"
    assert response.json()["worker"]["status"] == "healthy"


def test_readiness_returns_503_when_worker_is_offline(monkeypatch, tmp_path):
    monkeypatch.setattr(
        main, "settings",
        replace(main.settings, database_path=str(tmp_path / "not-ready.sqlite3")),
    )
    monkeypatch.setattr(main, "WorkerHealthStore", FakeWorkerHealthStore)
    FakeWorkerHealthStore.snapshot_value = {"status": "offline", "workers": []}

    with TestClient(main.app) as client:
        response = client.get("/health/ready")

    assert response.status_code == 503
    assert response.json()["detail"]["status"] == "not_ready"
