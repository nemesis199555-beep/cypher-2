"""Authenticated, owner-scoped learning dashboard API."""
from collections.abc import Callable

from fastapi import APIRouter, Depends, HTTPException, Query

from .evolution_engine import EvolutionJournal


def create_learning_router(*, current_user_dependency: Callable, database_path: Callable[[], str] | str) -> APIRouter:
    router = APIRouter(prefix="/v1/learning", tags=["learning"])

    def journal() -> EvolutionJournal:
        path = database_path() if callable(database_path) else database_path
        value = EvolutionJournal(path)
        value.initialize()
        return value

    @router.get("/summary")
    def learning_summary(
        owner_id: str = Depends(current_user_dependency),
        limit: int = Query(default=30, ge=1, le=100),
    ) -> dict:
        try:
            store = journal()
            return {
                "summary": store.learning_summary(owner_id, limit),
                "history": store.learning_history(owner_id, min(limit, 30)),
            }
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None

    return router
