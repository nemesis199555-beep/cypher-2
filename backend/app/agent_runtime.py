"""Extensible tool runtime for CYPHER's agent core.

The runtime does not decide the owner's goals. The owner supplies tool handlers
and capability grants; the runtime provides consistent dispatch and an audit trail.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping
import json


ToolHandler = Callable[[Mapping[str, Any]], Any]
ApprovalHandler = Callable[[str, str, Mapping[str, Any]], bool]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    capability: str
    handler: ToolHandler
    approval_required: bool = False
    description: str = ""
    input_schema: Mapping[str, Any] | None = None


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

    @property
    def tool_catalog(self) -> tuple[dict[str, Any], ...]:
        return tuple(
            {
                "name": spec.name,
                "capability": spec.capability,
                "description": spec.description,
                "approval_required": spec.approval_required,
                "capability_granted": spec.capability in self._granted_capabilities,
                "input_schema": dict(spec.input_schema or {}),
            }
            for spec in sorted(self._tools.values(), key=lambda item: item.name)
        )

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
        if not isinstance(spec.approval_required, bool):
            raise TypeError("approval_required must be a boolean.")
        if not isinstance(spec.description, str):
            raise TypeError("Tool description must be a string.")
        if spec.input_schema is not None and not isinstance(spec.input_schema, Mapping):
            raise TypeError("Tool input_schema must be a mapping.")
        try:
            schema_json = json.dumps(spec.input_schema or {}, allow_nan=False)
        except (TypeError, ValueError):
            raise ValueError("Tool input_schema must contain JSON-compatible values.") from None
        if len(schema_json) > 8_000:
            raise ValueError("Tool input_schema exceeds the size limit.")
        self._tools[spec.name] = spec

    def execute(
        self,
        tool_name: str,
        arguments: Mapping[str, Any] | None = None,
        *,
        dependency_results: Mapping[str, Any] | None = None,
    ) -> ToolExecution:
        spec = self._tools.get(tool_name)
        if spec is None:
            raise LookupError(f"Tool is not registered: {tool_name}")

        args = dict(arguments or {})
        self._validate_arguments(spec.input_schema or {}, args)
        if spec.capability not in self._granted_capabilities:
            raise PermissionError(f"Capability has not been granted: {spec.capability}")

        if spec.approval_required and not self._approval_handler(
            spec.name, spec.capability, args
        ):
            raise PermissionError(f"Owner approval was not granted for tool: {spec.name}")

        handler_args = dict(args)
        if dependency_results:
            handler_args["dependency_results"] = dict(dependency_results)
        result = spec.handler(handler_args)
        execution = ToolExecution(
            tool_name=spec.name,
            capability=spec.capability,
            status="success",
            result=result,
            timestamp=datetime.now(timezone.utc).isoformat(),
        )
        self._audit_log.append(execution)
        return execution

    @classmethod
    def _validate_arguments(cls, schema: Mapping[str, Any], arguments: Mapping[str, Any]) -> None:
        if not schema:
            return
        if schema.get("type") != "object":
            raise ValueError("Tool input schema must declare an object type.")
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        additional = schema.get("additionalProperties", False)
        if not isinstance(properties, Mapping) or not isinstance(required, list):
            raise ValueError("Tool input schema is invalid.")
        if any(not isinstance(key, str) for key in properties):
            raise ValueError("Tool input schema contains an invalid property name.")
        if any(not isinstance(key, str) for key in required):
            raise ValueError("Tool input schema contains an invalid required field.")
        missing = set(required) - set(arguments)
        if missing:
            raise ValueError("Required tool arguments are missing: " + ", ".join(sorted(missing)))
        unknown = set(arguments) - set(properties)
        if unknown and additional is not True:
            raise ValueError("Unexpected tool arguments: " + ", ".join(sorted(unknown)))
        for key, value in arguments.items():
            rule = properties.get(key)
            if rule is None:
                continue
            if not isinstance(rule, Mapping):
                raise ValueError("Tool property schema is invalid.")
            expected = rule.get("type")
            valid = {
                "string": lambda v: isinstance(v, str),
                "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
                "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
                "boolean": lambda v: isinstance(v, bool),
                "object": lambda v: isinstance(v, Mapping),
                "array": lambda v: isinstance(v, list),
            }.get(expected)
            if valid is None or not valid(value):
                raise ValueError(f"Tool argument {key!r} has an invalid type.")
            if "enum" in rule and value not in rule["enum"]:
                raise ValueError(f"Tool argument {key!r} is not an allowed value.")
            if isinstance(value, str):
                if "minLength" in rule and len(value) < rule["minLength"]:
                    raise ValueError(f"Tool argument {key!r} is too short.")
                if "maxLength" in rule and len(value) > rule["maxLength"]:
                    raise ValueError(f"Tool argument {key!r} is too long.")
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                if "minimum" in rule and value < rule["minimum"]:
                    raise ValueError(f"Tool argument {key!r} is below its minimum.")
                if "maximum" in rule and value > rule["maximum"]:
                    raise ValueError(f"Tool argument {key!r} exceeds its maximum.")
            if isinstance(value, list):
                if "maxItems" in rule and len(value) > rule["maxItems"]:
                    raise ValueError(f"Tool argument {key!r} has too many items.")
                item_rule = rule.get("items")
                if item_rule and isinstance(item_rule, Mapping):
                    item_type = item_rule.get("type")
                    checks = {
                        "string": lambda v: isinstance(v, str),
                        "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
                    }
                    checker = checks.get(item_type)
                    if checker is None or any(not checker(item) for item in value):
                        raise ValueError(f"Tool argument {key!r} contains an invalid item.")

    @staticmethod
    def _validate_name(value: str, field: str) -> None:
        if not value or value.strip() != value or any(ch.isspace() for ch in value):
            raise ValueError(f"{field} must be a non-empty token without whitespace.")
