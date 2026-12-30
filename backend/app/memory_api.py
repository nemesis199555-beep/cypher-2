"""Authenticated HTTP API for CYPHER's encrypted personal memory."""
from datetime import datetime
from typing import Callable, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from .memory_store import EncryptedMemoryStore, MemoryConfigurationError


class MemoryUpdateRequest(BaseModel):
    content: str = Field(min_length=1, max_length=EncryptedMemoryStore.MAX_CONTENT_CHARS)
    tags: list[str] = Field(default_factory=list, max_length=EncryptedMemoryStore.MAX_TAGS)


class MemoryAdaptationPreviewRequest(BaseModel):
    content: str = Field(min_length=8, max_length=EncryptedMemoryStore.MAX_CONTENT_CHARS)
    tags: list[str] = Field(default_factory=list, max_length=EncryptedMemoryStore.MAX_TAGS)


class MemoryAdaptationApplyRequest(MemoryAdaptationPreviewRequest):
    action: Literal["save_new", "replace"]
    memory_id: str | None = Field(default=None, max_length=64)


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

    @router.get("/related")
    def search_related_memories(
        query: str = Query(..., min_length=1, max_length=500),
        seed_limit: int = Query(default=3, ge=1, le=10),
        related_limit: int = Query(default=3, ge=1, le=10),
        owner_id: str = Depends(current_user_dependency),
    ) -> dict:
        store = store_for_request()
        try:
            items = store.search_related(
                owner_id, query=query, seed_limit=seed_limit, related_limit=related_limit
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        return {
            "items": [
                {
                    "record": _serialize(item["record"]),
                    "related_to": item["related_to"],
                    "relation": item["relation"],
                    "score": item["score"],
                    "reasons": item["reasons"],
                    "shared_tags": item["shared_tags"],
                    "shared_topics": item["shared_topics"],
                }
                for item in items
            ]
        }

    @router.post("/adaptation-preview")
    def preview_memory_adaptation(
        request: MemoryAdaptationPreviewRequest,
        owner_id: str = Depends(current_user_dependency),
    ) -> dict:
        if _contains_sensitive_memory(request.content):
            raise HTTPException(status_code=422, detail="This content may contain sensitive information and cannot be proposed for memory.")
        store = store_for_request()
        try:
            matches = store.search_relevant(
                owner_id,
                query=request.content + " " + " ".join(request.tags),
                limit=5,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        return {
            "candidate": {"content": request.content, "tags": request.tags},
            "matches": [_serialize(record) for record in matches],
            "message": "Suggestions only. No memory has been changed.",
        }

    @router.post("/adaptation-apply")
    def apply_memory_adaptation(
        request: MemoryAdaptationApplyRequest,
        owner_id: str = Depends(current_user_dependency),
    ) -> dict:
        if _contains_sensitive_memory(request.content):
            raise HTTPException(status_code=422, detail="This content may contain sensitive information and cannot be saved.")
        store = store_for_request()
        try:
            if request.action == "save_new":
                if request.memory_id is not None:
                    raise HTTPException(status_code=422, detail="memory_id must be omitted when saving a new memory.")
                record = store.add(owner_id, request.content, tags=request.tags)
            else:
                if not request.memory_id:
                    raise HTTPException(status_code=422, detail="memory_id is required when replacing a memory.")
                record = store.update(
                    owner_id, request.memory_id, request.content, tags=request.tags
                )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        if record is None:
            raise HTTPException(status_code=404, detail="Memory not found.")
        return {"action": request.action, "record": _serialize(record)}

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


def _contains_sensitive_memory(value: str) -> bool:
    import re
    sensitive = re.compile(
        r"(password|passphrase|api[ _-]?key|access[ _-]?token|secret|"
        r"private[ _-]?key|otp|one[ -]?time[ -]?code|"
        r"رمز عبور|گذرواژه|کلید خصوصی|توکن|کد تأیید|کد تایید|"
        r"بیماری|تشخیص پزشکی|دارو|سابقه پزشکی|شماره کارت|شماره حساب|cvv|کد ملی)",
        re.IGNORECASE,
    )
    return bool(sensitive.search(value))
