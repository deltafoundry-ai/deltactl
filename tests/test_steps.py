"""The phased step runner (DeltaConsolePromote §4.2.1; §7.1 [Executor] 1)."""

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


def _steps(log, *, fail=None, readonly=()):
    """a:one, a:two, b:three, b:four, c:five; each appends its name to `log` when it runs."""
    names = ["a:one", "a:two", "b:three", "b:four", "c:five"]

    def body(name):
        def run():
            log.append(name)
            if name == fail:
                raise RuntimeError(f"{name} broke")
            return f"{name} done"

        return run

    return [Step(name, body(name), readonly=name in readonly) for name in names]


def _statuses(result):
    return [(step.name, step.status, step.detail) for step in result.steps]


# --------------------------------------------------------------------------------------------
# The records
# --------------------------------------------------------------------------------------------


def test_status_constants():
    assert (PASS, FAIL, SKIP, PLANNED) == ("PASS", "FAIL", "SKIP", "PLANNED")


def test_phase_is_the_text_before_the_first_colon():
    assert Step("carve:copy_tree", lambda: None).phase == "carve"
    assert Step("a:b:c", lambda: None).phase == "a"
    assert Step("plain", lambda: None).phase == "plain"
    assert Step("x", lambda: None).readonly is False


def test_run_result_success_errors_and_status_of():
    result = RunResult(steps=[StepResult("a:one", PASS, "ok"), StepResult("a:two", FAIL, "bad")])
    assert result.success is False
    assert result.errors == ["a:two: bad"]
    assert result.status_of("a:one") == PASS
    assert result.status_of("a:two") == FAIL
    assert result.status_of("missing") is None
    assert RunResult().success is True
    assert RunResult().steps == [] and RunResult().dry_run is False
    assert RunResult().steps is not RunResult().steps


def test_selectors_are_phases_first_then_names():
    steps = [Step(n, lambda: None) for n in ["b:x", "a:y", "b:z"]]
    assert selectors(steps) == ["b", "a", "b:x", "a:y", "b:z"]


# --------------------------------------------------------------------------------------------
# §7.1 [Executor] 1
# --------------------------------------------------------------------------------------------


def test_every_step_passes_with_its_detail_and_none_becomes_empty():
    log = []
    steps = _steps(log) + [Step("c:six", lambda: None)]
    result = run_steps(steps)
    assert log == ["a:one", "a:two", "b:three", "b:four", "c:five"]
    assert result.success
    assert result.steps[0] == StepResult("a:one", PASS, "a:one done")
    assert result.steps[-1] == StepResult("c:six", PASS, "")


@pytest.mark.parametrize("fail", ["a:one", "b:three", "c:five"])
def test_fail_fast_records_the_tail_as_skip(fail):
    log = []
    result = run_steps(_steps(log, fail=fail))
    names = ["a:one", "a:two", "b:three", "b:four", "c:five"]
    at = names.index(fail)
    assert log == names[: at + 1]
    assert result.steps[at] == StepResult(fail, FAIL, f"{fail} broke")
    assert [s.name for s in result.steps] == names  # the tail is reported, never omitted
    assert all(s == StepResult(s.name, SKIP, "") for s in result.steps[at + 1 :])
    assert result.success is False
    assert result.errors == [f"{fail}: {fail} broke"]


def test_dry_run_runs_readonly_steps_and_plans_the_rest():
    log = []
    result = run_steps(_steps(log, readonly=("a:one", "b:four")), dry_run=True)
    assert log == ["a:one", "b:four"]
    assert result.dry_run is True
    assert _statuses(result) == [
        ("a:one", PASS, "a:one done"),
        ("a:two", PLANNED, ""),
        ("b:three", PLANNED, ""),
        ("b:four", PASS, "b:four done"),
        ("c:five", PLANNED, ""),
    ]


def test_dry_run_still_fails_fast_on_a_readonly_failure():
    log = []
    result = run_steps(_steps(log, fail="a:one", readonly=("a:one",)), dry_run=True)
    assert result.steps[0].status == FAIL
    assert [s.status for s in result.steps[1:]] == [SKIP] * 4


def test_resume_from_a_phase_takes_its_first_step():
    log = []
    result = run_steps(_steps(log), resume_from="b")
    assert log == ["b:three", "b:four", "c:five"]
    assert result.steps[:2] == [
        StepResult("a:one", SKIP, "before --resume-from b"),
        StepResult("a:two", SKIP, "before --resume-from b"),
    ]


def test_stop_after_a_phase_takes_its_last_step():
    log = []
    result = run_steps(_steps(log), stop_after="a")
    assert log == ["a:one", "a:two"]
    assert result.steps[2:] == [
        StepResult(n, SKIP, "after --stop-after a") for n in ["b:three", "b:four", "c:five"]
    ]
    assert result.success


def test_selectors_by_step_name():
    log = []
    run_steps(_steps(log), resume_from="a:two", stop_after="b:three")
    assert log == ["a:two", "b:three"]


def test_resume_from_takes_the_first_match_and_stop_after_the_last():
    # The phase `p` holds a step whose own name is also a selector both ends match.
    log = []
    steps = [
        Step("p:x", lambda: log.append("p:x")),
        Step("q:y", lambda: log.append("q:y")),
        Step("p:z", lambda: log.append("p:z")),
    ]
    run_steps(steps, resume_from="p", stop_after="p")
    assert log == ["p:x", "q:y", "p:z"]
    log.clear()
    # Decisive match last for resume_from: the first match still wins.
    run_steps(list(reversed(steps)), resume_from="p")
    assert log == ["p:z", "q:y", "p:x"]
    log.clear()
    run_steps(steps, stop_after="p:x")
    assert log == ["p:x"]


def test_an_unknown_selector_raises_listing_the_valid_ones():
    log = []
    with pytest.raises(ValueError) as info:
        run_steps(_steps(log), resume_from="nope")
    assert "nope" in str(info.value) and "a:one" in str(info.value) and "b" in str(info.value)
    with pytest.raises(ValueError):
        run_steps(_steps(log), stop_after="nope")
    assert log == []


def test_an_empty_window_raises():
    log = []
    with pytest.raises(ValueError):
        run_steps(_steps(log), resume_from="c", stop_after="a")
    with pytest.raises(ValueError):
        run_steps(_steps(log), resume_from="b:four", stop_after="b:three")
    assert log == []


def test_on_step_sees_every_result_in_order():
    seen = []
    result = run_steps(_steps([], fail="b:three"), resume_from="a:two", on_step=seen.append)
    assert seen == result.steps
    assert [s.status for s in seen] == [SKIP, PASS, FAIL, SKIP, SKIP]
