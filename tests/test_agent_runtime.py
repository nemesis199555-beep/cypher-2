"""Tests for the owner-configurable CYPHER agent tool runtime."""
import pytest

from backend.app.agent_runtime import AgentRuntime, ToolSpec


def test_registered_tool_runs_when_owner_grants_capability():
    runtime = AgentRuntime(granted_capabilities={"notes.write"})
    runtime.register(
        ToolSpec(
            name="notes.create",
            capability="notes.write",
            handler=lambda args: {"saved": args["text"]},
        )
    )

    execution = runtime.execute("notes.create", {"text": "hello"})

    assert execution.status == "success"
    assert execution.result == {"saved": "hello"}
    assert len(runtime.audit_log) == 1
    assert runtime.audit_log[0] == execution


def test_tool_cannot_run_without_owner_grant():
    runtime = AgentRuntime()
    runtime.register(
        ToolSpec(name="files.read", capability="files.read", handler=lambda _args: "ok")
    )

    with pytest.raises(PermissionError):
        runtime.execute("files.read")


def test_owner_can_grant_and_revoke_capabilities():
    runtime = AgentRuntime()
    runtime.register(
        ToolSpec(name="web.search", capability="web.search", handler=lambda _args: "ok")
    )

    runtime.grant("web.search")
    assert runtime.execute("web.search").result == "ok"

    runtime.revoke("web.search")
    with pytest.raises(PermissionError):
        runtime.execute("web.search")


def test_approval_required_tool_needs_owner_approval():
    denied = AgentRuntime(
        granted_capabilities={"system.change"},
        approval_handler=lambda _tool, _capability, _args: False,
    )
    denied.register(
        ToolSpec(
            name="system.change",
            capability="system.change",
            handler=lambda _args: "changed",
            approval_required=True,
        )
    )
    with pytest.raises(PermissionError):
        denied.execute("system.change")

    approved = AgentRuntime(
        granted_capabilities={"system.change"},
        approval_handler=lambda _tool, _capability, _args: True,
    )
    approved.register(
        ToolSpec(
            name="system.change",
            capability="system.change",
            handler=lambda _args: "changed",
            approval_required=True,
        )
    )
    assert approved.execute("system.change").result == "changed"


def test_unknown_tool_and_invalid_names_are_rejected():
    runtime = AgentRuntime()
    with pytest.raises(LookupError):
        runtime.execute("missing.tool")
    with pytest.raises(ValueError):
        runtime.grant("not valid")


def test_tool_catalog_exposes_descriptions_and_json_schemas_only():
    runtime = AgentRuntime()
    runtime.register(
        ToolSpec(
            name="notes.search",
            capability="memory.read",
            handler=lambda _args: [],
            description="Search the current owner's saved notes.",
            input_schema={
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        )
    )

    catalog = runtime.tool_catalog
    assert catalog[0]["name"] == "notes.search"
    assert catalog[0]["description"] == "Search the current owner's saved notes."
    assert catalog[0]["input_schema"]["required"] == ["query"]
    assert "handler" not in catalog[0]


def test_tool_arguments_are_validated_against_registered_schema():
    runtime = AgentRuntime(granted_capabilities={"notes.write"})
    runtime.register(
        ToolSpec(
            name="notes.create",
            capability="notes.write",
            handler=lambda args: args["text"],
            input_schema={
                "type": "object",
                "properties": {"text": {"type": "string", "minLength": 1, "maxLength": 20}},
                "required": ["text"],
                "additionalProperties": False,
            },
        )
    )

    assert runtime.execute("notes.create", {"text": "hello"}).result == "hello"
    with pytest.raises(ValueError, match="Required"):
        runtime.execute("notes.create", {})
    with pytest.raises(ValueError, match="Unexpected"):
        runtime.execute("notes.create", {"text": "hello", "extra": True})
    with pytest.raises(ValueError, match="invalid type"):
        runtime.execute("notes.create", {"text": 123})


def test_tool_catalog_marks_capability_grants():
    runtime = AgentRuntime(granted_capabilities={"notes.read"})
    runtime.register(ToolSpec("notes.search", "notes.read", lambda _args: []))
    runtime.register(ToolSpec("notes.delete", "notes.write", lambda _args: None))

    catalog = {item["name"]: item for item in runtime.tool_catalog}
    assert catalog["notes.search"]["capability_granted"] is True
    assert catalog["notes.delete"]["capability_granted"] is False
