"""The profile-free step runner: Executor property 1 and the data models."""

import pytest

from delta_console.steps import (
    FAIL,
    PASS,
    PLANNED,
    SKIP,
    RunResult,
    Step,
    StepResult,
    run_steps,
    selectors,
)


def _recorder(names, *, failing=(), readonly=(), details=None):
    """Steps that append their name to `ran` when run, and the `ran` list."""
    ran: list[str] = []
    details = details or {}

    def make(name):
        def body():
            ran.append(name)
            if name in failing:
                raise RuntimeError(f"{name} broke")
            return details.get(name)

        return Step(name, body, readonly=name in readonly)

    return [make(n) for n in names], ran


NAMES = ["carve:a", "carve:b", "wire:c", "wire:d", "seal:e"]


def test_constants_are_their_names():
    assert (PASS, FAIL, SKIP, PLANNED) == ("PASS", "FAIL", "SKIP", "PLANNED")


def test_step_phase_is_the_text_before_the_first_colon():
    assert Step("carve:copy_tree", lambda: None).phase == "carve"
    assert Step("a:b:c", lambda: None).phase == "a"
    assert Step("bare", lambda: None).phase == "bare"
    assert Step("x", lambda: None).readonly is False


def test_run_result_models():
    result = RunResult()
    assert result.steps == [] and result.dry_run is False and result.success is True
    other = RunResult()
    result.steps.append(StepResult("a", PASS))
    assert other.steps == []  # no shared default list
    result.steps.append(StepResult("b", FAIL, "bad"))
    result.steps.append(StepResult("c", SKIP))
    assert result.success is False
    assert result.errors == ["b: bad"]
    assert result.status_of("a") == PASS and result.status_of("c") == SKIP
    assert result.status_of("nope") is None
    assert StepResult("n", PASS).detail == ""


def test_selectors_are_phases_in_first_seen_order_then_every_name():
    steps, _ = _recorder(["b:x", "a:y", "b:z"])
    assert selectors(steps) == ["b", "a", "b:x", "a:y", "b:z"]


def test_runs_every_step_in_order_and_records_pass_details():
    steps, ran = _recorder(NAMES, details={"carve:a": "did a"})
    result = run_steps(steps)
    assert ran == NAMES
    assert [(s.name, s.status, s.detail) for s in result.steps] == [
        ("carve:a", PASS, "did a"),
        ("carve:b", PASS, ""),
        ("wire:c", PASS, ""),
        ("wire:d", PASS, ""),
        ("seal:e", PASS, ""),
    ]
    assert result.success and result.dry_run is False


@pytest.mark.parametrize("failing_at", [0, 2, 4])
def test_executor_1_fail_fast_records_the_tail_as_skip(failing_at):
    steps, ran = _recorder(NAMES, failing=(NAMES[failing_at],))
    result = run_steps(steps)
    assert ran == NAMES[: failing_at + 1]
    assert [s.name for s in result.steps] == NAMES  # never omitted
    assert result.steps[failing_at].status == FAIL
    assert result.steps[failing_at].detail == f"{NAMES[failing_at]} broke"
    assert all(s.status == PASS for s in result.steps[:failing_at])
    for tail in result.steps[failing_at + 1 :]:
        assert (tail.status, tail.detail) == (SKIP, "")
    assert not result.success
    assert result.errors == [f"{NAMES[failing_at]}: {NAMES[failing_at]} broke"]


def test_the_failing_detail_is_the_exceptions_text():
    result = run_steps([Step("a:x", lambda: (_ for _ in ()).throw(FileNotFoundError("gone")))])
    assert result.steps[0].detail == "gone"


def test_executor_1_dry_run_plans_the_writers_and_runs_the_readonly_steps():
    steps, ran = _recorder(NAMES, readonly=("carve:a", "wire:d"), details={"carve:a": "real"})
    result = run_steps(steps, dry_run=True)
    assert ran == ["carve:a", "wire:d"]
    assert [(s.name, s.status, s.detail) for s in result.steps] == [
        ("carve:a", PASS, "real"),
        ("carve:b", PLANNED, ""),
        ("wire:c", PLANNED, ""),
        ("wire:d", PASS, ""),
        ("seal:e", PLANNED, ""),
    ]
    assert result.dry_run is True and result.success


