"""Tests for deterministic agent self-evaluation."""
import pytest

from backend.app.planner import Plan, PlanOutcome, PlanStep, StepOutcome
from backend.app.self_evaluator import SelfEvaluator


def test_evaluator_scores_complete_execution():
    plan = Plan("goal", (PlanStep("a", "Search", tool_name="web.search"),))
    outcome = PlanOutcome(
        "goal",
        "succeeded",
        (StepOutcome("a", "succeeded", result=[{"url": "https://example.test"}]),),
    )

    report = SelfEvaluator().evaluate(plan, outcome)

    assert report.status == "passed"
    assert report.score == 100
    assert report.completed_steps == 1
    assert report.failed_steps == 0


def test_evaluator_flags_empty_research_results():
    plan = Plan("goal", (PlanStep("a", "Search", tool_name="web.search"),))
    outcome = PlanOutcome(
        "goal", "succeeded", (StepOutcome("a", "succeeded", result=[]),)
    )

    report = SelfEvaluator().evaluate(plan, outcome)

    assert report.status == "partial"
    assert report.score == 100
    assert report.warnings == ("Research step a returned no sources.",)


def test_evaluator_reports_failed_and_blocked_steps():
    plan = Plan(
        "goal",
        (
            PlanStep("a", "First", tool_name="memory.search"),
            PlanStep("b", "Second", depends_on=("a",), tool_name="memory.save"),
        ),
    )
    outcome = PlanOutcome(
        "goal",
        "failed",
        (
            StepOutcome("a", "failed", error_type="PermissionError"),
            StepOutcome("b", "blocked", error_type="DependencyFailed"),
        ),
    )

    report = SelfEvaluator().evaluate(plan, outcome)

    assert report.status == "failed"
    assert report.score == 0
    assert report.failed_steps == 1
    assert report.blocked_steps == 1
    assert len(report.warnings) == 2


def test_evaluator_rejects_mismatched_plan_and_outcome():
    plan = Plan("goal", (PlanStep("a", "A", tool_name="memory.search"),))
    outcome = PlanOutcome("other", "succeeded", ())
    with pytest.raises(ValueError):
        SelfEvaluator().evaluate(plan, outcome)
