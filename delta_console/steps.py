"""A pure, profile-free step runner: phased, dry-run aware, resumable.

It imports nothing from the console: a step is a name and a callable, and the runner records one
`StepResult` per step, always, so a report never omits a step it did not run.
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
        """The text before the first `:` of the name (the whole name when it holds none)."""
        return self.name.split(":", 1)[0]


@dataclass
class StepResult:
    name: str
    status: str
    detail: str = ""


@dataclass
class RunResult:
    steps: list = field(default_factory=list)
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
    """Each distinct phase in first-seen order, then every step name."""
    phases: list[str] = []
    for step in steps:
        if step.phase not in phases:
            phases.append(step.phase)
    return [*phases, *(step.name for step in steps)]


def _matches(steps: list[Step], selector: str) -> list[int]:
    return [i for i, s in enumerate(steps) if selector in (s.name, s.phase)]


def _resolve(steps: list[Step], selector: str, flag: str, *, last: bool) -> int:
    found = _matches(steps, selector)
    if not found:
        raise ValueError(
            f"unknown selector {selector!r} for {flag}: valid selectors are "
            + ", ".join(selectors(steps))
        )
    return found[-1] if last else found[0]


def run_steps(
    steps: list[Step],
    *,
    dry_run: bool = False,
    stop_after: str | None = None,
    resume_from: str | None = None,
    on_step: Callable[[StepResult], None] | None = None,
) -> RunResult:
    """Run `steps` in order and record every one of them.

    `resume_from` is the FIRST step a selector matches and `stop_after` the LAST. A FAIL halts the
    run: every step after it is recorded as a SKIP with no detail.
    """
    start = 0
    stop = len(steps) - 1
    if resume_from is not None:
        start = _resolve(steps, resume_from, "--resume-from", last=False)
    if stop_after is not None:
        stop = _resolve(steps, stop_after, "--stop-after", last=True)
    if resume_from is not None and stop_after is not None and stop < start:
        raise ValueError(
            f"empty window: --stop-after {stop_after} ends before --resume-from {resume_from} starts"
        )

    result = RunResult(dry_run=dry_run)

    def record(name: str, status: str, detail: str = "") -> None:
        entry = StepResult(name, status, detail)
        result.steps.append(entry)
        if on_step is not None:
            on_step(entry)

    failed = False
    for index, step in enumerate(steps):
        if failed:
            record(step.name, SKIP)
        elif index < start:
            record(step.name, SKIP, f"before --resume-from {resume_from}")
        elif index > stop:
            record(step.name, SKIP, f"after --stop-after {stop_after}")
        elif dry_run and not step.readonly:
            record(step.name, PLANNED)
        else:
            try:
                detail = step.run()
            except Exception as exc:  # noqa: BLE001 - a step's failure is its result
                failed = True
                record(step.name, FAIL, str(exc))
            else:
                record(step.name, PASS, "" if detail is None else str(detail))
    return result
