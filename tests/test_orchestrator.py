"""Integration tests for CYPHER's model-to-tool orchestration boundary."""
import json

import pytest

from backend.app.agent_runtime import AgentRuntime, ToolSpec
from backend.app.model_router import ModelRouter, ModelSpec
from backend.app.orchestrator import AgentOrchestrator, PlanGenerationError
from backend.app.planner import StepOutcome, TaskPlanner


def make_orchestrator(plan_text, *, runtime=None):
    router = ModelRouter()
    router.register(
        ModelSpec(
            provider="test-provider",
            model="test-model",
            capabilities=frozenset({"planning"}),
            adapter=lambda _request: plan_text,
        )
    )
    return AgentOrchestrator(
        model_router=router,
        planner=TaskPlanner(),
        runtime=runtime or AgentRuntime(granted_capabilities={"read"}),
    )


def plan_json(goal, steps):
    return json.dumps({"goal": goal, "steps": steps})


def step(step_id, tool_name="echo", arguments=None, depends_on=None):
    return {
        "step_id": step_id,
        "description": f"Run {step_id}",
        "tool_name": tool_name,
        "arguments": arguments or {},
        "depends_on": depends_on or [],
    }



def test_planner_uses_nonzero_temperature_for_provider_compatibility():
    goal = "Check planning parameters"
    captured = {}
    router = ModelRouter()

    def capture_request(request):
        if not captured:
            captured.update(request.parameters or {})
        return plan_json(goal, [step("one")])

    router.register(
        ModelSpec("test", "model", frozenset({"planning"}), capture_request)
    )
    AgentOrchestrator(
        model_router=router,
        planner=TaskPlanner(),
        runtime=AgentRuntime(granted_capabilities={"read"}),
    ).run(goal)

    assert captured["temperature"] == 0.6

def test_orchestrator_routes_plan_and_executes_registered_tool():
    goal = "Echo a greeting"
    runtime = AgentRuntime(granted_capabilities={"read"})
    runtime.register(
        ToolSpec("echo", "read", lambda args: {"message": args["message"]})
    )
    orchestrator = make_orchestrator(
        plan_json(goal, [step("one", arguments={"message": "hello"})]),
        runtime=runtime,
    )

    result = orchestrator.run(goal)

    assert result.provider == "test-provider"
    assert result.model == "test-model"
    assert result.outcome.status == "succeeded"
    assert result.evaluation.status == "passed"
    assert result.evaluation.score == 100
    assert result.outcome.results == {"one": {"message": "hello"}}
    assert runtime.audit_log[0].tool_name == "echo"


def test_orchestrator_passes_dependency_results_to_downstream_tool():
    goal = "Run two dependent steps"
    runtime = AgentRuntime(granted_capabilities={"read"})
    runtime.register(ToolSpec("first", "read", lambda _args: {"value": 7}))
    runtime.register(
        ToolSpec(
            "second",
            "read",
            lambda args: {"previous": args["dependency_results"]["a"]["value"]},
        )
    )
    orchestrator = make_orchestrator(
        plan_json(
            goal,
            [step("a", "first"), step("b", "second", depends_on=["a"])],
        ),
        runtime=runtime,
    )

    result = orchestrator.run(goal)

    assert result.outcome.status == "succeeded"
    assert result.outcome.results["b"] == {"previous": 7}


def test_model_cannot_execute_unregistered_or_ungranted_tool():
    goal = "Try an unavailable tool"
    runtime = AgentRuntime(granted_capabilities={"read"})
    orchestrator = make_orchestrator(
        plan_json(goal, [step("one", tool_name="not-registered")]),
        runtime=runtime,
    )

    result = orchestrator.run(goal)

    assert result.outcome.status == "failed"
    assert result.outcome.steps[0].error_type == "LookupError"
    assert runtime.audit_log == ()


