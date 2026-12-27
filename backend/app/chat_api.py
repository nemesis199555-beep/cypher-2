"""Authenticated multi-turn chat API backed by encrypted conversation history."""
from collections.abc import Callable
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from .conversation_store import ConversationStoreError, EncryptedConversationStore
from .model_provider_config import ModelProviderConfigError, build_model_router_from_env
from .model_router import ModelRequest
from .providers.openai_compatible import ProviderConfigurationError


class ChatRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=20_000)
    task: Literal["general", "planning", "coding", "research"] = "general"
    system_prompt: str = Field(default="", max_length=4_000)
    parameters: dict[str, Any] = Field(default_factory=dict)
    conversation_id: str | None = Field(default=None, max_length=64)


def create_chat_router(
    *,
    current_user_dependency: Callable,
    database_path: Callable[[], str] | str,
) -> APIRouter:
    router = APIRouter(prefix="/v1/chat", tags=["chat"])

    @router.get("/{conversation_id}")
    def get_conversation(
        conversation_id: str,
        owner_id: str = Depends(current_user_dependency),
    ) -> dict:
        path = database_path() if callable(database_path) else database_path
        try:
            conversation = EncryptedConversationStore(path).get(owner_id, conversation_id)
        except ConversationStoreError:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Encrypted conversation history is not available.",
            ) from None
        if conversation is None:
            raise HTTPException(status_code=404, detail="Conversation not found.")
        return {
            "conversation_id": conversation.conversation_id,
            "messages": list(conversation.messages),
            "created_at": conversation.created_at,
            "updated_at": conversation.updated_at,
        }

    @router.post("")
    def chat(
        request: ChatRequest,
        owner_id: str = Depends(current_user_dependency),
    ) -> dict:
        if not request.prompt.strip():
            raise HTTPException(status_code=422, detail="Prompt cannot be blank.")
        parameters = _validate_parameters(request.parameters)

        path = database_path() if callable(database_path) else database_path
        try:
            conversations = EncryptedConversationStore(path)
            conversations.initialize()
            history = ()
            if request.conversation_id:
                conversation = conversations.get(owner_id, request.conversation_id)
                if conversation is None:
                    raise HTTPException(status_code=404, detail="Conversation not found.")
                history = conversation.messages
            model_router = build_model_router_from_env()
        except ConversationStoreError:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Encrypted conversation history is not configured.",
            ) from None
        except (ModelProviderConfigError, ProviderConfigurationError, ValueError):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Model provider configuration is invalid.",
            ) from None

        try:
            result = model_router.route(
                ModelRequest(
                    task=request.task,
                    prompt=request.prompt,
                    system_prompt=request.system_prompt,
                    parameters=parameters,
                    history=history,
                )
            )
        except LookupError:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="No configured model supports this task.",
            ) from None
        except RuntimeError as exc:
            # ModelRouter formats this from provider/model identifiers and
            # constrained diagnostic codes only; exception payloads stay private.
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=str(exc),
            ) from None

        conversation_id = request.conversation_id
        if conversation_id is None:
            conversation_id = conversations.create(owner_id).conversation_id
        try:
            conversations.append_turn(
                owner_id, conversation_id, request.prompt, result.content
            )
        except ConversationStoreError:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Conversation history could not be stored securely.",
            ) from None

        return {
            "conversation_id": conversation_id,
            "provider": result.provider,
            "model": result.model,
            "content": result.content,
            "attempts": [
                {
                    "provider": attempt.provider,
                    "model": attempt.model,
                    "status": attempt.status,
                    "error_type": attempt.error,
                    "timestamp": attempt.timestamp,
                }
                for attempt in result.attempts
            ],
        }

    return router


def _validate_parameters(parameters: dict[str, Any]) -> dict[str, Any]:
    allowed = {"temperature", "top_p", "max_tokens", "seed"}
    if set(parameters) - allowed:
        raise HTTPException(status_code=422, detail="Unsupported model parameter.")

    clean: dict[str, Any] = {}
    if "temperature" in parameters:
        value = parameters["temperature"]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 2:
            raise HTTPException(status_code=422, detail="temperature must be between 0 and 2.")
        clean["temperature"] = float(value)
    if "top_p" in parameters:
        value = parameters["top_p"]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value <= 1:
            raise HTTPException(status_code=422, detail="top_p must be greater than 0 and at most 1.")
        clean["top_p"] = float(value)
    if "max_tokens" in parameters:
        value = parameters["max_tokens"]
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 8192:
            raise HTTPException(status_code=422, detail="max_tokens must be an integer from 1 to 8192.")
        clean["max_tokens"] = value
    if "seed" in parameters:
        value = parameters["seed"]
        if isinstance(value, bool) or not isinstance(value, int):
            raise HTTPException(status_code=422, detail="seed must be an integer.")
        clean["seed"] = value
    return clean
