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


def test_worker_loop_recovers_from_iteration_error(queue, monkeypatch):
    worker = JobWorker(
        queue=queue, worker_id="worker-a", handlers={}, poll_interval=0.01
    )
    stop = threading.Event()
    calls = []

    def flaky_run_once():
        calls.append(True)
        if len(calls) == 1:
            raise RuntimeError("temporary queue failure")
        stop.set()
        return False

    monkeypatch.setattr(worker, "run_once", flaky_run_once)
    worker.run_forever(stop)

    assert len(calls) == 2


def test_standalone_worker_processes_persisted_agent_jobs(tmp_path, monkeypatch):
    from backend.app.job_queue import EncryptedJobQueue
    from backend.app import worker_main

    monkeypatch.setenv("CYPHER_MEMORY_KEY", base64.urlsafe_b64encode(b"z" * 32).decode())
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "main-worker.sqlite3"))
    monkeypatch.setenv("CYPHER_WORKER_ID", "integration-worker")
    monkeypatch.setattr(
        worker_main,
        "run_agent_goal",
        lambda owner_id, goal, database_path, **_kwargs: {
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


def test_worker_applies_capped_exponential_retry_backoff(queue):
    import sqlite3
    from datetime import datetime, timezone

    job = queue.enqueue("owner", "unstable", {"value": 1}, max_attempts=3)
    worker = JobWorker(
        queue=queue,
        worker_id="worker-backoff",
        handlers={"unstable": lambda _item: (_ for _ in ()).throw(TimeoutError())},
        retry_base_seconds=7,
        retry_max_seconds=10,
    )

    assert worker.run_once() is True
    first = queue.get("owner", job.job_id)
    first_delay = (datetime.fromisoformat(first.available_at) - datetime.fromisoformat(first.updated_at)).total_seconds()
    assert 6 <= first_delay <= 7

    with sqlite3.connect(queue._database_path) as db:
        db.execute("UPDATE agent_jobs SET available_at = ? WHERE job_id = ?", (datetime.now(timezone.utc).isoformat(), job.job_id))
        db.commit()
    assert worker.run_once() is True
    second = queue.get("owner", job.job_id)
    second_delay = (datetime.fromisoformat(second.available_at) - datetime.fromisoformat(second.updated_at)).total_seconds()
    assert 9 <= second_delay <= 10


def test_worker_rejects_invalid_retry_backoff_settings(queue):
    with pytest.raises(ValueError, match="Retry backoff"):
        JobWorker(
            queue=queue,
            worker_id="worker-invalid",
            handlers={},
            retry_base_seconds=20,
            retry_max_seconds=10,
        )



def test_worker_reclaims_expired_agent_job_and_forwards_saved_checkpoint(
    tmp_path, monkeypatch
):
    import sqlite3
    from datetime import datetime, timedelta, timezone

    from backend.app import worker_main

    monkeypatch.setenv(
        "CYPHER_MEMORY_KEY", base64.urlsafe_b64encode(b"r" * 32).decode()
    )
    database_path = str(tmp_path / "resume-worker.sqlite3")
    monkeypatch.setenv("DATABASE_PATH", database_path)

    queue = EncryptedJobQueue(database_path)
    job = queue.enqueue("owner-a", "agent.run", {"goal": "resume this task"})
    first_claim = queue.claim_next("worker-old", lease_seconds=5)
    checkpoint = {
        "step-one": {
            "step_id": "step-one",
            "status": "succeeded",
            "result": {"saved": "private-progress"},
            "error_type": None,
            "timestamp": "2026-12-25T00:00:00+00:00",
        }
    }
    queue.save_checkpoint(job.job_id, "worker-old", checkpoint)

    with sqlite3.connect(database_path) as db:
        db.execute(
            "UPDATE agent_jobs SET lease_expires_at = ? WHERE job_id = ?",
            (
                (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),
                job.job_id,
            ),
        )
        db.commit()

    captured = {}

    def resume_agent(owner_id, goal, path, **kwargs):
        captured["owner_id"] = owner_id
        captured["goal"] = goal
        captured["database_path"] = path
        captured["resume_from"] = kwargs["resume_from"]
        return {"status": "succeeded", "resumed": True}

    monkeypatch.setattr(worker_main, "run_agent_goal", resume_agent)
    monkeypatch.setenv("CYPHER_WORKER_ID", "worker-new")

    worker = worker_main.build_worker()
    assert worker.run_once() is True

    completed = queue.get("owner-a", job.job_id)
    assert completed.status == "succeeded"
    assert completed.attempts == 2
    assert captured == {
        "owner_id": "owner-a",
        "goal": "resume this task",
        "database_path": database_path,
        "resume_from": checkpoint,
    }


def test_worker_dispatches_due_recurring_schedule_before_claiming(queue, tmp_path):
    import sqlite3
    from datetime import datetime, timedelta, timezone

    schedule = queue.create_recurring_schedule(
        "owner-a", "scheduled worker task", interval_seconds=3600,
    )
    with sqlite3.connect(queue._database_path) as db:
        db.execute(
            "UPDATE recurring_agent_schedules SET next_run_at = ? WHERE schedule_id = ?",
            ((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(), schedule["schedule_id"]),
        )
        db.commit()

    processed = []
    worker = JobWorker(
        queue=queue,
        worker_id="recurring-worker",
        handlers={"agent.run": lambda job: processed.append(job.payload["goal"]) or {"ok": True}},
    )
    assert worker.run_once() is True
    assert processed == ["scheduled worker task"]
    assert queue.list_for_owner("owner-a")[0].status == "succeeded"
