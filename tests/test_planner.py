"""Tests for CYPHER's dependency-aware task planner."""
import pytest

from backend.app.planner import (
    Plan,
    PlanStep,
    PlanValidationError,
    TaskPlanner,
)


def test_plan_is_ordered_by_dependencies_not_input_order():
    planner = TaskPlanner()
    plan = Plan(
        goal="prepare a report",
        steps=(
            PlanStep("publish", "Publish report", depends_on=("write",)),
            PlanStep("write", "Write report", depends_on=("research",)),
            PlanStep("research", "Research topic"),
        ),
    )

    assert planner.validate(plan) == ("research", "write", "publish")


def test_executor_receives_only_direct_dependency_results():
    planner = TaskPlanner()
    plan = Plan(
        goal="make summary",
        steps=(
            PlanStep("a", "Collect data"),
            PlanStep("b", "Analyze", depends_on=("a",)),
            PlanStep("c", "Summarize", depends_on=("b",)),
        ),
    )
    seen = []

    def executor(step, dependencies):
        seen.append((step.step_id, dict(dependencies)))
        return f"result-{step.step_id}"

    outcome = planner.execute(plan, executor)

    assert outcome.status == "succeeded"
    assert seen == [
        ("a", {}),
        ("b", {"a": "result-a"}),
        ("c", {"b": "result-b"}),
    ]
    assert outcome.results == {
        "a": "result-a",
        "b": "result-b",
        "c": "result-c",
    }


def test_failed_step_blocks_dependents_but_independent_steps_continue():
    planner = TaskPlanner()
    plan = Plan(
        goal="independent branches",
        steps=(
            PlanStep("start", "Start"),
            PlanStep("dependent", "Needs start", depends_on=("start",)),
            PlanStep("independent", "Independent work"),
            PlanStep("last", "Needs dependent", depends_on=("dependent",)),
        ),
    )
    called = []

    def executor(step, _dependencies):
        called.append(step.step_id)
        if step.step_id == "start":
            raise RuntimeError("sensitive exception details")
        return step.step_id

    outcome = planner.execute(plan, executor)
    states = {item.step_id: item.status for item in outcome.steps}

    assert outcome.status == "partial"
    assert states == {
        "start": "failed",
        "dependent": "blocked",
        "independent": "succeeded",
        "last": "blocked",
    }
    assert called == ["start", "independent"]
    failed = next(item for item in outcome.steps if item.step_id == "start")
    assert failed.error_type == "RuntimeError"


def test_rejects_duplicate_ids_unknown_dependencies_and_self_dependency():
    planner = TaskPlanner()
    with pytest.raises(PlanValidationError, match="Duplicate step_id"):
        planner.validate(Plan("goal", (PlanStep("a", "one"), PlanStep("a", "two"))))
    with pytest.raises(PlanValidationError, match="Unknown dependency"):
        planner.validate(Plan("goal", (PlanStep("a", "one", ("missing",)),)))
    with pytest.raises(PlanValidationError, match="cannot depend on itself"):
        planner.validate(Plan("goal", (PlanStep("a", "one", ("a",)),)))


def test_rejects_dependency_cycles():
    planner = TaskPlanner()
    plan = Plan(
        "cycle",
        (
            PlanStep("a", "A", ("b",)),
            PlanStep("b", "B", ("a",)),
        ),
    )
    with pytest.raises(PlanValidationError, match="cycle"):
        planner.validate(plan)


def test_rejects_empty_plan_and_invalid_step_fields():
    planner = TaskPlanner()
    with pytest.raises(PlanValidationError, match="at least one step"):
        planner.validate(Plan("goal", ()))
    with pytest.raises(PlanValidationError):
        planner.validate(Plan("goal", (PlanStep("bad id", "Description"),)))
    with pytest.raises(PlanValidationError):
        planner.validate(Plan("goal", (PlanStep("ok", " "),)))


def test_executor_must_be_callable():
    with pytest.raises(TypeError, match="executor"):
        TaskPlanner().execute(
            Plan("goal", (PlanStep("one", "Do it"),)),
            executor=None,
        )
