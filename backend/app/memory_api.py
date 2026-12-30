"""Authenticated HTTP API for CYPHER's encrypted personal memory."""
from datetime import datetime
from typing import Callable

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from .memory_store import EncryptedMemoryStore, MemoryConfigurationError


class MemoryUpdateRequest(BaseModel):
    content: str = Field(min_length=1, max_length=EncryptedMemoryStore.MAX_CONTENT_CHARS)
    tags: list[str] = Field(default_factory=list, max_length=EncryptedMemoryStore.MAX_TAGS)


class MemoryCreateRequest(BaseModel):
    content: str = Field(min_length=1, max_length=EncryptedMemoryStore.MAX_CONTENT_CHARS)
    tags: list[str] = Field(default_factory=list, max_length=EncryptedMemoryStore.MAX_TAGS)
    expires_at: datetime | None = None


def create_memory_router(
    *,
    current_user_dependency: Callable,
    database_path: str | Callable[[], str],
) -> APIRouter:
    router = APIRouter(prefix="/v1/memory", tags=["memory"])

    def store_for_request() -> EncryptedMemoryStore:
        try:
            path = database_path() if callable(database_path) else database_path
            store = EncryptedMemoryStore(path)
            store.initialize()
            return store
        except MemoryConfigurationError:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Encrypted memory is not configured on this deployment.",
            ) from None

    @router.post("", status_code=status.HTTP_201_CREATED)
    def create_memory(
        request: MemoryCreateRequest,
        owner_id: str = Depends(current_user_dependency),
    ) -> dict:
        store = store_for_request()
        try:
            record = store.add(
                owner_id,
                request.content,
                tags=request.tags,
                expires_at=request.expires_at,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        return _serialize(record)

    @router.get("")
    def search_memories(
        query: str = Query(default="", max_length=200),
        tags: list[str] = Query(default=[]),
        limit: int = Query(default=50, ge=1, le=100),
        owner_id: str = Depends(current_user_dependency),
    ) -> dict:
        store = store_for_request()
        try:
            records = store.search(owner_id, query=query, tags=tags, limit=limit)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        return {"items": [_serialize(record) for record in records]}

    @router.get("/lifecycle-review")
    def review_memory_lifecycle(
        stale_after_days: int = Query(default=180, ge=1, le=3650),
        expiring_within_days: int = Query(default=30, ge=1, le=3650),
        limit: int = Query(default=30, ge=1, le=100),
        owner_id: str = Depends(current_user_dependency),
    ) -> dict:
        store = store_for_request()
        try:
            candidates = store.lifecycle_candidates(
                owner_id,
                stale_after_days=stale_after_days,
                expiring_within_days=expiring_within_days,
                limit=limit,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        return {
            "items": [
                {
                    "reason": item["reason"],
                    "age_days": item.get("age_days"),
                    "days_remaining": item.get("days_remaining"),
                    "record": _serialize(item["record"]),
                }
                for item in candidates
            ]
        }

    @router.get("/review")
    def review_memories(
        limit: int = Query(default=20, ge=1, le=100),
        owner_id: str = Depends(current_user_dependency),
    ) -> dict:
        store = store_for_request()
        try:
            candidates = store.review_candidates(owner_id, limit=limit)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        return {
            "items": [
                {
                    "relation": item["relation"],
                    "similarity": item["similarity"],
                    "left": _serialize(item["left"]),
                    "right": _serialize(item["right"]),
                }
                for item in candidates
            ]
        }

    @router.put("/{memory_id}")
    def update_memory(
        memory_id: str,
        request: MemoryUpdateRequest,
        owner_id: str = Depends(current_user_dependency),
    ) -> dict:
        store = store_for_request()
        try:
            record = store.update(
                owner_id, memory_id, request.content, tags=request.tags
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        if record is None:
            raise HTTPException(status_code=404, detail="Memory not found.")
        return _serialize(record)

    @router.get("/{memory_id}")
    def get_memory(
        memory_id: str,
        owner_id: str = Depends(current_user_dependency),
    ) -> dict:
        store = store_for_request()
        record = store.get(owner_id, memory_id)
        if record is None:
            raise HTTPException(status_code=404, detail="Memory not found.")
        return _serialize(record)

    @router.delete("/{memory_id}", status_code=status.HTTP_204_NO_CONTENT)
    def delete_memory(
        memory_id: str,
        owner_id: str = Depends(current_user_dependency),
    ) -> None:
        store = store_for_request()
        if not store.delete(owner_id, memory_id):
            raise HTTPException(status_code=404, detail="Memory not found.")
        return None

    return router


def _serialize(record) -> dict:
    return {
        "memory_id": record.memory_id,
        "content": record.content,
        "tags": list(record.tags),
        "created_at": record.created_at,
        "expires_at": record.expires_at,
    }
