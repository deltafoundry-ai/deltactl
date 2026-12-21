"""§7.1 [Executor] 1: the phased runner."""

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


def make_steps(log, *, fail=(), readonly=()):
    names = ["a:one", "a:two", "b:three", "b:four", "c:five"]

    def body(name):
        def run():
            log.append(name)
            if name in fail:
                raise RuntimeError(f"{name} broke")
            return f"{name} ok"

        return run

    return [Step(n, body(n), readonly=n in readonly) for n in names]


def test_the_phase_is_the_text_before_the_first_colon():
    assert Step("carve:validate_source", lambda: None).phase == "carve"
    assert Step("a:b:c", lambda: None).phase == "a"
    assert Step("plain", lambda: None).phase == "plain"
    assert Step("x", lambda: None).readonly is False


def test_a_clean_run_passes_every_step_with_its_detail():
    log = []
    result = run_steps(make_steps(log))
    assert log == ["a:one", "a:two", "b:three", "b:four", "c:five"]
    assert [(s.name, s.status, s.detail) for s in result.steps][0] == ("a:one", PASS, "a:one ok")
    assert result.success and result.errors == [] and result.dry_run is False
    assert result.status_of("c:five") == PASS and result.status_of("nope") is None


def test_a_step_returning_none_passes_with_an_empty_detail():
    result = run_steps([Step("x:y", lambda: None)])
    assert result.steps == [StepResult("x:y", PASS, "")]


@pytest.mark.parametrize("failing", ["a:one", "b:three", "c:five"])
def test_fail_fast_the_tail_is_skip_and_still_reported(failing):
    log = []
    steps = make_steps(log, fail=(failing,))
    result = run_steps(steps)
    names = [s.name for s in steps]
    cut = names.index(failing)
    assert log == names[: cut + 1]
    assert [s.name for s in result.steps] == names
    assert [s.status for s in result.steps[:cut]] == [PASS] * cut
    assert result.steps[cut] == StepResult(failing, FAIL, f"{failing} broke")
    assert [(s.status, s.detail) for s in result.steps[cut + 1 :]] == [(SKIP, "")] * (len(names) - cut - 1)
    assert not result.success
    assert result.errors == [f"{failing}: {failing} broke"]


def test_dry_run_runs_the_readonly_steps_and_plans_the_rest():
    log = []
    result = run_steps(make_steps(log, readonly=("a:one", "b:four")), dry_run=True)
    assert log == ["a:one", "b:four"]
    assert [s.status for s in result.steps] == [PASS, PLANNED, PLANNED, PASS, PLANNED]
    assert result.dry_run is True and result.success


def test_dry_run_a_failing_readonly_step_skips_the_rest_of_the_window():
    log = []
    result = run_steps(make_steps(log, readonly=("a:one",), fail=("a:one",)), dry_run=True)
    assert [s.status for s in result.steps] == [FAIL, SKIP, SKIP, SKIP, SKIP]
    assert log == ["a:one"]


def test_dry_run_a_failing_readonly_step_after_planned_ones():
    log = []
    result = run_steps(make_steps(log, readonly=("b:four",), fail=("b:four",)), dry_run=True)
    assert [s.status for s in result.steps] == [PLANNED, PLANNED, PLANNED, FAIL, SKIP]


def test_selectors_are_the_phases_then_every_name():
    steps = make_steps([])
    assert selectors(steps) == ["a", "b", "c", "a:one", "a:two", "b:three", "b:four", "c:five"]


def test_resume_from_a_phase_takes_the_first_match():
    log = []
    result = run_steps(make_steps(log), resume_from="b")
    assert log == ["b:three", "b:four", "c:five"]
    assert result.steps[0] == StepResult("a:one", SKIP, "before --resume-from b")
    assert result.steps[1].detail == "before --resume-from b"


def test_stop_after_a_phase_takes_the_last_match():
    log = []
    result = run_steps(make_steps(log), stop_after="b")
    assert log == ["a:one", "a:two", "b:three", "b:four"]
    assert result.steps[4] == StepResult("c:five", SKIP, "after --stop-after b")


def test_resume_from_and_stop_after_by_name():
    log = []
    result = run_steps(make_steps(log), resume_from="a:two", stop_after="b:three")
    assert log == ["a:two", "b:three"]
    assert [s.status for s in result.steps] == [SKIP, PASS, PASS, SKIP, SKIP]


def test_a_window_of_one_step_is_not_empty():
    log = []
    run_steps(make_steps(log), resume_from="b:three", stop_after="b:three")
    assert log == ["b:three"]


def test_a_failure_inside_the_window_skips_the_rest_of_it_and_the_tail_keeps_its_own_reason():
    log = []
    result = run_steps(make_steps(log, fail=("a:two",)), stop_after="b:three")
    assert [(s.status, s.detail) for s in result.steps] == [
        (PASS, "a:one ok"),
        (FAIL, "a:two broke"),
        (SKIP, ""),
        (SKIP, "after --stop-after b:three"),
        (SKIP, "after --stop-after b:three"),
    ]


def test_an_unknown_selector_raises_listing_the_valid_ones():
    steps = make_steps([])
    for kwargs in ({"resume_from": "zzz"}, {"stop_after": "zzz"}):
        with pytest.raises(ValueError) as caught:
            run_steps(steps, **kwargs)
        for valid in selectors(steps):
            assert valid in str(caught.value)


def test_an_unknown_selector_runs_nothing():
    log = []
    with pytest.raises(ValueError):
        run_steps(make_steps(log), resume_from="a", stop_after="zzz")
    assert log == []


def test_an_empty_window_raises():
    log = []
    with pytest.raises(ValueError):
        run_steps(make_steps(log), resume_from="c", stop_after="a")
    with pytest.raises(ValueError):
        run_steps(make_steps(log), resume_from="b:four", stop_after="b:three")
    assert log == []


def test_on_step_sees_every_result_in_order_including_the_skips():
    seen = []
    log = []
    result = run_steps(make_steps(log, fail=("a:two",)), resume_from="a:two", on_step=seen.append)
    assert seen == result.steps
    assert [s.status for s in seen] == [SKIP, FAIL, SKIP, SKIP, SKIP]


def test_on_step_is_called_as_each_step_finishes():
    order = []
    steps = [Step("p:one", lambda: order.append("run one")), Step("p:two", lambda: order.append("run two"))]
    run_steps(steps, on_step=lambda r: order.append(f"seen {r.name}"))
    assert order == ["run one", "seen p:one", "run two", "seen p:two"]


def test_a_run_result_defaults_do_not_share_a_list():
    one, two = RunResult(), RunResult()
    one.steps.append(StepResult("x", PASS))
    assert two.steps == []
