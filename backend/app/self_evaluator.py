"""Deterministic post-run quality checks for agent execution outcomes."""
from dataclasses import dataclass

from .planner import Plan, PlanOutcome


@dataclass(frozen=True)
class EvaluationReport:
    status: str
    score: int
    completed_steps: int
    failed_steps: int
    blocked_steps: int
    warnings: tuple[str, ...]
    next_action: str


class SelfEvaluator:
    """Evaluate execution completeness and observable tool-output quality.

    This is a deterministic execution evaluator, not a semantic proof that an
    answer is factually correct. High-impact outputs still need source review.
    """

    def evaluate(self, plan: Plan, outcome: PlanOutcome) -> EvaluationReport:
        if plan.goal != outcome.goal or len(plan.steps) != len(outcome.steps):
            raise ValueError("Plan and outcome do not describe the same execution.")

        completed = sum(step.status == "succeeded" for step in outcome.steps)
        failed = sum(step.status == "failed" for step in outcome.steps)
        blocked = sum(step.status == "blocked" for step in outcome.steps)
        total = len(outcome.steps)
        warnings: list[str] = []
        by_id = {step.step_id: step for step in plan.steps}
        for result in outcome.steps:
            step = by_id[result.step_id]
            if result.status == "failed":
                warnings.append(
                    f"Step {result.step_id} failed with {result.error_type or 'unknown error'}."
                )
            elif result.status == "blocked":
                warnings.append(f"Step {result.step_id} was blocked by a failed dependency.")
            elif step.tool_name == "web.search" and result.result == []:
                warnings.append(f"Research step {result.step_id} returned no sources.")
            elif isinstance(result.result, str) and not result.result.strip():
                warnings.append(f"Step {result.step_id} returned empty text.")

        score = max(0, (round((completed / total) * 100) if total else 0) - 15 * len(warnings))

        if completed == total and not warnings:
            status = "passed"
            next_action = "Review the returned evidence and confirm the result meets the original goal."
        elif completed:
            status = "partial"
            next_action = "Inspect failed or blocked steps, then submit a focused follow-up for unfinished work."
        else:
            status = "failed"
            next_action = "Check provider availability, granted capabilities, and tool arguments before retrying."

        return EvaluationReport(
            status=status,
            score=score,
            completed_steps=completed,
            failed_steps=failed,
            blocked_steps=blocked,
            warnings=tuple(warnings),
            next_action=next_action,
        )
