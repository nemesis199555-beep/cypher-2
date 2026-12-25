"""Tests for queue worker dispatch, retries, and polling behavior."""
import base64
import threading

import pytest

from backend.app.job_queue import EncryptedJobQueue
from backend.app.worker import JobWorker


@pytest.fixture
def queue(tmp_path, monkeypatch):
    monkeypatch.setenv("CYPHER_MEMORY_KEY", base64.urlsafe_b64encode(b"w" * 32).decode())
    instance = EncryptedJobQueue(str(tmp_path / "worker.sqlite3"))
    instance.initialize()
    return instance


def test_worker_dispatches_registered_handler_and_completes_job(queue):
    job = queue.enqueue("owner", "sum", {"a": 2, "b": 3})
    worker = JobWorker(
        queue=queue,
        worker_id="worker-a",
        handlers={"sum": lambda item: {"total": item.payload["a"] + item.payload["b"]}},
    )

    assert worker.run_once() is True
    result = queue.get("owner", job.job_id)
    assert result.status == "succeeded"
    assert result.result == {"total": 5}


def test_worker_records_handler_failure_for_retry(queue):
    job = queue.enqueue("owner", "unstable", {"value": 1}, max_attempts=2)
    worker = JobWorker(
        queue=queue,
        worker_id="worker-a",
        handlers={"unstable": lambda _item: (_ for _ in ()).throw(TimeoutError())},
    )

    assert worker.run_once() is True
    failed_attempt = queue.get("owner", job.job_id)
    assert failed_attempt.status == "queued"
    assert failed_attempt.error_type == "TimeoutError"
    assert failed_attempt.attempts == 1


def test_worker_handles_missing_handler_as_a_failed_attempt(queue):
    job = queue.enqueue("owner", "missing", {})
    worker = JobWorker(queue=queue, worker_id="worker-a", handlers={})

    assert worker.run_once() is True
    updated = queue.get("owner", job.job_id)
    assert updated.status == "queued"
    assert updated.error_type == "HandlerNotRegistered"


def test_worker_returns_false_when_queue_is_empty(queue):
    worker = JobWorker(queue=queue, worker_id="worker-a", handlers={})
    assert worker.run_once() is False


def test_worker_loop_stops_when_stop_event_is_set(queue):
    worker = JobWorker(
        queue=queue, worker_id="worker-a", handlers={}, poll_interval=0.01
    )
    stop = threading.Event()
    stop.set()
    worker.run_forever(stop)


def test_standalone_worker_processes_persisted_agent_jobs(tmp_path, monkeypatch):
    from backend.app.job_queue import EncryptedJobQueue
    from backend.app import worker_main

    monkeypatch.setenv("CYPHER_MEMORY_KEY", base64.urlsafe_b64encode(b"z" * 32).decode())
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "main-worker.sqlite3"))
    monkeypatch.setenv("CYPHER_WORKER_ID", "integration-worker")
    monkeypatch.setattr(
        worker_main,
        "run_agent_goal",
        lambda owner_id, goal, database_path: {
            "owner": owner_id,
            "goal": goal,
            "status": "succeeded",
        },
    )

    queue = EncryptedJobQueue(str(tmp_path / "main-worker.sqlite3"))
    job = queue.enqueue("owner-a", "agent.run", {"goal": "run this"})
    worker = worker_main.build_worker()

    assert worker.run_once() is True
    completed = queue.get("owner-a", job.job_id)
    assert completed.status == "succeeded"
    assert completed.result == {
        "owner": "owner-a",
        "goal": "run this",
        "status": "succeeded",
    }