def test_executor_1_a_failing_readonly_step_fails_a_dry_run():
    steps, ran = _recorder(NAMES, readonly=("carve:a",), failing=("carve:a",))
    result = run_steps(steps, dry_run=True)
    assert ran == ["carve:a"]
    assert result.status_of("carve:a") == FAIL
    assert [s.status for s in result.steps[1:]] == [SKIP] * 4
    assert not result.success


def test_executor_1_resume_from_a_phase_takes_the_first_match():
    steps, ran = _recorder(NAMES)
    result = run_steps(steps, resume_from="wire")
    assert ran == ["wire:c", "wire:d", "seal:e"]
    assert [(s.status, s.detail) for s in result.steps[:2]] == [
        (SKIP, "before --resume-from wire")
    ] * 2


def test_executor_1_stop_after_a_phase_takes_the_last_match():
    steps, ran = _recorder(NAMES)
    result = run_steps(steps, stop_after="wire")
    assert ran == ["carve:a", "carve:b", "wire:c", "wire:d"]
    assert (result.steps[4].status, result.steps[4].detail) == (SKIP, "after --stop-after wire")


def test_executor_1_selectors_by_step_name():
    steps, ran = _recorder(NAMES)
    result = run_steps(steps, resume_from="carve:b", stop_after="wire:c")
    assert ran == ["carve:b", "wire:c"]
    assert [s.detail for s in result.steps] == [
        "before --resume-from carve:b",
        "",
        "",
        "after --stop-after wire:c",
        "after --stop-after wire:c",
    ]


def test_executor_1_a_repeated_name_resumes_at_the_first_and_stops_at_the_last():
    steps, ran = _recorder(["x:a", "x:b", "x:a"])
    run_steps(steps, resume_from="x:a")
    assert ran == ["x:a", "x:b", "x:a"]
    steps, ran = _recorder(["x:a", "x:b", "x:a"])
    run_steps(steps, stop_after="x:a")
    assert ran == ["x:a", "x:b", "x:a"]
    steps, ran = _recorder(["x:a", "x:b", "x:a"])
    run_steps(steps, resume_from="x:a", stop_after="x:a")
    assert ran == ["x:a", "x:b", "x:a"]


@pytest.mark.parametrize("flag", ["resume_from", "stop_after"])
def test_executor_1_an_unknown_selector_raises_listing_the_valid_ones(flag):
    steps, ran = _recorder(NAMES)
    with pytest.raises(ValueError) as caught:
        run_steps(steps, **{flag: "nope"})
    assert ran == []
    for valid in ("carve", "wire", "seal", "carve:a", "seal:e"):
        assert valid in str(caught.value)


def test_executor_1_an_empty_window_raises_before_running_anything():
    steps, ran = _recorder(NAMES)
    with pytest.raises(ValueError):
        run_steps(steps, resume_from="wire:d", stop_after="carve:a")
    assert ran == []


def test_a_fail_stops_before_the_window_end_and_an_after_window_step_is_still_listed():
    steps, ran = _recorder(NAMES, failing=("carve:b",))
    result = run_steps(steps, stop_after="carve:b")
    assert ran == ["carve:a", "carve:b"]
    assert [s.name for s in result.steps] == NAMES


def test_on_step_sees_each_result_in_order_as_each_step_finishes():
    seen: list[tuple[str, str, int]] = []
    ran_so_far: list[str] = []
    steps = []
    for name in ("a:x", "a:y", "b:z"):
        steps.append(Step(name, lambda n=name: ran_so_far.append(n)))

    result = run_steps(steps, resume_from="a:y", on_step=lambda r: seen.append((r.name, r.status, len(ran_so_far))))
    assert seen == [("a:x", SKIP, 0), ("a:y", PASS, 1), ("b:z", PASS, 2)]
    assert [s.name for s in result.steps] == ["a:x", "a:y", "b:z"]


def test_none_return_is_an_empty_detail_and_an_empty_step_list_runs():
    assert run_steps([Step("a:x", lambda: None)]).steps[0].detail == ""
    assert run_steps([]).steps == []
