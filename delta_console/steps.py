"""A phased, resumable step runner. It knows nothing of what its steps do."""

from collections.abc import Callable
from dataclasses import dataclass, field

PASS = "PASS"
FAIL = "FAIL"
SKIP = "SKIP"
PLANNED = "PLANNED"


@dataclass
class Step:
    name: str  # "<phase>:<step>"
    run: Callable[[], str | None]
    readonly: bool = False  # runs even under a dry run

    @property
    def phase(self) -> str:
        return self.name.split(":", 1)[0]


@dataclass
class StepResult:
    name: str
    status: str
    detail: str = ""


@dataclass
class RunResult:
    steps: list[StepResult] = field(default_factory=list)
    dry_run: bool = False

    @property
    def success(self) -> bool:
        return not any(step.status == FAIL for step in self.steps)

    @property
    def errors(self) -> list[str]:
        return [f"{s.name}: {s.detail}" for s in self.steps if s.status == FAIL]

    def status_of(self, name: str) -> str | None:
        return next((step.status for step in self.steps if step.name == name), None)


def selectors(steps: list[Step]) -> list[str]:
    """Every phase in first-seen order, then every step name."""
    return [*dict.fromkeys(step.phase for step in steps), *(step.name for step in steps)]


def _matches(steps: list[Step], selector: str) -> list[int]:
    return [i for i, step in enumerate(steps) if selector in (step.name, step.phase)]


def _execute(step: Step, dry_run: bool) -> StepResult:
    if dry_run and not step.readonly:
        return StepResult(step.name, PLANNED)
    try:
        detail = step.run()
    except Exception as exc:  # any failure of a step is its result, not the runner's
        return StepResult(step.name, FAIL, str(exc))
    return StepResult(step.name, PASS, detail or "")


def run_steps(
    steps: list[Step],
    *,
    dry_run: bool = False,
    stop_after: str | None = None,
    resume_from: str | None = None,
    on_step: Callable[[StepResult], None] | None = None,
) -> RunResult:
    """Run the window of `steps` in order; the first failure skips the rest of it."""
    valid = selectors(steps)
    for selector in (resume_from, stop_after):
        if selector is not None and selector not in valid:
            raise ValueError(
                f"unknown step selector {selector!r}; valid selectors: {', '.join(valid)}"
            )
    start = 0 if resume_from is None else _matches(steps, resume_from)[0]
    end = len(steps) - 1 if stop_after is None else _matches(steps, stop_after)[-1]
    if resume_from is not None and stop_after is not None and end < start:
        raise ValueError(
            f"nothing to run: --stop-after {stop_after} ends before --resume-from {resume_from}"
        )

    result = RunResult(dry_run=dry_run)
    failed = False
    for index, step in enumerate(steps):
        if index < start:
            outcome = StepResult(step.name, SKIP, f"before --resume-from {resume_from}")
        elif index > end:
            outcome = StepResult(step.name, SKIP, f"after --stop-after {stop_after}")
        elif failed:
            outcome = StepResult(step.name, SKIP)
        else:
            outcome = _execute(step, dry_run)
            failed = outcome.status == FAIL
        result.steps.append(outcome)
        if on_step is not None:
            on_step(outcome)
    return result
