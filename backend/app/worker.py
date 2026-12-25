"""Polling worker for the persistent encrypted CYPHER job queue."""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any

from .job_queue import EncryptedJobQueue, JobRecord, JobQueueError


JobHandler = Callable[[JobRecord], Any]


class JobWorker:
    def __init__(
        self,
        *,
        queue: EncryptedJobQueue,
        worker_id: str,
        handlers: Mapping[str, JobHandler],
        lease_seconds: int = 60,
        poll_interval: float = 2.0,
        retry_base_seconds: int = 5,
        retry_max_seconds: int = 300,
    ) -> None:
        if not worker_id or worker_id.strip() != worker_id:
            raise ValueError("worker_id must be a non-empty identifier.")
        if not 5 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be between 5 and 3600.")
        if poll_interval <= 0:
            raise ValueError("poll_interval must be positive.")
        if retry_base_seconds < 0 or retry_max_seconds < retry_base_seconds:
            raise ValueError("Retry backoff settings are invalid.")
        self._queue = queue
        self._worker_id = worker_id
        self._handlers = dict(handlers)
        self._lease_seconds = lease_seconds
        self._poll_interval = poll_interval
        self._retry_base_seconds = retry_base_seconds
        self._retry_max_seconds = retry_max_seconds

    def run_once(self) -> bool:
        self._queue.dispatch_due_recurring()
        job = self._queue.claim_next(
            self._worker_id, lease_seconds=self._lease_seconds
        )
        if job is None:
            return False

        handler = self._handlers.get(job.job_type)
        if handler is None:
            self._queue.fail(job.job_id, self._worker_id, "HandlerNotRegistered")
            return True

        heartbeat_stop = threading.Event()
        heartbeat_thread = threading.Thread(
            target=self._heartbeat_loop,
            args=(job.job_id, heartbeat_stop),
            daemon=True,
            name=f"cypher-lease-{job.job_id[:8]}",
        )
        heartbeat_thread.start()
        try:
            result = handler(job)
        except Exception as exc:
            delay = min(
                self._retry_max_seconds,
                self._retry_base_seconds * (2 ** max(0, job.attempts - 1)),
            )
            self._queue.fail(
                job.job_id,
                self._worker_id,
                type(exc).__name__,
                retry_delay_seconds=delay,
            )
        else:
            self._queue.complete(job.job_id, self._worker_id, result)
        finally:
            heartbeat_stop.set()
            heartbeat_thread.join(timeout=2)
        return True

    def run_forever(self, stop_event: threading.Event | None = None) -> None:
        stop = stop_event or threading.Event()
        while not stop.is_set():
            try:
                processed = self.run_once()
            except Exception:
                logging.getLogger(__name__).exception(
                    "Background worker iteration failed; it will retry."
                )
                stop.wait(self._poll_interval)
                continue
            if not processed:
                stop.wait(self._poll_interval)

    def _heartbeat_loop(self, job_id: str, stop: threading.Event) -> None:
        interval = max(1.0, self._lease_seconds / 3)
        while not stop.wait(interval):
            if not self._queue.heartbeat(
                job_id, self._worker_id, lease_seconds=self._lease_seconds
            ):
                return