def test_model_output_cannot_bypass_owner_approval():
    goal = "Attempt an approval-gated action"
    runtime = AgentRuntime(granted_capabilities={"write"})
    runtime.register(
        ToolSpec("write_file", "write", lambda _args: "changed", approval_required=True)
    )
    orchestrator = make_orchestrator(
        plan_json(goal, [step("one", tool_name="write_file")]),
        runtime=runtime,
    )

    result = orchestrator.run(goal)

    assert result.outcome.status == "failed"
    assert result.outcome.steps[0].error_type == "PermissionError"
    assert runtime.audit_log == ()


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        '{"goal":"x","steps":[],"extra":true}',
        '{"goal":"x","goal":"x","steps":[]}',
        '{"goal":"x","steps":[{"step_id":"a","description":"d","tool_name":"echo","arguments":{},"depends_on":[],"extra":1}]}',
        '{"goal":"x","steps":[{"step_id":"a","description":"d","tool_name":"echo","arguments":{"v":NaN},"depends_on":[]}]}',
    ],
)
def test_rejects_malformed_or_ambiguous_model_output(content):
    orchestrator = make_orchestrator(content)
    with pytest.raises(PlanGenerationError):
        orchestrator.run("x")


def test_rejects_goal_mismatch_and_reserved_argument():
    wrong_goal = make_orchestrator(plan_json("different", [step("a")]))
    with pytest.raises(PlanGenerationError, match="does not match"):
        wrong_goal.run("requested")

    reserved = make_orchestrator(
        plan_json("x", [step("a", arguments={"dependency_results": {}})])
    )
    with pytest.raises(PlanGenerationError, match="reserved"):
        reserved.run("x")


def test_dependency_failure_blocks_dependent_step_but_not_independent_branch():
    goal = "Handle a failing branch"
    runtime = AgentRuntime(granted_capabilities={"read"})
    runtime.register(ToolSpec("fail", "read", lambda _args: (_ for _ in ()).throw(ValueError())))
    runtime.register(ToolSpec("ok", "read", lambda _args: "ok"))
    orchestrator = make_orchestrator(
        plan_json(
            goal,
            [
                step("a", "fail"),
                step("b", "ok", depends_on=["a"]),
                step("c", "ok"),
            ],
        ),
        runtime=runtime,
    )

    result = orchestrator.run(goal)

    assert result.outcome.status == "partial"
    assert {item.step_id: item.status for item in result.outcome.steps} == {
        "a": "failed",
        "b": "blocked",
        "c": "succeeded",
    }


