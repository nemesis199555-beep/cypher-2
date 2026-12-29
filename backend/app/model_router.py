"""Provider-agnostic model selection and fallback for CYPHER.

Provider adapters are injected by the owner/deployment. This module does not
assume access to any specific hosted model or silently call external services.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import re
from typing import Any, Callable, Mapping


MAX_TASK_CHARS = 100
MAX_PROMPT_CHARS = 50_000
MAX_SYSTEM_PROMPT_CHARS = 10_000
MAX_TOTAL_INPUT_CHARS = 100_000
MAX_HISTORY_MESSAGES = 40
MAX_HISTORY_MESSAGE_CHARS = 20_000


@dataclass(frozen=True)
class ModelRequest:
    task: str
    prompt: str
    system_prompt: str = ""
    parameters: Mapping[str, Any] | None = None
    history: tuple[Mapping[str, str], ...] = ()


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
        self._validate_spec(spec)
        key = (spec.provider, spec.model)
        if key in self._models:
            raise ValueError(f"Model is already registered: {spec.provider}/{spec.model}")
        self._models[key] = spec

    def replace(self, spec: ModelSpec) -> None:
        """Explicitly replace an existing provider/model configuration."""
        self._validate_spec(spec)
        key = (spec.provider, spec.model)
        if key not in self._models:
            raise LookupError(f"Unknown model: {spec.provider}/{spec.model}")
        self._models[key] = spec

    def set_enabled(self, provider: str, model: str, enabled: bool) -> None:
        if not isinstance(enabled, bool):
            raise TypeError("enabled must be a boolean.")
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
        if (
            not isinstance(request.task, str)
            or not request.task.strip()
            or len(request.task) > MAX_TASK_CHARS
        ):
            raise ValueError("Task must be a non-empty string within the configured size limit.")
        if (
            not isinstance(request.prompt, str)
            or not request.prompt.strip()
            or len(request.prompt) > MAX_PROMPT_CHARS
        ):
            raise ValueError("Prompt must be a non-empty string within the configured size limit.")
        if (
            not isinstance(request.system_prompt, str)
            or len(request.system_prompt) > MAX_SYSTEM_PROMPT_CHARS
        ):
            raise ValueError("System prompt must be text within the configured size limit.")
        if (
            not isinstance(request.history, tuple)
            or len(request.history) > MAX_HISTORY_MESSAGES
        ):
            raise ValueError("Conversation history must be a tuple of at most 40 messages.")
        for message in request.history:
            if (
                not isinstance(message, Mapping)
                or set(message) != {"role", "content"}
                or message["role"] not in {"user", "assistant"}
                or not isinstance(message["content"], str)
                or not message["content"].strip()
                or len(message["content"]) > MAX_HISTORY_MESSAGE_CHARS
            ):
                raise ValueError("Conversation history contains an invalid message.")

        total_input_chars = (
            len(request.task)
            + len(request.prompt)
            + len(request.system_prompt)
            + sum(len(message["content"]) for message in request.history)
        )
        if total_input_chars > MAX_TOTAL_INPUT_CHARS:
            raise ValueError("Combined model input exceeds the configured size limit.")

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
                # Exception messages can contain prompts, credentials, or provider
                # payloads. Keep only a constrained diagnostic code, never exception
                # text, response bodies, prompts, or credentials.
                safe_code = getattr(exc, "safe_error_code", None)
                if not isinstance(safe_code, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,40}", safe_code):
                    safe_code = type(exc).__name__
                attempt = RouteAttempt(
                    provider=spec.provider,
                    model=spec.model,
                    status="failed",
                    error=safe_code,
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
            + "; ".join(
                f"{attempt.provider}/{attempt.model}: {attempt.error}"
                for attempt in attempts
            )
        )

    @staticmethod
    def _validate_spec(spec: ModelSpec) -> None:
        for label, value in (("provider", spec.provider), ("model", spec.model)):
            if (
                not isinstance(value, str)
                or not value
                or value.strip() != value
                or any(character.isspace() for character in value)
            ):
                raise ValueError(f"{label} must be a non-empty token without whitespace.")
        if not spec.capabilities or any(
            not isinstance(capability, str)
            or not capability
            or capability.strip() != capability
            or any(character.isspace() for character in capability)
            for capability in spec.capabilities
        ):
            raise ValueError("At least one valid model capability is required.")
        if not callable(spec.adapter):
            raise TypeError("Model adapter must be callable.")
        if not isinstance(spec.priority, int):
            raise TypeError("Model priority must be an integer.")
        if not isinstance(spec.enabled, bool):
            raise TypeError("Model enabled flag must be a boolean.")
