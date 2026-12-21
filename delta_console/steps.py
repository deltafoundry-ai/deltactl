"""A pure, profile-free step runner: phases, selector windows, dry-run planning and fail-fast.

It knows nothing of promotion: a step is a name, a callable and a `readonly` flag.
"""

from collections.abc import Callable
from dataclasses import dataclass, field

PASS = "PASS"
FAIL = "FAIL"
SKIP = "SKIP"
PLANNED = "PLANNED"


@dataclass
class Step:
    name: str
    run: Callable[[], str | None]
    readonly: bool = False

    @property
    def phase(self) -> str:
        """The text of `name` before its first `:` (the whole name when it holds none)."""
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
        return not any(s.status == FAIL for s in self.steps)

    @property
    def errors(self) -> list[str]:
        return [f"{s.name}: {s.detail}" for s in self.steps if s.status == FAIL]

    def status_of(self, name: str) -> str | None:
        for s in self.steps:
            if s.name == name:
                return s.status
        return None


def selectors(steps: list[Step]) -> list[str]:
    """Each distinct phase in first-seen order, then every step name in defined order."""
    phases: list[str] = []
    for step in steps:
        if step.phase not in phases:
            phases.append(step.phase)
    return phases + [step.name for step in steps]


def _resolve(steps: list[Step], selector: str, *, last: bool) -> int:
    matches = [i for i, s in enumerate(steps) if s.name == selector or s.phase == selector]
    if not matches:
        raise ValueError(
            f"unknown selector {selector!r}; valid selectors: {', '.join(selectors(steps))}"
        )
    return matches[-1] if last else matches[0]


def run_steps(
    steps: list[Step],
    *,
    dry_run: bool = False,
    stop_after: str | None = None,
    resume_from: str | None = None,
    on_step: Callable[[StepResult], None] | None = None,
) -> RunResult:
    start = 0
    stop = len(steps) - 1
    if resume_from is not None:
        start = _resolve(steps, resume_from, last=False)
    if stop_after is not None:
        stop = _resolve(steps, stop_after, last=True)
    if (resume_from is not None or stop_after is not None) and start > stop:
        raise ValueError(
            f"the window is empty: --resume-from {resume_from} starts at step {start + 1}, "
            f"after --stop-after {stop_after} ends at step {stop + 1}"
        )

    result = RunResult(dry_run=dry_run)
    failed = False

    def record(step_result: StepResult) -> None:
        result.steps.append(step_result)
        if on_step is not None:
            on_step(step_result)

    for index, step in enumerate(steps):
        if index < start:
            record(StepResult(step.name, SKIP, f"before --resume-from {resume_from}"))
        elif index > stop:
            record(StepResult(step.name, SKIP, f"after --stop-after {stop_after}"))
        elif failed:
            record(StepResult(step.name, SKIP, ""))
        elif dry_run and not step.readonly:
            record(StepResult(step.name, PLANNED, ""))
        else:
            try:
                detail = step.run()
            except Exception as exc:  # a step's failure is its result, never an escape
                failed = True
                record(StepResult(step.name, FAIL, str(exc)))
            else:
                record(StepResult(step.name, PASS, detail or ""))
    return result
