"""Provider-agnostic model selection and fallback for CYPHER.

Provider adapters are injected by the owner/deployment. This module does not
assume access to any specific hosted model or silently call external services.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping


@dataclass(frozen=True)
class ModelRequest:
    task: str
    prompt: str
    system_prompt: str = ""
    parameters: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class ModelSpec:
    provider: str
    model: str
    capabilities: frozenset[str]
    adapter: Callable[[ModelRequest], str]
    priority: int = 0
    enabled: bool = True


@dataclass(frozen=True)
class RouteAttempt:
    provider: str
    model: str
    status: str
    error: str | None
    timestamp: str


@dataclass(frozen=True)
class ModelResult:
    provider: str
    model: str
    content: str
    attempts: tuple[RouteAttempt, ...]


class ModelRouter:
    """Routes a task to the highest-priority capable model, with fallback."""

    def __init__(self) -> None:
        self._models: dict[tuple[str, str], ModelSpec] = {}
        self._audit: list[RouteAttempt] = []

    @property
    def audit_log(self) -> tuple[RouteAttempt, ...]:
        return tuple(self._audit)

    def register(self, spec: ModelSpec) -> None:
        if not spec.provider.strip() or not spec.model.strip():
            raise ValueError("Provider and model names are required.")
        if not spec.capabilities:
            raise ValueError("At least one model capability is required.")
        if not callable(spec.adapter):
            raise TypeError("Model adapter must be callable.")
        self._models[(spec.provider, spec.model)] = spec

    def set_enabled(self, provider: str, model: str, enabled: bool) -> None:
        key = (provider, model)
        if key not in self._models:
            raise LookupError(f"Unknown model: {provider}/{model}")
        old = self._models[key]
        self._models[key] = ModelSpec(
            provider=old.provider,
            model=old.model,
            capabilities=old.capabilities,
            adapter=old.adapter,
            priority=old.priority,
            enabled=enabled,
        )

    def route(self, request: ModelRequest) -> ModelResult:
        if not request.task.strip() or not request.prompt.strip():
            raise ValueError("Task and prompt are required.")

        candidates = sorted(
            (
                spec for spec in self._models.values()
                if spec.enabled and request.task in spec.capabilities
            ),
            key=lambda spec: (-spec.priority, spec.provider, spec.model),
        )
        if not candidates:
            raise LookupError(f"No enabled model supports task: {request.task}")

        attempts: list[RouteAttempt] = []
        for spec in candidates:
            try:
                content = spec.adapter(request)
                if not isinstance(content, str) or not content.strip():
                    raise ValueError("Model adapter returned an empty or non-text response.")
            except Exception as exc:
                attempt = RouteAttempt(
                    provider=spec.provider,
                    model=spec.model,
                    status="failed",
                    error=f"{type(exc).__name__}: {exc}"[:500],
                    timestamp=datetime.now(timezone.utc).isoformat(),
                )
                attempts.append(attempt)
                self._audit.append(attempt)
                continue

            attempt = RouteAttempt(
                provider=spec.provider,
                model=spec.model,
                status="success",
                error=None,
                timestamp=datetime.now(timezone.utc).isoformat(),
            )
            attempts.append(attempt)
            self._audit.append(attempt)
            return ModelResult(
                provider=spec.provider,
                model=spec.model,
                content=content,
                attempts=tuple(attempts),
            )

        raise RuntimeError(
            "All eligible model providers failed: "
            + "; ".join(f"{a.provider}/{a.model}: {a.error}" for a in attempts)
        )
