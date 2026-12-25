"""Tests for encrypted persistent job scheduling and worker leases."""
import base64
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from backend.app.job_queue import (
    EncryptedJobQueue,
    JobQueueConfigurationError,
    JobQueueError,
)


@pytest.fixture
def queue(tmp_path, monkeypatch):
    monkeypatch.setenv("CYPHER_MEMORY_KEY", base64.urlsafe_b64encode(b"q" * 32).decode())
    instance = EncryptedJobQueue(str(tmp_path / "jobs.sqlite3"))
    instance.initialize()
    return instance


def test_enqueue_claim_complete_and_owner_scoped_read(queue, tmp_path):
    job = queue.enqueue("owner-a", "agent.run", {"goal": "private task"})
    assert job.status == "queued"
    assert job.payload == {"goal": "private task"}

    claimed = queue.claim_next("worker-1", lease_seconds=30)
    assert claimed.job_id == job.job_id
    assert claimed.status == "running"
    assert claimed.attempts == 1
    assert queue.get("owner-b", job.job_id) is None

    completed = queue.complete(job.job_id, "worker-1", {"answer": "done"})
    assert completed.status == "succeeded"
    assert completed.result == {"answer": "done"}
    assert queue.claim_next("worker-2") is None

    raw = (tmp_path / "jobs.sqlite3").read_bytes()
    assert b"private task" not in raw
    assert b"done" not in raw


def test_wrong_worker_cannot_complete_or_heartbeat(queue):
    job = queue.enqueue("owner-a", "agent.run", {"goal": "x"})
    queue.claim_next("worker-1")
    assert queue.heartbeat(job.job_id, "worker-2") is False
    with pytest.raises(JobQueueError):
        queue.complete(job.job_id, "worker-2", {"answer": "no"})


def test_failed_job_retries_then_becomes_terminal(queue):
    job = queue.enqueue("owner-a", "agent.run", {"goal": "x"}, max_attempts=2)
    first = queue.claim_next("worker-1")
    retry = queue.fail(first.job_id, "worker-1", "TimeoutError")
    assert retry.status == "queued"
    assert retry.attempts == 1
    # Make the retry due without waiting for its production delay.
    with sqlite3.connect(queue._database_path) as db:
        db.execute("UPDATE agent_jobs SET available_at = ? WHERE job_id = ?", (datetime.now(timezone.utc).isoformat(), job.job_id))
        db.commit()

    second = queue.claim_next("worker-2")
    failed = queue.fail(second.job_id, "worker-2", "TimeoutError")
    assert failed.status == "failed"
    assert failed.attempts == 2
    assert queue.claim_next("worker-3") is None


