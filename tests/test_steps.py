"""The step runner, carried executor property 1 (its `main` half is in the command tests)."""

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

_NAMES = ["a:one", "a:two", "b:one", "b:two", "c:one"]


def make_steps(ran: list, *, fail: str | None = None, readonly: tuple = ()) -> list[Step]:
    def body(name):
        def run():
            ran.append(name)
            if name == fail:
                raise RuntimeError("boom")
            return f"did {name}"

        return run

    return [Step(name, body(name), name in readonly) for name in _NAMES]


def statuses(result: RunResult) -> list[str]:
    return [step.status for step in result.steps]


def test_status_constants():
    assert (PASS, FAIL, SKIP, PLANNED) == ("PASS", "FAIL", "SKIP", "PLANNED")


def test_phase_is_the_text_before_the_first_colon():
    assert Step("carve:a:b", lambda: None).phase == "carve"


def test_selectors_are_phases_in_first_seen_order_then_names():
    steps = [Step(n, lambda: None) for n in ("z:1", "a:1", "z:2")]
    assert selectors(steps) == ["z", "a", "z:1", "a:1", "z:2"]


def test_a_passing_run_records_each_detail():
    result = run_steps(make_steps([]) + [Step("d:none", lambda: None)])

    assert result.success and result.errors == [] and not result.dry_run
    assert result.steps[0] == StepResult("a:one", PASS, "did a:one")
    assert result.steps[-1] == StepResult("d:none", PASS, "")
    assert result.status_of("b:one") == PASS
    assert result.status_of("no:such") is None


@pytest.mark.parametrize("fail", ["a:one", "c:one"], ids=["first", "last"])
def test_executor_1_fail_fast_reports_the_tail_as_skip(fail):
    ran = []
    result = run_steps(make_steps(ran, fail=fail))

    index = _NAMES.index(fail)
    assert ran == _NAMES[: index + 1]
    assert [s.name for s in result.steps] == _NAMES
    assert statuses(result) == [PASS] * index + [FAIL] + [SKIP] * (len(_NAMES) - index - 1)
    assert all(s.detail == "" for s in result.steps[index + 1 :])
    assert not result.success
    assert result.errors == [f"{fail}: boom"]


@pytest.mark.parametrize("readonly", ["a:one", "c:one"], ids=["first", "last"])
def test_executor_1_dry_run_runs_readonly_steps_only(readonly):
    ran = []
    result = run_steps(make_steps(ran, readonly=(readonly,)), dry_run=True)

    assert ran == [readonly]
    assert result.dry_run
    for step in result.steps:
        if step.name == readonly:
            assert (step.status, step.detail) == (PASS, f"did {readonly}")
        else:
            assert (step.status, step.detail) == (PLANNED, "")


def test_executor_1_a_dry_run_fails_fast_too():
    result = run_steps(
        make_steps([], fail="a:one", readonly=("a:one",)), dry_run=True
    )

    assert statuses(result) == [FAIL, SKIP, SKIP, SKIP, SKIP]


@pytest.mark.parametrize(
    "resume_from, stop_after, ran_names",
    [
        ("b", None, ["b:one", "b:two", "c:one"]),
        ("a:two", None, ["a:two", "b:one", "b:two", "c:one"]),
        (None, "b", ["a:one", "a:two", "b:one", "b:two"]),
        (None, "b:one", ["a:one", "a:two", "b:one"]),
        ("b", "b", ["b:one", "b:two"]),
        ("b:one", "b:one", ["b:one"]),
    ],
)
def test_executor_1_resume_takes_the_first_match_and_stop_the_last(
    resume_from, stop_after, ran_names
):
    ran = []
    result = run_steps(make_steps(ran), resume_from=resume_from, stop_after=stop_after)

    assert ran == ran_names
    first, last = _NAMES.index(ran_names[0]), _NAMES.index(ran_names[-1])
    before = [(SKIP, f"before --resume-from {resume_from}")] * first
    after = [(SKIP, f"after --stop-after {stop_after}")] * (len(_NAMES) - last - 1)
    got = [(s.status, s.detail) for s in result.steps]
    assert got[:first] == before
    assert got[last + 1 :] == after


@pytest.mark.parametrize("flag", ["resume_from", "stop_after"])
def test_executor_1_an_unknown_selector_raises(flag):
    ran = []
    with pytest.raises(ValueError) as error:
        run_steps(make_steps(ran), **{flag: "nope"})

    assert ran == []
    assert "nope" in str(error.value)
    assert all(valid in str(error.value) for valid in ["a", "b", "c", *_NAMES])


@pytest.mark.parametrize(
    "resume_from, stop_after",
    [("c", "a"), ("b:one", "a:two")],
    ids=["far", "by_one_step"],
)
def test_executor_1_an_empty_window_raises(resume_from, stop_after):
    ran = []
    with pytest.raises(ValueError):
        run_steps(make_steps(ran), resume_from=resume_from, stop_after=stop_after)
    assert ran == []


def test_executor_1_on_step_sees_every_result_skips_included():
    seen = []
    result = run_steps(
        make_steps([], fail="b:one"),
        resume_from="a:two",
        stop_after="b",
        on_step=seen.append,
    )

    assert seen == result.steps
    assert statuses(result) == [SKIP, PASS, FAIL, SKIP, SKIP]


def test_on_step_is_called_as_each_result_is_final():
    seen = []
    at_run = []
    steps = [Step(f"a:{i}", lambda: at_run.append(len(seen))) for i in range(3)]

    run_steps(steps, on_step=seen.append)

    assert at_run == [0, 1, 2]
