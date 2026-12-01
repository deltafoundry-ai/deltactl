"""The phased step runner (DeltaConsolePromote §4.2.1).

Profile-free: a run is a list of named `Step`s, each `phase:name`. The runner is fail-fast (the
steps after a FAIL are recorded as SKIP, never omitted), resolves `--resume-from` to the FIRST
step a selector matches and `--stop-after` to the LAST, and under a dry run really runs only the
`readonly` steps, recording every other step as PLANNED.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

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
        return [f"{step.name}: {step.detail}" for step in self.steps if step.status == FAIL]

    def status_of(self, name: str) -> str | None:
        for step in self.steps:
            if step.name == name:
                return step.status
        return None


def selectors(steps: list[Step]) -> list[str]:
    """Each distinct phase in first-seen order, then every step name in order."""
    phases: list[str] = []
    for step in steps:
        if step.phase not in phases:
            phases.append(step.phase)
    return [*phases, *(step.name for step in steps)]


def _matches(step: Step, selector: str) -> bool:
    return step.name == selector or step.phase == selector


def _resolve(steps: list[Step], selector: str, *, last: bool) -> int:
    indexes = [index for index, step in enumerate(steps) if _matches(step, selector)]
    if not indexes:
        raise ValueError(
            f"unknown step selector {selector!r}; valid selectors: {', '.join(selectors(steps))}"
        )
    return indexes[-1] if last else indexes[0]


def run_steps(
    steps: list[Step],
    *,
    dry_run: bool = False,
    stop_after: str | None = None,
    resume_from: str | None = None,
    on_step: Callable[[StepResult], None] | None = None,
) -> RunResult:
    """Run `steps` in order, fail-fast, within the `resume_from`..`stop_after` window."""
    start = 0 if resume_from is None else _resolve(steps, resume_from, last=False)
    end = len(steps) - 1 if stop_after is None else _resolve(steps, stop_after, last=True)
    if (resume_from is not None or stop_after is not None) and start > end:
        raise ValueError(
            f"empty step window: --resume-from {resume_from} starts after "
            f"--stop-after {stop_after} ends"
        )

    result = RunResult(dry_run=dry_run)
    failed = False

    def record(step_result: StepResult) -> None:
        result.steps.append(step_result)
        if on_step is not None:
            on_step(step_result)

    for index, step in enumerate(steps):
        if failed:
            record(StepResult(step.name, SKIP, ""))
        elif index < start:
            record(StepResult(step.name, SKIP, f"before --resume-from {resume_from}"))
        elif index > end:
            record(StepResult(step.name, SKIP, f"after --stop-after {stop_after}"))
        elif dry_run and not step.readonly:
            record(StepResult(step.name, PLANNED, ""))
        else:
            try:
                detail = step.run()
            except Exception as exc:  # noqa: BLE001 - every step failure is recorded, not raised
                failed = True
                record(StepResult(step.name, FAIL, str(exc)))
            else:
                record(StepResult(step.name, PASS, "" if detail is None else detail))
    return result
