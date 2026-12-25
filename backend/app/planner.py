"""Deterministic task planning and dependency-aware execution for CYPHER.

The planner does not invent goals or call external tools itself. A model or owner
may propose a Plan; this module validates its dependency graph and delegates each
ready step to an injected executor.
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Mapping


@dataclass(frozen=True)
class PlanStep:
    step_id: str
    description: str
    depends_on: tuple[str, ...] = ()
    tool_name: str | None = None
    arguments: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Plan:
    goal: str
    steps: tuple[PlanStep, ...]


@dataclass(frozen=True)
class StepOutcome:
    step_id: str
    status: str
    result: Any = None
    error_type: str | None = None
    timestamp: str = ""


@dataclass(frozen=True)
class PlanOutcome:
    goal: str
    status: str
    steps: tuple[StepOutcome, ...]

    @property
    def results(self) -> Mapping[str, Any]:
        return {
            step.step_id: step.result
            for step in self.steps
            if step.status == "succeeded"
        }


StepExecutor = Callable[[PlanStep, Mapping[str, Any]], Any]


class PlanValidationError(ValueError):
    """The proposed plan is incomplete or contains an invalid dependency graph."""


class TaskPlanner:
    """Validate plans and execute steps in dependency order."""

    def validate(self, plan: Plan) -> tuple[str, ...]:
        if not isinstance(plan.goal, str) or not plan.goal.strip():
            raise PlanValidationError("Plan goal is required.")
        if not plan.steps:
            raise PlanValidationError("A plan must contain at least one step.")

        by_id: dict[str, PlanStep] = {}
        for step in plan.steps:
            if not self._valid_token(step.step_id):
                raise PlanValidationError("Every step needs a valid unique step_id.")
            if step.step_id in by_id:
                raise PlanValidationError(f"Duplicate step_id: {step.step_id}")
            if not isinstance(step.description, str) or not step.description.strip():
                raise PlanValidationError(f"Step description is required: {step.step_id}")
            if step.tool_name is not None and not self._valid_token(step.tool_name):
                raise PlanValidationError(f"Invalid tool name: {step.step_id}")
            if not isinstance(step.arguments, Mapping):
                raise PlanValidationError(f"Step arguments must be a mapping: {step.step_id}")
            by_id[step.step_id] = step

        for step in plan.steps:
            if len(set(step.depends_on)) != len(step.depends_on):
                raise PlanValidationError(f"Duplicate dependency in step: {step.step_id}")
            for dependency in step.depends_on:
                if dependency == step.step_id:
                    raise PlanValidationError(f"Step cannot depend on itself: {step.step_id}")
                if dependency not in by_id:
                    raise PlanValidationError(
                        f"Unknown dependency {dependency!r} in step {step.step_id!r}"
                    )

        # Stable Kahn topological sort: ties preserve the owner's declared order.
        order_index = {step.step_id: index for index, step in enumerate(plan.steps)}
        remaining = {step.step_id: set(step.depends_on) for step in plan.steps}
        ordered: list[str] = []
        while remaining:
            ready = sorted(
                (step_id for step_id, deps in remaining.items() if not deps),
                key=order_index.__getitem__,
            )
            if not ready:
                raise PlanValidationError("Plan contains a dependency cycle.")
            for step_id in ready:
                ordered.append(step_id)
                del remaining[step_id]
            for deps in remaining.values():
                deps.difference_update(ready)
        return tuple(ordered)

    def execute(
        self,
        plan: Plan,
        executor: StepExecutor,
        *,
        resume_from: Mapping[str, StepOutcome] | None = None,
        checkpoint_callback: Callable[[Mapping[str, StepOutcome]], None] | None = None,
    ) -> PlanOutcome:
        if not callable(executor):
            raise TypeError("executor must be callable.")
        if checkpoint_callback is not None and not callable(checkpoint_callback):
            raise TypeError("checkpoint_callback must be callable.")
        order = self.validate(plan)
        by_id = {step.step_id: step for step in plan.steps}
        outcomes: dict[str, StepOutcome] = dict(resume_from or {})
        unknown = set(outcomes) - set(by_id)
        if unknown:
            raise PlanValidationError("Checkpoint contains unknown step IDs.")
        allowed_statuses = {"succeeded", "failed", "blocked"}
        for step_id, outcome in outcomes.items():
            if not isinstance(outcome, StepOutcome) or outcome.step_id != step_id or outcome.status not in allowed_statuses:
                raise PlanValidationError("Checkpoint contains an invalid step outcome.")
            for dependency in by_id[step_id].depends_on:
                if dependency not in outcomes:
                    raise PlanValidationError("Checkpoint is missing a completed dependency.")
                if outcome.status == "succeeded" and outcomes[dependency].status != "succeeded":
                    raise PlanValidationError("Checkpoint marks a step succeeded despite a failed dependency.")
        results: dict[str, Any] = {
            step_id: outcome.result
            for step_id, outcome in outcomes.items()
            if outcome.status == "succeeded"
        }

        for step_id in order:
            if step_id in outcomes:
                continue
            step = by_id[step_id]
            blocked_by = [
                dependency
                for dependency in step.depends_on
                if outcomes[dependency].status != "succeeded"
            ]
            now = datetime.now(timezone.utc).isoformat()
            if blocked_by:
                outcomes[step_id] = StepOutcome(
                    step_id=step_id,
                    status="blocked",
                    error_type="DependencyFailed",
                    timestamp=now,
                )
                if checkpoint_callback is not None:
                    checkpoint_callback(dict(outcomes))
                continue

            dependency_results = {
                dependency: results[dependency] for dependency in step.depends_on
            }
            try:
                result = executor(step, dependency_results)
            except Exception as exc:
                # Avoid retaining provider/tool exception messages, which may contain
                # credentials, prompts, or private input.
                outcomes[step_id] = StepOutcome(
                    step_id=step_id,
                    status="failed",
                    error_type=type(exc).__name__,
                    timestamp=now,
                )
                if checkpoint_callback is not None:
                    checkpoint_callback(dict(outcomes))
                continue

            results[step_id] = result
            outcomes[step_id] = StepOutcome(
                step_id=step_id,
                status="succeeded",
                result=result,
                timestamp=now,
            )
            if checkpoint_callback is not None:
                checkpoint_callback(dict(outcomes))

        ordered_outcomes = tuple(outcomes[step_id] for step_id in order)
        status = (
            "succeeded"
            if all(item.status == "succeeded" for item in ordered_outcomes)
            else "partial"
            if any(item.status == "succeeded" for item in ordered_outcomes)
            else "failed"
        )
        return PlanOutcome(goal=plan.goal, status=status, steps=ordered_outcomes)

    @staticmethod
    def _valid_token(value: Any) -> bool:
        return (
            isinstance(value, str)
            and bool(value)
            and value.strip() == value
            and not any(character.isspace() for character in value)
        )
