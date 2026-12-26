"""Tests for persistent worker liveness and safe status reporting."""
import time

from backend.app.worker_health import WorkerHealthStore


def test_health_store_tracks_worker_state_and_success(tmp_path):
    store = WorkerHealthStore(str(tmp_path / "health.sqlite3"))
    store.initialize()
    store.heartbeat("worker-a", "starting")
    store.heartbeat("worker-a", "processing", job_id="job-123")
    store.heartbeat("worker-a", "idle", job_id="job-123", succeeded=True)
    result = store.snapshot()
    assert result["status"] == "healthy"
    worker = result["workers"][0]
    assert worker["online"] is True
    assert worker["state"] == "idle"
    assert worker["last_job_id"] == "job-123"
    assert worker["jobs_succeeded"] == 1
    assert worker["jobs_failed"] == 0


def test_health_store_marks_stale_worker_offline(tmp_path):
    store = WorkerHealthStore(str(tmp_path / "health.sqlite3"), stale_after_seconds=5)
    store.initialize()
    store.heartbeat("worker-a", "idle")
    with store._connect() as db:
        db.execute("UPDATE worker_health SET last_seen_at = ? WHERE worker_id = ?",
                   (time.time() - 20, "worker-a"))
    result = store.snapshot()
    assert result["status"] == "offline"
    assert result["workers"][0]["online"] is False
    assert result["workers"][0]["state"] == "offline"


def test_health_store_does_not_expose_job_payload_or_secret(tmp_path):
    store = WorkerHealthStore(str(tmp_path / "health.sqlite3"))
    store.initialize()
    store.heartbeat("worker-a", "degraded", error_type="TimeoutError")
    rendered = repr(store.snapshot())
    assert "payload" not in rendered
    assert "secret" not in rendered.lower()


def test_job_worker_updates_persistent_health_metrics(tmp_path, monkeypatch):
    import base64
    from backend.app.job_queue import EncryptedJobQueue
    from backend.app.worker import JobWorker

    monkeypatch.setenv("CYPHER_MEMORY_KEY", base64.urlsafe_b64encode(b"h" * 32).decode())
    database = str(tmp_path / "integrated.sqlite3")
    queue = EncryptedJobQueue(database)
    queue.initialize()
    health = WorkerHealthStore(database)
    health.initialize()
    queue.enqueue("owner", "sum", {"a": 2, "b": 3})
    worker = JobWorker(
        queue=queue, worker_id="integrated-worker",
        handlers={"sum": lambda job: {"total": job.payload["a"] + job.payload["b"]}},
        health_store=health,
    )

    assert worker.run_once() is True
    snapshot = health.snapshot()
    assert snapshot["status"] == "healthy"
    assert snapshot["workers"][0]["jobs_succeeded"] == 1
    assert snapshot["workers"][0]["last_job_id"] is not None
