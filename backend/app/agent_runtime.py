"""Extensible tool runtime for CYPHER's agent core.

The runtime does not decide the owner's goals. The owner supplies tool handlers
and capability grants; the runtime provides consistent dispatch and an audit trail.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping


ToolHandler = Callable[[Mapping[str, Any]], Any]
ApprovalHandler = Callable[[str, str, Mapping[str, Any]], bool]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    capability: str
    handler: ToolHandler
    approval_required: bool = False


@dataclass(frozen=True)
class ToolExecution:
    tool_name: str
    capability: str
    status: str
    result: Any
    timestamp: str


class AgentRuntime:
    """Dispatch owner-registered tools under owner-configured capability grants."""

    def __init__(
        self,
        *,
        granted_capabilities: set[str] | None = None,
        approval_handler: ApprovalHandler | None = None,
    ) -> None:
        self._granted_capabilities = set(granted_capabilities or ())
        self._approval_handler = approval_handler or (lambda _tool, _cap, _args: False)
        self._tools: dict[str, ToolSpec] = {}
        self._audit_log: list[ToolExecution] = []

    @property
    def granted_capabilities(self) -> frozenset[str]:
        return frozenset(self._granted_capabilities)

    @property
    def audit_log(self) -> tuple[ToolExecution, ...]:
        return tuple(self._audit_log)

    def grant(self, capability: str) -> None:
        self._validate_name(capability, "capability")
        self._granted_capabilities.add(capability)

    def revoke(self, capability: str) -> None:
        self._granted_capabilities.discard(capability)

    def register(self, spec: ToolSpec) -> None:
        self._validate_name(spec.name, "tool name")
        self._validate_name(spec.capability, "capability")
        if not callable(spec.handler):
            raise TypeError("Tool handler must be callable.")
        self._tools[spec.name] = spec

    def execute(self, tool_name: str, arguments: Mapping[str, Any] | None = None) -> ToolExecution:
        spec = self._tools.get(tool_name)
        if spec is None:
            raise LookupError(f"Tool is not registered: {tool_name}")

        args = dict(arguments or {})
        if spec.capability not in self._granted_capabilities:
            raise PermissionError(f"Capability has not been granted: {spec.capability}")

        if spec.approval_required and not self._approval_handler(
            spec.name, spec.capability, args
        ):
            raise PermissionError(f"Owner approval was not granted for tool: {spec.name}")

        result = spec.handler(args)
        execution = ToolExecution(
            tool_name=spec.name,
            capability=spec.capability,
            status="success",
            result=result,
            timestamp=datetime.now(timezone.utc).isoformat(),
        )
        self._audit_log.append(execution)
        return execution

    @staticmethod
    def _validate_name(value: str, field: str) -> None:
        if not value or value.strip() != value or any(ch.isspace() for ch in value):
            raise ValueError(f"{field} must be a non-empty token without whitespace.")
