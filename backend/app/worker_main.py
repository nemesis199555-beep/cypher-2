"""Run CYPHER's persistent agent worker as a separate always-on process.

Start with: python -m backend.app.worker_main
"""
import logging
import os
from uuid import uuid4

from .agent_api import run_agent_goal
from .job_queue import EncryptedJobQueue
from .worker import JobWorker


def build_worker() -> JobWorker:
    database_path = os.getenv("DATABASE_PATH", "./cypher.db")
    worker_id = os.getenv("CYPHER_WORKER_ID", f"worker-{uuid4().hex[:12]}")
    try:
        lease_seconds = int(os.getenv("CYPHER_WORKER_LEASE_SECONDS", "60"))
        poll_interval = float(os.getenv("CYPHER_WORKER_POLL_INTERVAL", "2"))
    except ValueError:
        raise RuntimeError("Worker timing settings must be numeric.") from None

    queue = EncryptedJobQueue(database_path)
    queue.initialize()

    def run_agent_job(job):
        goal = job.payload.get("goal")
        if not isinstance(goal, str):
            raise ValueError("Agent job payload is invalid.")

        def persist_checkpoint(snapshot):
            queue.save_checkpoint(job.job_id, worker_id, snapshot)

        return run_agent_goal(
            job.owner_id,
            goal,
            database_path,
            resume_from=job.checkpoint,
            checkpoint_callback=persist_checkpoint,
        )

    return JobWorker(
        queue=queue,
        worker_id=worker_id,
        handlers={"agent.run": run_agent_job},
        lease_seconds=lease_seconds,
        poll_interval=poll_interval,
    )


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    worker_id = os.getenv("CYPHER_WORKER_ID", "worker-default")
    logging.getLogger(__name__).info(
        "CYPHER background worker starting; worker_id=%s", worker_id
    )
    build_worker().run_forever()


if __name__ == "__main__":
    main()