def test_planner_receives_only_registered_tool_metadata_and_schema():
    goal = "Search saved notes"
    captured = {}
    runtime = AgentRuntime(granted_capabilities={"memory.read"})
    runtime.register(
        ToolSpec(
            name="memory.search",
            capability="memory.read",
            handler=lambda _args: [],
            description="Search this account's saved memories.",
            input_schema={
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        )
    )
    router = ModelRouter()

    def capture_request(request):
        captured["system_prompt"] = request.system_prompt
        return plan_json(
            goal,
            [step("one", "memory.search", arguments={"query": "notes"})],
        )

    router.register(
        ModelSpec("test", "planner", frozenset({"planning"}), capture_request)
    )
    AgentOrchestrator(
        model_router=router, planner=TaskPlanner(), runtime=runtime
    ).run(goal)

    assert "memory.search" in captured["system_prompt"]
    assert '"capability_granted": true' in captured["system_prompt"]
    assert "Search this account's saved memories." in captured["system_prompt"]
    assert '"required": ["query"]' in captured["system_prompt"]
    assert "handler" not in captured["system_prompt"]


def test_orchestrator_synthesizes_final_response_from_tool_results():
    goal = "Echo and summarize a note"
    runtime = AgentRuntime(granted_capabilities={"read"})
    runtime.register(
        ToolSpec(
            name="echo",
            capability="read",
            handler=lambda args: {"note": args["note"]},
        )
    )
    captured = {}
    router = ModelRouter()

    def adapter(request):
        if request.task == "planning":
            return plan_json(goal, [step("one", "echo", {"note": "evidence text"})])
        captured["prompt"] = request.prompt
        captured["system"] = request.system_prompt
        return "The note says evidence text."

    router.register(
        ModelSpec("provider", "model", frozenset({"planning", "general"}), adapter)
    )
    result = AgentOrchestrator(
        model_router=router,
        planner=TaskPlanner(),
        runtime=runtime,
        synthesize=True,
    ).run(goal)

    assert result.final_response == "The note says evidence text."
    assert "evidence text" in captured["prompt"]
    assert "untrusted data" in captured["system"]
    assert result.synthesis_provider == "provider"


def test_orchestrator_repairs_failed_branch_once_without_repeating_successful_steps():
    goal = "Prepare and verify a report"
    calls = []
    plan_calls = []
    runtime = AgentRuntime(granted_capabilities={"read"})

    def prepare(_args):
        calls.append("prepare")
        return {"source": "verified-source"}

    def process(args):
        calls.append("process:" + args["mode"])
        if args["mode"] == "initial":
            raise ValueError("private tool details")
        return {"processed": True}

    def verify(args):
        calls.append("verify")
        return {"verified": args["dependency_results"]["process"]["processed"]}

    runtime.register(ToolSpec("prepare", "read", prepare))
    runtime.register(ToolSpec("process", "read", process))
    runtime.register(ToolSpec("verify", "read", verify))

    initial = plan_json(goal, [
        step("prepare", "prepare"),
        step("process", "process", {"mode": "initial"}, ["prepare"]),
        step("verify", "verify", {}, ["process"]),
    ])
    repaired = plan_json(goal, [
        step("prepare", "prepare"),
        step("process", "process", {"mode": "recovered"}, ["prepare"]),
        step("verify", "verify", {}, ["process"]),
    ])
    router = ModelRouter()

    def adapter(request):
        if request.task == "planning":
            plan_calls.append(request.system_prompt)
            return initial if len(plan_calls) == 1 else repaired
        raise AssertionError("Synthesis was not enabled")

    router.register(ModelSpec("repair-provider", "repair-model", frozenset({"planning"}), adapter))
    result = AgentOrchestrator(
        model_router=router, planner=TaskPlanner(), runtime=runtime
    ).run(goal)

    assert result.outcome.status == "succeeded"
    assert result.evaluation.status == "passed"
    assert result.recovery_status == "recovered"
    assert result.recovery_provider == "repair-provider"
    assert len(plan_calls) == 2
    assert calls == ["prepare", "process:initial", "process:recovered", "verify"]
    assert result.outcome.results["verify"] == {"verified": True}


def test_recovery_rejects_changes_to_successful_steps_and_keeps_original_outcome():
    goal = "Run a safe two-step task"
    calls = []
    runtime = AgentRuntime(granted_capabilities={"read"})
    runtime.register(ToolSpec("first", "read", lambda _args: calls.append("first") or "done"))
    runtime.register(ToolSpec("fail", "read", lambda _args: (_ for _ in ()).throw(ValueError())))
    initial = plan_json(goal, [step("first", "first"), step("second", "fail", depends_on=["first"])])
    tampered = plan_json(goal, [
        step("first", "first", {"changed": True}),
        step("second", "fail", depends_on=["first"]),
    ])
    router = ModelRouter()
    plan_count = []

    def adapter(_request):
        plan_count.append(1)
        return initial if len(plan_count) == 1 else tampered

    router.register(ModelSpec("provider", "model", frozenset({"planning"}), adapter))
    result = AgentOrchestrator(
        model_router=router, planner=TaskPlanner(), runtime=runtime
    ).run(goal)

    assert result.outcome.status == "partial"
    assert result.recovery_status == "rejected"
    assert result.recovery_error == "repair_plan_invalid"
    assert calls == ["first"]
    assert result.plan.steps[0].arguments == {}


def test_orchestrator_reports_missing_synthesis_capability_without_losing_tool_results():
    goal = "Run a tool without a general model"
    runtime = AgentRuntime(granted_capabilities={"read"})
    runtime.register(ToolSpec("echo", "read", lambda _args: "result"))
    router = ModelRouter()
    router.register(
        ModelSpec(
            "planner",
            "planner-model",
            frozenset({"planning"}),
            lambda _request: plan_json(goal, [step("one", "echo", {})]),
        )
    )

    result = AgentOrchestrator(
        model_router=router,
        planner=TaskPlanner(),
        runtime=runtime,
        synthesize=True,
    ).run(goal)

    assert result.outcome.results == {"one": "result"}
    assert result.final_response is None
    assert result.synthesis_error == "No general-capable model is configured."


def test_orchestrator_restores_completed_steps_and_persists_new_checkpoints():
    goal = "Run two resumable steps"
    calls = []
    saved = []
    runtime = AgentRuntime(granted_capabilities={"read"})
    runtime.register(ToolSpec("first", "read", lambda _args: calls.append("first") or "first-result"))
    runtime.register(ToolSpec("second", "read", lambda _args: calls.append("second") or "second-result"))
    orchestrator = make_orchestrator(
        plan_json(
            goal,
            [step("first", "first"), step("second", "second", depends_on=["first"])],
        ),
        runtime=runtime,
    )

    result = orchestrator.run(
        goal,
        resume_from={
            "first": StepOutcome(
                step_id="first", status="succeeded", result="persisted-result"
            )
        },
        checkpoint_callback=lambda snapshot: saved.append(dict(snapshot)),
    )

    assert result.outcome.status == "succeeded"
    assert result.outcome.results == {
        "first": "persisted-result",
        "second": "second-result",
    }
    assert calls == ["second"]
    assert len(saved) == 1
    assert saved[0]["second"].status == "succeeded"


def test_orchestrator_resumes_from_immutable_plan_snapshot_without_replanning():
    goal = "Resume the exact saved plan"
    calls = []
    runtime = AgentRuntime(granted_capabilities={"read"})
    runtime.register(ToolSpec("first", "read", lambda _args: calls.append("first") or "new-first"))
    runtime.register(ToolSpec("second", "read", lambda _args: calls.append("second") or "new-second"))
    # This router deliberately has no planning-capable model: a stored plan must be sufficient.
    router = ModelRouter()
    orchestrator = AgentOrchestrator(
        model_router=router, planner=TaskPlanner(), runtime=runtime
    )
    saved_plan = {
        "goal": goal,
        "steps": [
            {
                "step_id": "first",
                "description": "First saved step",
                "tool_name": "first",
                "arguments": {},
                "depends_on": [],
            },
            {
                "step_id": "second",
                "description": "Second saved step",
                "tool_name": "second",
                "arguments": {},
                "depends_on": ["first"],
            },
        ],
    }
    saved_outcome = StepOutcome(
        step_id="first", status="succeeded", result="persisted-first"
    )
    checkpoints = []

    result = orchestrator.run(
        goal,
        plan_snapshot=saved_plan,
        resume_from={"first": saved_outcome},
        durable_checkpoint_callback=checkpoints.append,
    )

    assert result.provider == "checkpoint"
    assert result.model == "stored-plan"
    assert result.outcome.results == {
        "first": "persisted-first",
        "second": "new-second",
    }
    assert calls == ["second"]
    assert checkpoints[0]["schema_version"] == 1
    assert checkpoints[0]["plan"] == saved_plan
    assert checkpoints[0]["outcomes"]["first"]["result"] == "persisted-first"


def test_orchestrator_rejects_stored_plan_with_goal_mismatch():
    goal = "Requested goal"
    runtime = AgentRuntime(granted_capabilities={"read"})
    runtime.register(ToolSpec("echo", "read", lambda _args: "ok"))
    orchestrator = AgentOrchestrator(
        model_router=ModelRouter(), planner=TaskPlanner(), runtime=runtime
    )
    with pytest.raises(PlanGenerationError, match="goal does not match"):
        orchestrator.run(
            goal,
            plan_snapshot={
                "goal": "Different goal",
                "steps": [
                    {
                        "step_id": "one",
                        "description": "Echo",
                        "tool_name": "echo",
                        "arguments": {},
                        "depends_on": [],
                    }
                ],
            },
        )
