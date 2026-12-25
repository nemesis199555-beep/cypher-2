"""Authenticated goal-to-tool agent endpoint using the guarded orchestrator."""
import os
import re
from collections.abc import Callable

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from .agent_runtime import AgentRuntime, ToolSpec
from .memory_store import EncryptedMemoryStore, MemoryConfigurationError
from .model_provider_config import ModelProviderConfigError, build_model_router_from_env
from .orchestrator import AgentOrchestrator, PlanGenerationError
from .planner import TaskPlanner


class AgentRunRequest(BaseModel):
    goal: str = Field(min_length=1, max_length=4_000)


_CAPABILITY_PATTERN = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")


def _configured_capabilities() -> set[str]:
    raw = os.getenv("CYPHER_AGENT_CAPABILITIES", "memory.read")
    capabilities = {item.strip() for item in raw.split(",") if item.strip()}
    if any(not _CAPABILITY_PATTERN.fullmatch(item) for item in capabilities):
        raise ValueError("CYPHER_AGENT_CAPABILITIES contains an invalid capability.")
    return capabilities


def create_agent_router(
    *,
    current_user_dependency: Callable,
    database_path: Callable[[], str] | str,
) -> APIRouter:
    router = APIRouter(prefix="/v1/agent", tags=["agent"])

    @router.post("/run")
    def run_agent(
        request: AgentRunRequest,
        owner_id: str = Depends(current_user_dependency),
    ) -> dict:
        if not request.goal.strip():
            raise HTTPException(status_code=422, detail="Goal cannot be blank.")

        try:
            path = database_path() if callable(database_path) else database_path
            memory = EncryptedMemoryStore(path)
            memory.initialize()
            capabilities = _configured_capabilities()
            model_router = build_model_router_from_env()
        except MemoryConfigurationError:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Encrypted memory is not configured on this deployment.",
            ) from None
        except (ModelProviderConfigError, ValueError, RuntimeError):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Agent configuration is invalid.",
            ) from None

        runtime = AgentRuntime(granted_capabilities=capabilities)
        runtime.register(
            ToolSpec(
                name="memory.search",
                capability="memory.read",
                handler=lambda args: [
                    {
                        "memory_id": item.memory_id,
                        "content": item.content,
                        "tags": list(item.tags),
                        "created_at": item.created_at,
                        "expires_at": item.expires_at,
                    }
                    for item in memory.search(
                        owner_id,
                        query=args.get("query", ""),
                        tags=args.get("tags", []),
                        limit=args.get("limit", 20),
                    )
                ],
                description="Search saved memories belonging only to the authenticated owner.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "maxLength": 200},
                        "tags": {
                            "type": "array",
                            "maxItems": 20,
                            "items": {"type": "string"},
                        },
                        "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                    },
                    "additionalProperties": False,
                },
            )
        )
        runtime.register(
            ToolSpec(
                name="memory.save",
                capability="memory.write",
                handler=lambda args: _serialize_memory(
                    memory.add(owner_id, args["content"], tags=args.get("tags", []))
                ),
                description="Save a new persistent memory for the authenticated owner.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "content": {"type": "string", "minLength": 1, "maxLength": 16_000},
                        "tags": {
                            "type": "array",
                            "maxItems": 20,
                            "items": {"type": "string"},
                        },
                    },
                    "required": ["content"],
                    "additionalProperties": False,
                },
            )
        )

        orchestrator = AgentOrchestrator(
            model_router=model_router,
            planner=TaskPlanner(),
            runtime=runtime,
        )
        try:
            result = orchestrator.run(request.goal)
        except LookupError:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="No configured model supports agent planning.",
            ) from None
        except RuntimeError:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="All configured model providers failed.",
            ) from None
        except PlanGenerationError:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="The model returned an invalid agent plan.",
            ) from None

        return {
            "provider": result.provider,
            "model": result.model,
            "goal": result.plan.goal,
            "plan": [
                {
                    "step_id": step.step_id,
                    "description": step.description,
                    "tool_name": step.tool_name,
                    "depends_on": list(step.depends_on),
                }
                for step in result.plan.steps
            ],
            "status": result.outcome.status,
            "steps": [
                {
                    "step_id": step.step_id,
                    "status": step.status,
                    "result": step.result,
                    "error_type": step.error_type,
                    "timestamp": step.timestamp,
                }
                for step in result.outcome.steps
            ],
        }

    return router


def _serialize_memory(record) -> dict:
    return {
        "memory_id": record.memory_id,
        "content": record.content,
        "tags": list(record.tags),
        "created_at": record.created_at,
        "expires_at": record.expires_at,
    }
