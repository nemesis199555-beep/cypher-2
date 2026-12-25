"""Authenticated API for submitting and inspecting background agent jobs."""
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from .job_queue import EncryptedJobQueue, JobQueueConfigurationError


class AgentJobCreateRequest(BaseModel):
    goal: str = Field(min_length=1, max_length=4_000)
    max_attempts: int = Field(default=3, ge=1, le=10)
    run_at: datetime | None = None


def create_agent_jobs_router(
    *,
    current_user_dependency: Callable,
    database_path: Callable[[], str] | str,
) -> APIRouter:
    router = APIRouter(prefix="/v1/agent/jobs", tags=["agent-jobs"])

    def queue_for_request() -> EncryptedJobQueue:
        path = database_path() if callable(database_path) else database_path
        try:
            queue = EncryptedJobQueue(path)
            queue.initialize()
            return queue
        except JobQueueConfigurationError:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Encrypted background jobs are not configured.",
            ) from None

    @router.post("", status_code=status.HTTP_202_ACCEPTED)
    def submit_job(
        request: AgentJobCreateRequest,
        owner_id: str = Depends(current_user_dependency),
    ) -> dict:
        if not request.goal.strip():
            raise HTTPException(status_code=422, detail="Goal cannot be blank.")
        scheduled_at = request.run_at
        if scheduled_at is not None:
            if scheduled_at.tzinfo is None or scheduled_at.utcoffset() is None:
                raise HTTPException(
                    status_code=422,
                    detail="run_at must include a timezone offset.",
                )
            now = datetime.now(timezone.utc)
            scheduled_at = scheduled_at.astimezone(timezone.utc)
            if scheduled_at <= now:
                raise HTTPException(status_code=422, detail="run_at must be in the future.")
            if scheduled_at > now + timedelta(days=365):
                raise HTTPException(
                    status_code=422,
                    detail="run_at cannot be more than 365 days in the future.",
                )
        queue = queue_for_request()
        job = queue.enqueue(
            owner_id,
            "agent.run",
            {"goal": request.goal},
            max_attempts=request.max_attempts,
            available_at=scheduled_at,
        )
        return _serialize(job)

    @router.get("")
    def list_jobs(
        limit: int = Query(default=50, ge=1, le=100),
        owner_id: str = Depends(current_user_dependency),
    ) -> dict:
        queue = queue_for_request()
        return {"items": [_serialize(job) for job in queue.list_for_owner(owner_id, limit=limit)]}

    @router.get("/{job_id}")
    def get_job(
        job_id: str,
        owner_id: str = Depends(current_user_dependency),
    ) -> dict:
        job = queue_for_request().get(owner_id, job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found.")
        return _serialize(job)

    @router.delete("/{job_id}", status_code=status.HTTP_204_NO_CONTENT)
    def cancel_job(
        job_id: str,
        owner_id: str = Depends(current_user_dependency),
    ) -> None:
        queue = queue_for_request()
        if queue.cancel(owner_id, job_id):
            return None
        job = queue.get(owner_id, job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found.")
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only queued jobs can be cancelled.",
        )

    return router


def _serialize(job) -> dict:
    return {
        "job_id": job.job_id,
        "job_type": job.job_type,
        "status": job.status,
        "payload": dict(job.payload),
        "result": job.result,
        "attempts": job.attempts,
        "max_attempts": job.max_attempts,
        "error_type": job.error_type,
        "created_at": job.created_at,
        "updated_at": job.updated_at,
        "available_at": job.available_at,
        "lease_expires_at": job.lease_expires_at,
    }