def test_expired_lease_can_be_reclaimed(queue, tmp_path):
    job = queue.enqueue("owner-a", "agent.run", {"goal": "recover"})
    first = queue.claim_next("worker-1", lease_seconds=5)
    with sqlite3.connect(str(tmp_path / "jobs.sqlite3")) as db:
        db.execute(
            "UPDATE agent_jobs SET lease_expires_at = ? WHERE job_id = ?",
            ((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(), job.job_id),
        )
        db.commit()

    second = queue.claim_next("worker-2")
    assert second.job_id == first.job_id
    assert second.lease_owner == "worker-2"
    assert second.attempts == 2
    with pytest.raises(JobQueueError):
        queue.complete(job.job_id, "worker-1", {"stale": True})
    completed = queue.complete(job.job_id, "worker-2", {"current": True})
    assert completed.status == "succeeded"


def test_owner_can_cancel_queued_job_but_not_running_job(queue):
    queued = queue.enqueue("owner-a", "agent.run", {"goal": "cancel"})
    assert queue.cancel("owner-a", queued.job_id) is True
    assert queue.get("owner-a", queued.job_id).status == "cancelled"

    running = queue.enqueue("owner-a", "agent.run", {"goal": "running"})
    queue.claim_next("worker-1")
    assert queue.cancel("owner-a", running.job_id) is False


def test_owner_listing_isolated_and_ordered(queue):
    a = queue.enqueue("owner-a", "agent.run", {"n": 1})
    b = queue.enqueue("owner-b", "agent.run", {"n": 2})
    assert [item.job_id for item in queue.list_for_owner("owner-a")] == [a.job_id]
    assert [item.job_id for item in queue.list_for_owner("owner-b")] == [b.job_id]


def test_rejects_invalid_payload_and_limits(queue):
    with pytest.raises(ValueError, match="JSON-compatible"):
        queue.enqueue("owner-a", "agent.run", {"bad": object()})
    with pytest.raises(ValueError, match="max_attempts"):
        queue.enqueue("owner-a", "agent.run", {}, max_attempts=11)
    with pytest.raises(ValueError, match="lease_seconds"):
        queue.claim_next("worker", lease_seconds=1)


def test_requires_valid_encryption_key(tmp_path, monkeypatch):
    monkeypatch.setenv("CYPHER_MEMORY_KEY", "bad")
    with pytest.raises(JobQueueConfigurationError):
        EncryptedJobQueue(str(tmp_path / "jobs.sqlite3"))


def test_checkpoint_is_encrypted_persistent_and_lease_owned(queue, tmp_path):
    job = queue.enqueue("owner-a", "agent.run", {"goal": "resume"})
    queue.claim_next("worker-a")
    saved = queue.save_checkpoint(job.job_id, "worker-a", {"completed": {"step-1": "private"}})
    assert saved.checkpoint == {"completed": {"step-1": "private"}}
    raw = (tmp_path / "jobs.sqlite3").read_bytes()
    assert b"private" not in raw and b"step-1" not in raw
    with pytest.raises(JobQueueError):
        queue.save_checkpoint(job.job_id, "worker-b", {"completed": []})
    with sqlite3.connect(queue._database_path) as db:
        db.execute("UPDATE agent_jobs SET lease_expires_at = ? WHERE job_id = ?", ((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(), job.job_id))
        db.commit()
    queue.claim_next("worker-b")
    with pytest.raises(JobQueueError):
        queue.save_checkpoint(job.job_id, "worker-a", {"completed": []})
    current = queue.save_checkpoint(job.job_id, "worker-b", {"completed": ["step-1"]})
    assert current.checkpoint == {"completed": ["step-1"]}


def test_checkpoint_columns_are_added_to_existing_queue_schema(tmp_path, monkeypatch):
    monkeypatch.setenv("CYPHER_MEMORY_KEY", base64.urlsafe_b64encode(b"m" * 32).decode())
    path = str(tmp_path / "legacy.sqlite3")
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE agent_jobs (job_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, job_type TEXT NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL, max_attempts INTEGER NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, available_at TEXT NOT NULL, lease_owner TEXT, lease_expires_at TEXT, error_type TEXT, payload_nonce BLOB NOT NULL, payload_ciphertext BLOB NOT NULL, result_nonce BLOB, result_ciphertext BLOB)")
        db.commit()
    migrated = EncryptedJobQueue(path)
    migrated.initialize()
    with sqlite3.connect(path) as db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(agent_jobs)")}
    assert {"checkpoint_nonce", "checkpoint_ciphertext"} <= columns

@pytest.mark.parametrize("operation", ["complete", "fail", "checkpoint"])
def test_expired_worker_cannot_mutate_job_before_reclaim(queue, tmp_path, operation):
    job = queue.enqueue("owner-a", "agent.run", {"goal": "lease boundary"})
    queue.claim_next("worker-1", lease_seconds=5)
    expired_at = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    with sqlite3.connect(str(tmp_path / "jobs.sqlite3")) as db:
        db.execute(
            "UPDATE agent_jobs SET lease_expires_at = ? WHERE job_id = ?",
            (expired_at, job.job_id),
        )
        db.commit()

    assert queue.heartbeat(job.job_id, "worker-1") is False
    with pytest.raises(JobQueueError, match="active lease"):
        if operation == "complete":
            queue.complete(job.job_id, "worker-1", {"stale": True})
        elif operation == "fail":
            queue.fail(job.job_id, "worker-1", "TimeoutError")
        else:
            queue.save_checkpoint(job.job_id, "worker-1", {"stale": True})



def test_recurring_schedule_dispatches_due_job_once_and_advances_next_run(queue, tmp_path):
    schedule = queue.create_recurring_schedule(
        "owner-a", "repeat this goal", interval_seconds=60,
    )
    with sqlite3.connect(str(tmp_path / "jobs.sqlite3")) as db:
        db.execute(
            "UPDATE recurring_agent_schedules SET next_run_at = ? WHERE schedule_id = ?",
            ((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(), schedule["schedule_id"]),
        )
        db.commit()

    assert queue.dispatch_due_recurring() == 1
    assert queue.dispatch_due_recurring() == 0
    jobs = queue.list_for_owner("owner-a")
    assert len(jobs) == 1
    assert jobs[0].payload == {"goal": "repeat this goal"}
    updated = queue.get_recurring_schedule("owner-a", schedule["schedule_id"])
    assert updated["last_enqueued_at"] is not None
    assert datetime.fromisoformat(updated["next_run_at"]) > datetime.now(timezone.utc)


def test_recurring_schedule_pause_resume_delete_and_owner_isolation(queue):
    schedule = queue.create_recurring_schedule(
        "owner-a", "private recurring goal", interval_seconds=3600,
    )
    schedule_id = schedule["schedule_id"]
    assert queue.get_recurring_schedule("owner-b", schedule_id) is None
    assert queue.set_recurring_enabled("owner-a", schedule_id, False)
    assert queue.get_recurring_schedule("owner-a", schedule_id)["enabled"] is False
    assert queue.set_recurring_enabled("owner-a", schedule_id, True)
    assert queue.get_recurring_schedule("owner-a", schedule_id)["enabled"] is True
    assert queue.delete_recurring_schedule("owner-b", schedule_id) is False
    assert queue.delete_recurring_schedule("owner-a", schedule_id) is True
    assert queue.get_recurring_schedule("owner-a", schedule_id) is None


def test_recurring_schedule_encrypts_goal_at_rest(queue, tmp_path):
    queue.create_recurring_schedule(
        "owner-a", "secret recurring phrase", interval_seconds=3600,
    )
    raw = (tmp_path / "jobs.sqlite3").read_bytes()
    assert b"secret recurring phrase" not in raw


def test_recurring_schedule_rejects_invalid_interval_and_first_run(queue):
    with pytest.raises(ValueError, match="interval_seconds"):
        queue.create_recurring_schedule("owner-a", "goal", interval_seconds=30)
    with pytest.raises(ValueError, match="First recurring run"):
        queue.create_recurring_schedule(
            "owner-a", "goal", interval_seconds=60,
            start_at=datetime.now(timezone.utc) - timedelta(minutes=1),
        )
