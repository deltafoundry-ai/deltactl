"""The build cycle (`delta_console/cycle.py`): stages, steps, satellite reading and post-cycle stages."""

import json
import os
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from delta_console import cycle
from delta_console.cycle import (
    ARCHITECT,
    INTEGRATION,
    OPERATOR,
    PROJECT_ARCHITECT,
    REVIEWER,
    build_cycle,
    render,
)
from delta_console.gate import GateScript
from tests.gitrepo import commit_file, git, init_repo

BUILD = "b"


# --- fixtures: a framework root, factory builds and satellites, built from nothing ----------------


def trailer_commit(repo: Path, *trailers: str, subject: str = "commit") -> str:
    git(repo, "commit", "--allow-empty", "-m", subject, "-m", "\n".join(trailers))
    return git(repo, "rev-parse", "HEAD").stdout.strip()


def write(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def set_mtime(path: Path, offset: float) -> None:
    stamp = time.time() + offset
    os.utime(path, (stamp, stamp))


def gate_text(result: str = "PASS", rows: tuple[tuple[str, str, str, str], ...] = ()) -> str:
    lines = [f"**Overall Result:** {result}", "", "| Step | Command | Reason | Result |", "| --- | --- | --- | --- |"]
    lines += [f"| {a} | {b} | {c} | {d} |" for a, b, c, d in rows]
    return "\n".join(lines) + "\n"


def accepted(reason: str) -> str:
    return f"**Overall Result:** FAIL\n**Accepted by the Operator:** {reason}\n"


def make_root(tmp_path: Path) -> Path:
    root = init_repo(tmp_path / "fw")
    (root / "data").mkdir()
    return root


def make_build(root: Path, name: str = BUILD, *, milestones: int = 1, stems=("SD_01_x",)) -> Path:
    project = init_repo(root / "data" / name)
    for n in range(1, milestones + 1):
        write(project / ".ai" / "milestones" / f"MILESTONE_{n}.md")
    for stem in stems:
        write(project / ".ai" / "milestones" / f"MILESTONE_PLAN_{stem}.md")
    return project


def set_state(project: Path, **state) -> None:
    write(project / ".ai" / "foreman_state.json", json.dumps(state))


def step_of(root: Path, build: str = BUILD):
    return build_cycle(root, build).next


def stage_of(root: Path, name: str, build: str = BUILD):
    return {s.name: s for s in build_cycle(root, build).stages}[name]


def factory_world(tmp_path: Path, stems=("SD_01_x",)) -> tuple[Path, Path]:
    """A factory build with every stage done but the close packet."""
    root = make_root(tmp_path)
    project = make_build(root, stems=stems)
    set_state(project, last_processed_milestone=1)
    write(root / ".ai" / "reports" / f"AR_MODE1_PREREVIEW_{BUILD}.md")
    for stem in stems:
        write(
            project / ".ai" / "reports" / f"GATE_{cycle.gate_report_id(stem)}_OPERATOR_PASS.md",
            gate_text(),
        )
    write(cycle.preconditions_path(root, BUILD))
    write(root / ".ai" / "reports" / f"AR_MODE2_BUILDREVIEW_{BUILD}.md")
    return root, project


def closed_factory(tmp_path: Path) -> tuple[Path, Path]:
    root, project = factory_world(tmp_path)
    trailer_commit(root, f"Close-Packet: {BUILD}")
    return root, project


def sat_world(tmp_path: Path, stems=("Alpha",), closed: bool = True):
    """A satellite build with every stage done; the close packet only when `closed`."""
    root = make_root(tmp_path)
    project = make_build(root, stems=stems)
    sat = init_repo(tmp_path / "sat")
    write(project / ".ai" / "source_root", str(sat))
    set_state(project, last_processed_milestone=1)
    reports = sat / ".ai" / "reports"
    write(reports / f"REVIEW_BRIEF_{BUILD}.md")
    write(reports / f"PLAN_WARNINGS_{BUILD}.md")
    write(reports / f"AR_MODE1_PREREVIEW_{BUILD}.md")
    write(reports / f"AR_MODE2_BUILDREVIEW_{BUILD}.md")
    for stem in stems:
        write(reports / f"GATE_{stem}_{BUILD}.md", gate_text())
        write(sat / ".ai" / "_directives" / f"{stem}.golden.md")
        write(reports / "anchors" / BUILD / f"{stem}.json", "{}")
    if closed:
        trailer_commit(sat, f"Close-Packet: {BUILD}")
    return root, project, sat


def fake_runs(monkeypatch, runs: dict[str, datetime]) -> None:
    monkeypatch.setattr(cycle, "operator_run_ended", lambda build_dir, stem: runs.get(stem))


FUTURE = datetime.now(timezone.utc) + timedelta(days=1)
PAST = datetime.now(timezone.utc) - timedelta(days=1)


# --- contract 4.1 (1): one build walked through every stage ---------------------------------------


def test_walk_every_stage_names_the_owner_command_and_stage(tmp_path):
    root = make_root(tmp_path)
    project = root / "data" / BUILD
    project.mkdir()
    seen = []

    def check(owner, stage, command=None, action_has=None):
        step = step_of(root)
        seen.append(step)
        assert step.owner == owner
        assert step.stage == stage
        if command is not None:
            assert step.command == command
        if action_has:
            assert action_has in step.action
        return step

    check(OPERATOR, "scaffold", f"deltactl init {BUILD}")
    init_repo(project)
    check(OPERATOR, "plan", f"deltactl plan --directive <directive> ... --build {BUILD}")
    ms = project / ".ai" / "milestones"
    for n in (1, 2):
        write(ms / f"MILESTONE_{n}.md")
    write(ms / "MILESTONE_PLAN_SD_01_x.md")
    check(ARCHITECT, "plan review", f"deltactl session architect --build {BUILD}", f"PLAN_WARNINGS_{BUILD}.md")
    commit_file(project, "ms.txt", "1", "plan: hand edit")
    check(
        REVIEWER,
        "plan review",
        f"deltactl session reviewer --plan {BUILD}",
        "of the edited plan",
    )
    report = write(root / ".ai" / "reports" / f"AR_MODE1_PREREVIEW_{BUILD}.md")
    set_mtime(report, 1000)
    step = check(ARCHITECT, "plan review", f"deltactl session architect --build {BUILD}")
    assert step.action == (
        f"disposition the Mode-1 review's findings ({report.name}); the run is then the "
        f"Operator's (`deltactl run --build {BUILD}`)"
    )
    set_mtime(report, -1000)
    check(OPERATOR, "build", f"deltactl run --build {BUILD}")
    set_state(project, last_processed_milestone=1, operator_review={"milestone": 1, "summary": "why"})
    step = check(ARCHITECT, "build", f"deltactl session architect --build {BUILD}")
    assert step.action == (
        "disposition the operator-review pause at milestone 1: why — resuming is then the "
        f"Operator's (`deltactl run --build {BUILD}`)"
    )
    assert "deltactl run" not in step.command
    set_state(project, last_processed_milestone=1)
    check(OPERATOR, "build", f"deltactl run --build {BUILD}")
    set_state(project, last_processed_milestone=2)
    step = check(INTEGRATION, "gates", f"deltactl session integration --build {BUILD}")
    assert step.action == "the §7.2 gate span (preflight, every directive's gate, cleanup)"
    gate = write(project / ".ai" / "reports" / "GATE_SD01_OPERATOR_PASS.md", gate_text("FAIL"))
    check(INTEGRATION, "gates")
    assert "SD01 FAIL" in stage_of(root, "gates").evidence
    write(gate, gate_text("PASS"))
    precondition = cycle.preconditions_path(root, BUILD)
    check(
        ARCHITECT,
        "givens",
        f"deltactl session architect --build {BUILD}",
        f"{precondition} (the Framework Architect's precondition record)",
    )
    write(precondition)
    write(root / ".ai" / "_directives" / "SD_01_x.golden.md")
    check(
        ARCHITECT,
        "givens",
        None,
        f"anchors for SD_01_x (deltactl eval anchors --directive SD_01_x --build {BUILD})",
    )
    write(root / ".ai" / "reports" / "anchors" / BUILD / "SD_01_x.json", "{}")
    check(REVIEWER, "build review", f"deltactl session reviewer --build {BUILD}")
    write(root / ".ai" / "reports" / f"AR_MODE2_BUILDREVIEW_{BUILD}.md")
    check(ARCHITECT, "close packet", f"deltactl session architect --build {BUILD}")
    trailer_commit(root, f"Close-Packet: {BUILD}")
    step = check(OPERATOR, "closed")
    assert step.action == "the cycle is closed: promote the build into a new framework root, or plan the next build"
    assert step.command == f"deltactl promote build --from data/{BUILD} --to <new framework root>"
    assert all(s.stage for s in seen)
    for s in seen:
        if s.owner == ARCHITECT and s.stage != "closed":
            assert s.command == f"deltactl session architect --build {BUILD}"


# --- (2), (3): the plan review's status; what shows a build started -------------------------------


def test_review_not_run_before_the_build_is_skipped_and_never_next(tmp_path):
    root, project = factory_world(tmp_path)
    (root / ".ai" / "reports" / f"AR_MODE1_PREREVIEW_{BUILD}.md").unlink()
    assert stage_of(root, "plan review").status == "skipped"
    assert step_of(root).stage == "close packet"
    trailer_commit(root, f"Close-Packet: {BUILD}")
    assert stage_of(root, "plan review").status == "skipped"
    assert step_of(root).stage == "closed"


def test_review_with_report_is_done_while_findings_await_disposition(tmp_path):
    root = make_root(tmp_path)
    make_build(root)
    write(root / ".ai" / "reports" / f"AR_MODE1_PREREVIEW_{BUILD}.md")
    assert stage_of(root, "plan review").status == "done"
    assert step_of(root).stage == "plan review"


def test_review_stays_done_on_a_superseded_build(tmp_path):
    root, _ = factory_world(tmp_path)
    trailer_commit(root, f"Close-Packet: {BUILD}", "Superseded-By: n")
    assert stage_of(root, "plan review").status == "done"


@pytest.mark.parametrize(
    "name, started",
    [
        ("claude_code_events.jsonl", False),
        ("notes.jsonl", False),
        ("0b5d1c2e-7a3f-4c11-9d2e-5f6a7b8c9d0e.jsonl", True),
    ],
)
def test_build_started_by_a_uuid_jsonl_alone(tmp_path, name, started):
    root = make_root(tmp_path)
    project = make_build(root)
    write(project / ".claude" / name)
    assert build_cycle(root, BUILD).started is started


def test_a_uuid_jsonl_in_a_subdirectory_is_not_a_start(tmp_path):
    root = make_root(tmp_path)
    project = make_build(root)
    write(project / ".claude" / "sub" / "0b5d1c2e-7a3f-4c11-9d2e-5f6a7b8c9d0e.jsonl")
    assert build_cycle(root, BUILD).started is False


def test_foreman_state_shows_started(tmp_path):
    root = make_root(tmp_path)
    project = make_build(root)
    assert build_cycle(root, BUILD).started is False
    set_state(project, last_processed_milestone=0)
    assert build_cycle(root, BUILD).started is True


# --- (4)-(6): the pure helpers --------------------------------------------------------------------


def test_review_reports_takes_a_round_and_not_a_longer_build(tmp_path):
    d = tmp_path / "r"
    for name in ("AR_MODE1_PREREVIEW_b.md", "AR_MODE1_PREREVIEW_b_r2.md", "AR_MODE1_PREREVIEW_b0.md", "AR_MODE2_BUILDREVIEW_b.md"):
        write(d / name)
    found = cycle.review_reports(d, "AR_MODE1_PREREVIEW", "b")
    assert [p.name for p in found] == ["AR_MODE1_PREREVIEW_b.md", "AR_MODE1_PREREVIEW_b_r2.md"]
    assert cycle.review_reports(tmp_path / "none", "AR_MODE1_PREREVIEW", "b") == []


def test_review_reports_escapes_the_build_name(tmp_path):
    d = tmp_path / "r"
    write(d / "AR_MODE1_PREREVIEW_a.b.md")
    write(d / "AR_MODE1_PREREVIEW_axb.md")
    assert [p.name for p in cycle.review_reports(d, "AR_MODE1_PREREVIEW", "a.b")] == ["AR_MODE1_PREREVIEW_a.b.md"]


def test_close_packet_matches_the_build_exactly(tmp_path):
    root = make_root(tmp_path)
    trailer_commit(root, f"Close-Packet: {BUILD}0")
    git(root, "commit", "--allow-empty", "-m", f"mentions Close-Packet: {BUILD} in prose only")
    assert cycle.close_packet_committed(root, BUILD) is False
    trailer_commit(root, f"Close-Packet: {BUILD}")
    assert cycle.close_packet_committed(root, BUILD) is True


def test_close_packet_matches_one_of_two_values(tmp_path):
    root = make_root(tmp_path)
    trailer_commit(root, "Close-Packet: other", f"Close-Packet: {BUILD}")
    assert cycle.close_packet_committed(root, BUILD) is True


@pytest.mark.parametrize(
    "stem, expected",
    [
        ("SD_03a_Planning_Engine", "SD03a"),
        ("SD_01_Core", "SD01"),
        ("SD_12_x", "SD12"),
        ("DeltaConsoleCore", "DeltaConsoleCore"),
        ("SD_xx_y", "SD_xx_y"),
    ],
)
def test_gate_report_id(stem, expected):
    assert cycle.gate_report_id(stem) == expected


def test_gate_report_id_is_the_report_a_discovered_script_names():
    script = GateScript(path=Path("verify_sd03a_planning_engine.py"), num=3, suffix="a")
    assert script.report_name == f"GATE_{cycle.gate_report_id('SD_03a_Planning_Engine')}_OPERATOR_PASS.md"
    assert "SD03A" not in script.report_name


# --- (7): read-only -------------------------------------------------------------------------------


def _snapshot(root: Path):
    return sorted(
        (str(p), p.stat().st_size, p.stat().st_mtime_ns) for p in root.rglob("*") if p.is_file()
    )


def test_next_writes_nothing(tmp_path, capsys):
    root, _ = closed_factory(tmp_path)
    before = _snapshot(root)
    assert cycle.cmd_next(root, BUILD) == 0
    assert capsys.readouterr().out
    assert _snapshot(root) == before


# --- (12): supersession ---------------------------------------------------------------------------


def test_superseded_build_ends_with_the_operators_next(tmp_path):
    root = make_root(tmp_path)
    make_build(root)
    trailer_commit(root, f"Close-Packet: {BUILD}", "Superseded-By: n")
    result = build_cycle(root, BUILD)
    assert result.stages[-1] == cycle.Stage("superseded", "done", "Superseded-By: n")
    assert not [s for s in result.stages if s.status == "todo"]
    by_name = {st.name: st.status for st in result.stages}
    assert by_name["gates"] == "skipped" and by_name["close packet"] == "done"
    assert result.next == cycle.NextStep(
        OPERATOR, f"none: the cycle ended, {BUILD} was superseded by n", "deltactl next --build n", stage="superseded"
    )


def test_superseded_by_on_another_builds_commit_does_not_apply(tmp_path):
    root = make_root(tmp_path)
    make_build(root)
    trailer_commit(root, "Close-Packet: other", "Superseded-By: n")
    assert step_of(root).stage == "plan review"
    assert cycle.superseded_by(root, BUILD) is None


def test_two_close_packets_in_one_commit_close_and_supersede(tmp_path):
    root = make_root(tmp_path)
    trailer_commit(root, "Close-Packet: other", f"Close-Packet: {BUILD}", "Superseded-By: n")
    assert cycle.superseded_by(root, BUILD) == "n"


def test_a_later_close_without_superseded_by_leaves_it_superseded(tmp_path):
    root = make_root(tmp_path)
    trailer_commit(root, f"Close-Packet: {BUILD}", "Superseded-By: n")
    trailer_commit(root, f"Close-Packet: {BUILD}")
    assert cycle.superseded_by(root, BUILD) == "n"


def test_superseded_leaves_done_stages_done(tmp_path):
    root, _ = factory_world(tmp_path)
    trailer_commit(root, f"Close-Packet: {BUILD}", "Superseded-By: n")
    done = {s.name: s.status for s in build_cycle(root, BUILD).stages}
    assert done["build"] == "done" and done["close packet"] == "done"


# --- (13): a satellite build ----------------------------------------------------------------------


def test_satellite_walk_names_the_project_architect(tmp_path):
    root = make_root(tmp_path)
    project = make_build(root)
    sat = init_repo(tmp_path / "sat")
    write(project / ".ai" / "source_root", str(sat))
    reports = sat / ".ai" / "reports"
    architect = f"deltactl session architect --build {BUILD}"

    step = step_of(root)
    assert (step.owner, step.stage, step.command) == (PROJECT_ARCHITECT, "plan review", architect)
    write(reports / f"REVIEW_BRIEF_{BUILD}.md")
    write(reports / f"PLAN_WARNINGS_{BUILD}.md")
    step = step_of(root)
    assert (step.owner, step.command) == (REVIEWER, f"deltactl session reviewer --plan {BUILD}")
    report = write(reports / f"AR_MODE1_PREREVIEW_{BUILD}.md")
    step = step_of(root)
    assert (step.owner, step.stage, step.command) == (PROJECT_ARCHITECT, "plan review", architect)
    assert step.action == (
        f"disposition the Mode-1 review's findings ({report}); the run is then the "
        f"Operator's (`deltactl run --build {BUILD}`)"
    )
    set_state(project, last_processed_milestone=1, operator_review={"milestone": 1, "summary": "s"})
    step = step_of(root)
    assert (step.owner, step.stage, step.command) == (PROJECT_ARCHITECT, "build", architect)
    assert step.action.startswith("disposition the operator-review pause at milestone 1: s — resuming")
    set_state(project, last_processed_milestone=1)
    step = step_of(root)
    assert (step.owner, step.stage, step.command) == (PROJECT_ARCHITECT, "gates", architect)
    assert step.action == (
        "the §7.2 gate span on the host (preflight, each directive's gate scripts through "
        "`deltactl gate run`, cleanup), one report per directive at "
        f"{sat}/.ai/reports/GATE_<directive>_{BUILD}.md"
    )
    write(reports / f"GATE_SD_01_x_{BUILD}.md", gate_text())
    write(sat / ".ai" / "_directives" / "SD_01_x.golden.md")
    step = step_of(root)
    assert (step.owner, step.stage, step.command) == (PROJECT_ARCHITECT, "givens", architect)
    assert "anchors for SD_01_x" in step.action
    write(reports / "anchors" / BUILD / "SD_01_x.json", "{}")
    step = step_of(root)
    assert (step.owner, step.stage, step.command) == (REVIEWER, "build review", f"deltactl session reviewer --build {BUILD}")
    write(reports / f"AR_MODE2_BUILDREVIEW_{BUILD}.md")
    assert step_of(root).stage == "close packet"
    trailer_commit(sat, f"Close-Packet: {BUILD}")
    step = step_of(root)
    assert (step.owner, step.stage) == (PROJECT_ARCHITECT, "closed")
    assert step.action == (
        f"the cycle is closed: promote the build into the satellite {sat} (its dry run, then "
        "without --dry-run), or plan the next build"
    )
    assert step.command == f"deltactl promote satellite --build {BUILD} --repo {sat} --dry-run"


def _sat_unreviewed(tmp_path, *, edit: bool = False, brief: bool = True, record: bool = True):
    root = make_root(tmp_path)
    project = make_build(root)
    sat = init_repo(tmp_path / "sat")
    write(project / ".ai" / "source_root", str(sat))
    reports = sat / ".ai" / "reports"
    if brief:
        write(reports / f"REVIEW_BRIEF_{BUILD}.md")
    if record:
        write(reports / f"PLAN_WARNINGS_{BUILD}.md")
    if edit:
        commit_file(project, "ms.txt", "1", "plan: hand edit")
    return root, project, sat


def test_satellite_hand_edit_without_the_brief_stays_the_project_architects(tmp_path):
    root, _, sat = _sat_unreviewed(tmp_path, edit=True, brief=False, record=False)
    step = step_of(root)
    assert (step.owner, step.stage) == (PROJECT_ARCHITECT, "plan review")
    assert f"REVIEW_BRIEF_{BUILD}.md" in step.action


def test_satellite_record_without_the_brief_stays_the_project_architects(tmp_path):
    root, _, sat = _sat_unreviewed(tmp_path, brief=False)
    step = step_of(root)
    assert (step.owner, step.stage) == (PROJECT_ARCHITECT, "plan review")
    assert f"REVIEW_BRIEF_{BUILD}.md" in step.action


def test_satellite_plan_review_with_the_brief_is_the_reviewers(tmp_path):
    root, _, sat = _sat_unreviewed(tmp_path)
    step = step_of(root)
    assert (step.owner, step.command) == (REVIEWER, f"deltactl session reviewer --plan {BUILD}")
    assert f"{sat}/.ai/reports/REVIEW_BRIEF_{BUILD}.md" in step.action
    assert f"{sat}/.ai/reports/AR_MODE1_PREREVIEW_{BUILD}.md" in step.action
    assert str(root / ".ai") not in step.action


def test_satellite_build_review_names_the_brief_and_its_report(tmp_path):
    root, _, sat = sat_world(tmp_path, closed=False)
    (sat / ".ai" / "reports" / f"AR_MODE2_BUILDREVIEW_{BUILD}.md").unlink()
    step = step_of(root)
    assert (step.owner, step.command) == (REVIEWER, f"deltactl session reviewer --build {BUILD}")
    assert f"{sat}/.ai/reports/REVIEW_BRIEF_{BUILD}.md" in step.action
    assert f"{sat}/.ai/reports/AR_MODE2_BUILDREVIEW_{BUILD}.md" in step.action
    assert str(root / ".ai") not in step.action


@pytest.mark.parametrize(
    "name, stage",
    [
        ("AR_MODE1_PREREVIEW", "plan review"),
        ("AR_MODE2_BUILDREVIEW", "build review"),
    ],
)
def test_satellite_ignores_a_review_at_the_framework_root(tmp_path, name, stage):
    root, project, sat = sat_world(tmp_path)
    mine = sat / ".ai" / "reports" / f"{name}_{BUILD}.md"
    mine.unlink()
    write(root / ".ai" / "reports" / mine.name)
    if stage == "plan review":
        (project / ".ai" / "foreman_state.json").unlink()  # a started build skips the review
    assert stage_of(root, stage).status == "todo"
    write(mine)
    assert stage_of(root, stage).status == "done"


def test_satellite_ignores_the_anchors_records_at_the_framework_root(tmp_path):
    root, _, sat = sat_world(tmp_path)
    record = sat / ".ai" / "reports" / "anchors" / BUILD / "Alpha.json"
    write(root / ".ai" / "reports" / "anchors" / BUILD / "Alpha.json", "{}")
    record.unlink()
    assert stage_of(root, "givens").status == "todo"
    write(record, "{}")
    assert stage_of(root, "givens").status == "done"


def test_satellite_ignores_a_close_packet_at_the_framework_root(tmp_path):
    root, _, sat = sat_world(tmp_path, closed=False)
    trailer_commit(root, f"Close-Packet: {BUILD}")
    assert stage_of(root, "close packet").status == "todo"
    trailer_commit(sat, f"Close-Packet: {BUILD}")
    assert stage_of(root, "close packet").status == "done"


def test_a_build_reads_the_satellite_its_record_names(tmp_path):
    root = make_root(tmp_path)
    project = make_build(root)
    one = init_repo(tmp_path / "one")
    two = init_repo(tmp_path / "two")
    for sat in (one, two):
        write(sat / ".ai" / "reports" / f"REVIEW_BRIEF_{BUILD}.md")
        write(sat / ".ai" / "reports" / f"PLAN_WARNINGS_{BUILD}.md")
    write(project / ".ai" / "source_root", str(one))
    assert (step_of(root).owner, step_of(root).stage) == (REVIEWER, "plan review")
    for f in (one, two):
        (f / ".ai" / "reports" / f"PLAN_WARNINGS_{BUILD}.md").unlink()
    assert step_of(root).owner == PROJECT_ARCHITECT
    write(two / ".ai" / "reports" / f"PLAN_WARNINGS_{BUILD}.md")
    assert step_of(root).owner == PROJECT_ARCHITECT


def test_a_replicated_project_architect_persona_is_no_satellite_record(tmp_path):
    root = make_root(tmp_path)
    project = make_build(root)
    write(project / "blueprints" / "personas" / "PROJECT_ARCHITECT.md")
    assert step_of(root).owner == ARCHITECT


def test_a_record_makes_a_satellite_build_even_with_a_compose_file(tmp_path):
    root, project, sat = _sat_unreviewed(tmp_path)
    write(project / "docker-compose.yml")
    assert step_of(root).owner == REVIEWER
    (sat / ".ai" / "reports" / f"PLAN_WARNINGS_{BUILD}.md").unlink()
    assert step_of(root).owner == PROJECT_ARCHITECT


def test_no_record_with_the_console_persona_is_the_console_roots_satellite(tmp_path, monkeypatch):
    console = init_repo(tmp_path / "console")
    monkeypatch.setattr("delta_console.build_records.console_root", lambda: console)
    root = make_root(tmp_path)
    project = make_build(root)
    write(project / "blueprints" / "personas" / "CONSOLE_ARCHITECT.md")
    assert step_of(root).owner == PROJECT_ARCHITECT
    write(project / "docker-compose.yml")
    assert step_of(root).owner == ARCHITECT


def test_satellite_givens_are_the_planned_directives_alone(tmp_path):
    root, _, sat = sat_world(tmp_path)
    write(sat / ".ai" / "_directives" / "Unplanned.golden.md")
    assert stage_of(root, "givens").status == "done"
    record = sat / ".ai" / "reports" / "anchors" / BUILD / "Alpha.json"
    record.unlink()
    assert stage_of(root, "givens").evidence == "1 missing"
    assert step_of(root).action.endswith(
        f"anchors for Alpha (deltactl eval anchors --directive Alpha --build {BUILD} "
        f"--directives-dir {sat}/.ai/_directives)"
    )
    write(record, "{}")
    (sat / ".ai" / "reports" / f"REVIEW_BRIEF_{BUILD}.md").unlink()
    assert cycle.missing_satellite_givens(BUILD, sat, ["Alpha"]) == [
        f"{sat}/.ai/reports/REVIEW_BRIEF_{BUILD}.md (the Project Architect's review brief)"
    ]


def test_a_blank_source_record_is_no_satellite(tmp_path):
    root = make_root(tmp_path)
    project = make_build(root)
    write(project / ".ai" / "source_root", "  \n")
    write(project / "docker-compose.yml")
    assert step_of(root).owner == ARCHITECT


# --- (14): see test_gate_report_id_is_the_report_a_discovered_script_names ------------------------
# --- (15): the warnings record --------------------------------------------------------------------


def test_warnings_record_moves_the_review_to_the_reviewer(tmp_path):
    root = make_root(tmp_path)
    make_build(root)
    write(root / ".ai" / "reports" / f"PLAN_WARNINGS_{BUILD}.md")
    step = step_of(root)
    assert (step.owner, step.stage) == (REVIEWER, "plan review")
    assert "edited" not in step.action
    assert f"PLAN_WARNINGS_{BUILD}.md" in stage_of(root, "plan review").evidence


def test_warnings_record_for_a_longer_build_name_does_not_count(tmp_path):
    root = make_root(tmp_path)
    make_build(root)
    write(root / ".ai" / "reports" / f"PLAN_WARNINGS_{BUILD}0.md")
    assert step_of(root).owner == ARCHITECT


def test_satellite_warnings_record_counts_in_the_satellite_only(tmp_path):
    root, _, sat = _sat_unreviewed(tmp_path, record=False)
    write(root / ".ai" / "reports" / f"PLAN_WARNINGS_{BUILD}.md")
    assert step_of(root).owner == PROJECT_ARCHITECT
    write(sat / ".ai" / "reports" / f"PLAN_WARNINGS_{BUILD}.md")
    step = step_of(root)
    assert step.owner == REVIEWER and "edited" not in step.action


# --- (16), (24), (28): no directives --------------------------------------------------------------


def test_no_plan_stems_leaves_gates_at_no_directives(tmp_path):
    root, _ = factory_world(tmp_path, stems=())
    gates = stage_of(root, "gates")
    assert (gates.status, gates.evidence) == ("todo", "no directives")
    step = step_of(root)
    assert (step.owner, step.stage) == (INTEGRATION, "gates")


def test_planned_stems_alone_decide_no_directives(tmp_path):
    root, project = factory_world(tmp_path, stems=())
    write(project / ".ai" / "SCOPE.json", json.dumps({"gates_rerun": ["SD_01_x"]}))
    write(project / ".ai" / "reports" / "GATE_SD01_OPERATOR_PASS.md", gate_text())
    gates = stage_of(root, "gates")
    assert (gates.status, gates.evidence) == ("todo", "no directives")
    assert step_of(root).stage == "gates"


def test_a_root_level_milestone_is_no_plan(tmp_path):
    root = make_root(tmp_path)
    project = init_repo(root / "data" / BUILD)
    write(project / "MILESTONE_1.md")
    assert stage_of(root, "plan").status == "todo"
    step = step_of(root)
    assert (step.owner, step.stage) == (OPERATOR, "plan")


# --- (17): a satellite build's gate reports -------------------------------------------------------

PENDING_ROW = ("1", "`cmd`", "", "OPERATOR")
HAND_ROW = ("2", "`deltactl reap --yes (the Operator, by hand); deltactl reap`", "", "OPERATOR")
DECLINED_NO_REASON = ("3", "`cmd`", "", "DECLINED")


def sat_gate(sat: Path, stem: str, text: str) -> Path:
    path = sat / ".ai" / "reports" / f"GATE_{stem}_{BUILD}.md"
    write(path, text)
    set_mtime(path, -100)
    return path


def run_gates(root: Path):
    return build_cycle(root, BUILD)


def test_pending_operator_row_keeps_gates_open_with_the_operators_rerun(tmp_path, monkeypatch):
    root, _, sat = sat_world(tmp_path)
    fake_runs(monkeypatch, {})
    sat_gate(sat, "Alpha", gate_text(rows=(PENDING_ROW,)))
    result = run_gates(root)
    gates = {s.name: s for s in result.stages}["gates"]
    assert gates.status == "todo"
    assert gates.evidence == "Alpha PASS (1 Operator step(s) pending)"
    assert result.next.owner == OPERATOR and result.next.stage == "gates"
    assert result.next.command == f"DELTA_GATE_OPERATOR=1 deltactl gate run --build {BUILD} --directive Alpha"
    assert result.next.action == (
        "the gate span's 1 pending Operator step(s) (Alpha 1): approve them as one block and run "
        "them, then the Project Architect records each in its report; or decline each with a "
        "reason in its report"
    )


def test_declined_without_a_reason_keeps_gates_open(tmp_path, monkeypatch):
    root, _, sat = sat_world(tmp_path)
    fake_runs(monkeypatch, {})
    sat_gate(sat, "Alpha", gate_text(rows=(DECLINED_NO_REASON,)))
    assert stage_of(root, "gates").status == "todo"
    assert step_of(root).owner == OPERATOR


@pytest.mark.parametrize("reason", ["", "-", "—"])
def test_declined_with_no_real_reason_is_pending(reason):
    assert cycle.pending_operator_steps(gate_text(rows=(("1", "c", reason, "DECLINED"),))) == ["1"]


def test_declined_with_a_reason_lets_gates_be_done(tmp_path, monkeypatch):
    root, _, sat = sat_world(tmp_path)
    fake_runs(monkeypatch, {})
    sat_gate(sat, "Alpha", gate_text(rows=(("3", "`cmd`", "out of scope", "DECLINED"),)))
    assert stage_of(root, "gates").status == "done"


def test_a_fail_elsewhere_makes_it_the_gate_span_not_the_operators(tmp_path, monkeypatch):
    root, _, sat = sat_world(tmp_path, stems=("Alpha", "Beta"))
    fake_runs(monkeypatch, {})
    sat_gate(sat, "Alpha", gate_text(rows=(PENDING_ROW,)))
    sat_gate(sat, "Beta", gate_text("FAIL"))
    step = step_of(root)
    assert (step.owner, step.stage) == (PROJECT_ARCHITECT, "gates")
    assert "gate span" in step.action


def test_accepted_fail_lets_gates_be_done(tmp_path):
    root, _, sat = sat_world(tmp_path)
    sat_gate(sat, "Alpha", accepted("known flake"))
    gates = stage_of(root, "gates")
    assert (gates.status, gates.evidence) == ("done", "Alpha FAIL (accepted)")


@pytest.mark.parametrize("reason", ["", "-", "—"])
def test_fail_with_no_real_reason_is_still_a_fail(tmp_path, reason):
    root, _, sat = sat_world(tmp_path)
    sat_gate(sat, "Alpha", accepted(reason))
    assert stage_of(root, "gates").status == "todo"
    assert step_of(root).stage == "gates"


def test_an_accepted_fail_still_waits_on_another_reports_pending_step(tmp_path, monkeypatch):
    root, _, sat = sat_world(tmp_path, stems=("Alpha", "Beta"))
    fake_runs(monkeypatch, {})
    sat_gate(sat, "Alpha", accepted("known flake"))
    sat_gate(sat, "Beta", gate_text(rows=(PENDING_ROW,)))
    step = step_of(root)
    assert stage_of(root, "gates").status == "todo"
    assert step.owner == OPERATOR and step.command.endswith("--directive Beta")


def test_the_accepted_line_without_an_overall_result_accepts_nothing(tmp_path):
    root, _, sat = sat_world(tmp_path)
    sat_gate(sat, "Alpha", "**Accepted by the Operator:** known flake\n")
    assert stage_of(root, "gates").status == "todo"


def test_a_hand_run_row_is_the_operators_by_its_own_command(tmp_path, monkeypatch):
    root, _, sat = sat_world(tmp_path)
    fake_runs(monkeypatch, {})
    sat_gate(sat, "Alpha", gate_text(rows=(HAND_ROW,)))
    result = run_gates(root)
    gates = {s.name: s for s in result.stages}["gates"]
    assert gates.status == "todo" and "(1 Operator step(s) pending)" in gates.evidence
    assert result.next.owner == OPERATOR
    assert result.next.command == "deltactl reap --yes"
    assert "DELTA_GATE_OPERATOR" not in result.next.command
    assert result.next.action == (
        "the gate span's 1 pending Operator step(s) run by hand (Alpha 1): run each, then the "
        f"Project Architect (`deltactl session architect --build {BUILD}`) records each in its "
        "report; or decline each with a reason in its report"
    )


def test_hand_run_commands_extracts_the_marked_segment():
    report = gate_text(rows=(HAND_ROW, PENDING_ROW))
    assert cycle.hand_run_commands(report) == ["deltactl reap --yes"]
    assert cycle.pending_operator_steps(report) == ["2", "1"]


def test_an_escaped_pipe_is_no_delimiter():
    report = "| a \\| b | c | OPERATOR |\n"
    assert cycle.pending_operator_steps(report) == ["a \\| b"]


def test_scripted_then_hand_run_in_two_reports(tmp_path, monkeypatch):
    root, _, sat = sat_world(tmp_path, stems=("Alpha", "Beta"))
    fake_runs(monkeypatch, {})
    sat_gate(sat, "Alpha", gate_text(rows=(PENDING_ROW, HAND_ROW)))
    sat_gate(sat, "Beta", gate_text(rows=(HAND_ROW,)))
    step = step_of(root)
    assert step.command == f"DELTA_GATE_OPERATOR=1 deltactl gate run --build {BUILD} --directive Alpha"
    assert step.action.startswith("the gate span's 1 pending Operator step(s) (Alpha 1):")
    fake_runs(monkeypatch, {"Alpha": FUTURE})
    step = step_of(root)
    assert step.owner == PROJECT_ARCHITECT
    fake_runs(monkeypatch, {"Alpha": FUTURE})
    sat_gate(sat, "Alpha", gate_text(rows=(HAND_ROW,)))
    set_mtime(sat / ".ai" / "reports" / f"GATE_Alpha_{BUILD}.md", -100)
    step = step_of(root)
    assert step.owner == OPERATOR
    assert step.command == "deltactl reap --yes; deltactl reap --yes"
    assert step.action.startswith("the gate span's 2 pending Operator step(s) run by hand (Alpha 1, Beta 1):")


def test_two_stems_with_scripted_rows_name_both_in_planned_order(tmp_path, monkeypatch):
    root, _, sat = sat_world(tmp_path, stems=("A", "B"))
    fake_runs(monkeypatch, {})
    sat_gate(sat, "A", gate_text(rows=(PENDING_ROW,)))
    sat_gate(sat, "B", gate_text(rows=(PENDING_ROW,)))
    assert step_of(root).command == f"DELTA_GATE_OPERATOR=1 deltactl gate run --build {BUILD} --directive A B"


RECORDING = (
    "ask the Operator for each, and keep the row of one not done OPERATOR, with why in its evidence"
)


@pytest.mark.parametrize("outcome", ["exit 0", "exit 1", "interrupted"])
def test_a_run_ended_after_the_report_hands_back_to_the_project_architect(tmp_path, monkeypatch, outcome):
    # The outcome of the run is not read: only the end of the newest `operator` run is.
    root, _, sat = sat_world(tmp_path)
    report = sat_gate(sat, "Alpha", gate_text(rows=(PENDING_ROW, DECLINED_NO_REASON, HAND_ROW)))
    fake_runs(monkeypatch, {"Alpha": FUTURE})
    result = run_gates(root)
    gates = {s.name: s for s in result.stages}["gates"]
    assert "(3 Operator step(s) pending)" in gates.evidence
    assert result.next.owner == PROJECT_ARCHITECT
    assert result.next.command == f"deltactl session architect --build {BUILD}"
    assert result.next.action == f"record the Operator's results in {report} (step(s) 1, 3): {RECORDING}"


def test_a_run_that_never_ended_or_ended_before_the_report_is_not_run(tmp_path, monkeypatch):
    root, _, sat = sat_world(tmp_path, stems=("Alpha", "Beta"))
    sat_gate(sat, "Alpha", gate_text(rows=(PENDING_ROW,)))
    sat_gate(sat, "Beta", gate_text(rows=(PENDING_ROW,)))
    fake_runs(monkeypatch, {"Beta": FUTURE})  # Alpha has no ended run
    assert step_of(root).command.endswith("--directive Alpha")
    fake_runs(monkeypatch, {"Alpha": PAST, "Beta": FUTURE})  # Alpha's ended before the report
    assert step_of(root).command.endswith("--directive Alpha")


def test_the_first_stem_run_leaves_the_second_the_operators(tmp_path, monkeypatch):
    root, _, sat = sat_world(tmp_path, stems=("A", "B"))
    sat_gate(sat, "A", gate_text(rows=(PENDING_ROW,)))
    report_b = sat_gate(sat, "B", gate_text(rows=(PENDING_ROW, ("4", "`c`", "", "OPERATOR"))))
    fake_runs(monkeypatch, {"A": FUTURE})
    step = step_of(root)
    assert step.owner == OPERATOR and step.handback is None
    assert step.command.endswith("--directive B")
    assert step.action.startswith("the gate span's 2 pending Operator step(s) (B 2):")
    fake_runs(monkeypatch, {"A": FUTURE, "B": FUTURE})
    step = step_of(root)
    report_a = sat / ".ai" / "reports" / f"GATE_A_{BUILD}.md"
    assert step.owner == PROJECT_ARCHITECT
    assert step.action == (
        f"record the Operator's results in {report_a} (step(s) 1); {report_b} (step(s) 1, 4): {RECORDING}"
    )


def test_hand_run_rows_alone_stay_the_operators_with_a_handback(tmp_path, monkeypatch):
    root, _, sat = sat_world(tmp_path, stems=("A", "B"))
    fake_runs(monkeypatch, {})
    report_a = sat_gate(sat, "A", gate_text(rows=(HAND_ROW,)))
    report_b = sat_gate(sat, "B", gate_text(rows=(HAND_ROW,)))
    step = step_of(root)
    assert step.owner == OPERATOR
    assert step.handback == (
        f"record the Operator's results in {report_a} (step(s) 2); {report_b} (step(s) 2): {RECORDING}"
    )


# --- (18)-(20), (23): the scoped rerun gates ------------------------------------------------------


def test_satellite_rerun_stem_missing_keeps_gates_open(tmp_path):
    root, project, sat = sat_world(tmp_path)
    write(project / ".ai" / "SCOPE.json", json.dumps({"gates_rerun": ["Other"]}))
    gates = stage_of(root, "gates")
    assert gates.status == "todo"
    assert gates.evidence == "Alpha PASS · Other missing (rerun: §7.2 changed)"
    assert step_of(root).owner == PROJECT_ARCHITECT and step_of(root).stage == "gates"
    sat_gate(sat, "Other", gate_text())
    gates = stage_of(root, "gates")
    assert gates.status == "done"
    assert gates.evidence == "Alpha PASS · Other PASS (rerun: §7.2 changed)"


def test_a_rerun_entry_that_is_planned_is_gated_once_unmarked(tmp_path):
    root, project, _ = sat_world(tmp_path)
    write(project / ".ai" / "SCOPE.json", json.dumps({"gates_rerun": ["Alpha"]}))
    gates = stage_of(root, "gates")
    assert (gates.status, gates.evidence) == ("done", "Alpha PASS")


@pytest.mark.parametrize("scope", [None, {"gates_rerun": [], "changed": ["X"]}])
def test_no_rerun_rule_leaves_the_gates_as_without_it(tmp_path, scope):
    root, project, _ = sat_world(tmp_path)
    before = stage_of(root, "gates")
    if scope is not None:
        write(project / ".ai" / "SCOPE.json", json.dumps(scope))
    after = stage_of(root, "gates")
    assert after == before == cycle.Stage("gates", "done", "Alpha PASS")


@pytest.mark.parametrize(
    "content, why",
    [
        (b"\xff\xfe\x00bad", "unreadable"),
        (b"{", "not JSON"),
        (b"[]", "not an object"),
        (b"{}", "no gates_rerun list"),
        (b'{"gates_rerun": "X"}', "no gates_rerun list"),
        (b'{"gates_rerun": [""]}', "a gates_rerun entry is not a stem"),
        (b'{"gates_rerun": [3]}', "a gates_rerun entry is not a stem"),
    ],
)
def test_an_ill_formed_scope_file_keeps_gates_open_and_never_crashes(tmp_path, capsys, content, why):
    root, project, _ = sat_world(tmp_path)
    scope = project / ".ai" / "SCOPE.json"
    scope.write_bytes(content)
    gates = stage_of(root, "gates")
    assert (gates.status, gates.evidence) == ("todo", f".ai/SCOPE.json ill-formed: {why}")
    with pytest.raises(ValueError, match=f"ill-formed: {why}"):
        cycle.rerun_stems(project)
    assert cycle.cmd_next(root, BUILD) == 0
    assert f".ai/SCOPE.json ill-formed: {why}" in capsys.readouterr().out


def test_factory_rerun_gate(tmp_path):
    root, project = factory_world(tmp_path)
    write(project / ".ai" / "SCOPE.json", json.dumps({"gates_rerun": ["SD_02_y"]}))
    gates = stage_of(root, "gates")
    assert gates.status == "todo"
    assert gates.evidence == "SD01 PASS · SD02 missing (rerun: §7.2 changed)"
    assert (step_of(root).owner, step_of(root).stage) == (INTEGRATION, "gates")
    write(project / ".ai" / "reports" / "GATE_SD02_OPERATOR_PASS.md", gate_text())
    gates = stage_of(root, "gates")
    assert gates.status == "done"
    assert gates.evidence == "SD01 PASS · SD02 PASS (rerun: §7.2 changed)"


def test_the_framework_roots_gate_report_is_not_the_builds(tmp_path):
    root, project = factory_world(tmp_path)
    (project / ".ai" / "reports" / "GATE_SD01_OPERATOR_PASS.md").unlink()
    write(root / ".ai" / "reports" / "GATE_SD01_OPERATOR_PASS.md", gate_text())
    assert stage_of(root, "gates").evidence == "SD01 missing"


# --- (25): a factory build's accepted FAIL --------------------------------------------------------


def test_factory_accepted_fail_is_done(tmp_path):
    root, project = factory_world(tmp_path)
    write(project / ".ai" / "reports" / "GATE_SD01_OPERATOR_PASS.md", accepted("known"))
    gates = stage_of(root, "gates")
    assert (gates.status, gates.evidence) == ("done", "SD01 FAIL (accepted)")


@pytest.mark.parametrize("text", [accepted("-"), "**Accepted by the Operator:** known\n"])
def test_factory_unaccepted_fail_is_the_gate_span(tmp_path, text):
    root, project = factory_world(tmp_path)
    write(project / ".ai" / "reports" / "GATE_SD01_OPERATOR_PASS.md", text)
    assert stage_of(root, "gates").status == "todo"
    step = step_of(root)
    assert (step.owner, step.stage) == (INTEGRATION, "gates")


def test_factory_pending_rows_are_not_read(tmp_path):
    root, project = factory_world(tmp_path)
    write(project / ".ai" / "reports" / "GATE_SD01_OPERATOR_PASS.md", gate_text(rows=(PENDING_ROW,)))
    assert stage_of(root, "gates").status == "done"


# --- (21): promoted, released, published ----------------------------------------------------------


def promote(sat: Path, build: str = BUILD) -> str:
    return trailer_commit(sat, f"Promoted-Build: {build}", subject="promote")


def release(sat: Path, promotion: str, *, tags=("v1.0.0",), branch: str = "rel") -> str:
    git(sat, "checkout", "-b", branch)
    sha = trailer_commit(sat, f"Promotion-Commit: {promotion}", subject="release")
    for tag in tags:
        git(sat, "tag", tag)
    git(sat, "checkout", "main")
    return sha


def remote_ref(sat: Path, remote: str, branch: str, sha: str, *, add_remote: bool = True) -> str:
    if add_remote:
        git(sat, "remote", "add", remote, str(sat.parent / "elsewhere"))
    ref = f"refs/remotes/{remote}/{branch}"
    git(sat, "update-ref", ref, sha)
    return ref


def manifest(sat: Path, text: str = '[satellite]\nthreshold = "x"\n') -> None:
    write(sat / "hard-assets.toml", text)


def test_a_promoted_satellite_build_gains_the_promoted_stage(tmp_path):
    root, _, sat = sat_world(tmp_path)
    sha = promote(sat)
    result = build_cycle(root, BUILD)
    assert result.stages[-1] == cycle.Stage("promoted", "done", f"Promoted-Build: {BUILD} ({sha[:12]})")
    assert result.next.owner == PROJECT_ARCHITECT and result.next.stage == "promoted"
    assert result.next.action == (
        f"{BUILD} is promoted ({sha[:12]}): the repository's own check on the promoted tree, then "
        "release it (its dry run first), or plan the next build"
    )
    assert result.next.command == f"deltactl promote release --tag <tag> --repo {sat} --dry-run"


def test_a_promoted_build_of_a_longer_name_does_not_promote(tmp_path):
    root, _, sat = sat_world(tmp_path)
    promote(sat, BUILD + "0")
    assert step_of(root).stage == "closed"
    assert stage_of(root, "close packet").status == "done"
    assert cycle.promoted_by(sat, BUILD) is None


def test_a_release_adds_the_released_stage_and_the_publish_step(tmp_path):
    root, _, sat = sat_world(tmp_path)
    sha = release_sha = None
    sha = promote(sat)
    release_sha = release(sat, sha)
    result = build_cycle(root, BUILD)
    assert result.stages[-1] == cycle.Stage("released", "done", f"{release_sha[:12]} v1.0.0")
    assert result.next.owner == OPERATOR and result.next.stage == "released"
    assert result.next.action == (
        f"{BUILD} is released ({release_sha[:12]}): publish it to the release remote (its dry run "
        "first), or plan the next build (a publish made from another clone shows here after "
        "`git fetch`)"
    )
    assert result.next.command == (
        f"deltactl promote publish --tag v1.0.0 --remote <release remote> --repo {sat} --dry-run"
    )


def test_an_untagged_release(tmp_path):
    root, _, sat = sat_world(tmp_path)
    rel = release(sat, promote(sat), tags=())
    result = build_cycle(root, BUILD)
    assert result.stages[-1].evidence == f"{rel[:12]} untagged"
    assert "--tag <tag> " in result.next.command


def test_a_release_naming_another_promotion_does_not_count(tmp_path):
    root, _, sat = sat_world(tmp_path)
    sha = promote(sat)
    release(sat, "0" * 40)
    result = build_cycle(root, BUILD)
    assert result.stages[-1].name == "promoted"
    assert result.next.stage == "promoted"
    assert cycle.released_by(sat, sha) is None


def test_two_tags_name_neither_in_the_command(tmp_path):
    root, _, sat = sat_world(tmp_path)
    rel = release(sat, promote(sat), tags=("v1.0.0", "v1.0.1"))
    result = build_cycle(root, BUILD)
    assert result.stages[-1].evidence == f"{rel[:12]} v1.0.0, v1.0.1"
    assert "--tag <tag> " in result.next.command
    assert "v1.0" not in result.next.command


def test_a_factory_build_promoted_in_the_framework_root(tmp_path):
    root, _ = closed_factory(tmp_path)
    sha = promote(root)
    result = build_cycle(root, BUILD)
    assert result.stages[-1].name == "promoted"
    assert result.next.owner == ARCHITECT and result.next.stage == "promoted"
    assert result.next.command == f"deltactl promote release --tag <tag> --repo {root} --dry-run"
    assert sha[:12] in result.stages[-1].evidence


def test_an_earlier_promotion_on_main_makes_the_closed_step_promote_framework(tmp_path):
    root, _ = closed_factory(tmp_path)
    promote(root, "other")
    step = step_of(root)
    assert (step.owner, step.stage) == (OPERATOR, "closed")
    assert step.command == f"deltactl promote framework --build {BUILD} --dry-run"
    assert step.action == (
        f"the cycle is closed: promote the build into the framework repository {root} (its dry "
        "run, then without --dry-run), or plan the next build"
    )
    assert cycle.promotes_in_place(root) is True


def test_a_promotion_merged_off_the_first_parent_line_is_not_in_place(tmp_path):
    root, _ = closed_factory(tmp_path)
    git(root, "checkout", "-b", "side")
    trailer_commit(root, "Promoted-Build: other", subject="side promote")
    git(root, "checkout", "main")
    git(root, "merge", "--no-ff", "side", "-m", "merge side")
    assert cycle.promotes_in_place(root) is False
    assert step_of(root).command == f"deltactl promote build --from data/{BUILD} --to <new framework root>"


def published_world(tmp_path):
    root, _, sat = sat_world(tmp_path)
    promotion = promote(sat)
    rel = release(sat, promotion)
    return root, sat, promotion, rel


def test_a_remote_ref_at_the_release_publishes(tmp_path):
    root, sat, _, rel = published_world(tmp_path)
    manifest(sat)
    ref = remote_ref(sat, "public", "release", rel)
    result = build_cycle(root, BUILD)
    assert result.stages[-1] == cycle.Stage("published", "done", f"{ref} ({rel[:12]})")
    assert result.next == cycle.NextStep(
        OPERATOR, f"{BUILD} is published ({ref}): the cycle is complete, plan the next build", None, stage="published"
    )


def test_the_released_action_ends_with_the_fetch_note_without_a_ref(tmp_path):
    root, sat, _, _ = published_world(tmp_path)
    manifest(sat)
    assert step_of(root).action.endswith("(a publish made from another clone shows here after `git fetch`)")


def test_a_ref_after_the_release_publishes(tmp_path):
    root, sat, _, rel = published_world(tmp_path)
    manifest(sat)
    git(sat, "checkout", "rel")
    child = trailer_commit(sat, "Note: x", subject="after")
    git(sat, "checkout", "main")
    ref = remote_ref(sat, "public", "release", child)
    result = build_cycle(root, BUILD)
    assert result.stages[-1].name == "published"
    assert result.stages[-1].evidence == f"{ref} ({child[:12]})"


def test_refs_that_do_not_publish_keep_released(tmp_path):
    root, sat, promotion, rel = published_world(tmp_path)
    manifest(sat)
    remote_ref(sat, "public", "release", promotion)  # at the promotion, before the release
    remote_ref(sat, "public", "main", rel, add_remote=False)  # the wrong branch
    git(sat, "update-ref", "refs/remotes/stranger/release", rel)  # not a remote
    result = build_cycle(root, BUILD)
    assert result.stages[-1].name == "released"
    assert result.next.stage == "released"


def test_a_manifest_published_branch_decides_the_ref(tmp_path):
    root, sat, _, rel = published_world(tmp_path)
    manifest(sat, '[satellite]\nthreshold = "x"\npublished_branch = "main"\n')
    remote_ref(sat, "public", "release", rel)
    assert build_cycle(root, BUILD).stages[-1].name == "released"
    ref = remote_ref(sat, "public", "main", rel, add_remote=False)
    assert build_cycle(root, BUILD).stages[-1].evidence == f"{ref} ({rel[:12]})"


@pytest.mark.parametrize(
    "manifest_text",
    [None, "this is = not [toml", '[satellite]\nbranch = "main"\n'],
    ids=["no manifest", "not TOML", "no threshold"],
)
def test_no_usable_manifest_never_publishes(tmp_path, manifest_text):
    root, sat, _, rel = published_world(tmp_path)
    if manifest_text is not None:
        manifest(sat, manifest_text)
    remote_ref(sat, "public", "release", rel)
    assert cycle.published_ref(sat, rel) is None
    assert build_cycle(root, BUILD).stages[-1].name == "released"


# --- (22): render ---------------------------------------------------------------------------------


def test_render_names_the_operator_on_a_build_with_no_git(tmp_path):
    root = make_root(tmp_path)
    (root / "data" / BUILD).mkdir()
    lines = render(build_cycle(root, BUILD))
    assert lines[0] == f"=== deltactl next — {BUILD}"
    assert "  [todo] scaffold  no .git" in lines
    at = next(i for i, line in enumerate(lines) if line.startswith("Next — "))
    assert lines[at].startswith("Next — Operator: ")
    assert lines[at + 1] == f"  deltactl init {BUILD}"
    assert len(lines) == at + 2


def test_render_has_no_command_line_for_a_commandless_step():
    c = cycle.Cycle("b", (cycle.Stage("x", "done", "e"),), cycle.NextStep(OPERATOR, "act", None, stage="published"))
    assert render(c) == ["=== deltactl next — b", "  [done] x  e", "Next — Operator: act"]


# --- (26): build_names ----------------------------------------------------------------------------


def test_build_names_lists_only_directories_with_a_git(tmp_path):
    root = make_root(tmp_path)
    make_build(root)
    (root / "data" / "nogit").mkdir()
    write(root / "data" / "afile")
    assert cycle.build_names(root) == [BUILD]
    assert cycle.build_names(tmp_path / "empty") == []


# --- (29): constants and git flags ----------------------------------------------------------------


def test_reviewer_literal():
    assert cycle.REVIEWER == "Adversarial Reviewer"


def test_every_git_call_has_devnull_stdin_and_a_timeout(tmp_path):
    root, sat, promotion, rel = published_world(tmp_path)
    manifest(sat)
    calls = []

    def recording(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.run(argv, **kwargs)

    assert cycle.released_by(sat, promotion, recording) == rel
    cycle.promoted_by(sat, BUILD, recording)
    cycle.published_ref(sat, rel, recording)
    cycle.build_cycle(root, BUILD, recording)
    assert calls
    for argv, kwargs in calls:
        assert argv[:3] == ["git", "-C", str(argv[2])]
        assert kwargs["stdin"] == subprocess.DEVNULL
        assert kwargs["timeout"] == 10
        assert kwargs["capture_output"] is True and kwargs["text"] is True
        assert not {"fetch", "ls-remote"} & set(argv)


def test_no_git_directory_means_no_git_call(tmp_path):
    def forbidden(*a, **k):
        raise AssertionError("git was called")

    plain = tmp_path / "plain"
    plain.mkdir()
    assert cycle.released_by(plain, "x", forbidden) is None
    assert cycle.promoted_by(plain, "x", forbidden) is None
    assert cycle.promotes_in_place(plain, forbidden) is False
    assert cycle.close_packet_committed(plain, "x", forbidden) is False
    assert cycle.superseded_by(plain, "x", forbidden) is None
    assert cycle.plan_edit_times(plain, [], forbidden) == []


def test_a_failing_git_reads_as_nothing(tmp_path):
    root = make_root(tmp_path)

    def failing(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 128, stdout="deadbeef\tb\n", stderr="boom")

    assert cycle.promoted_by(root, BUILD, failing) is None
    assert cycle.promotes_in_place(root, failing) is False

    def hanging(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, 10)

    assert cycle.close_packet_committed(root, BUILD, hanging) is False


# --- the build stage and plan_edit_times ----------------------------------------------------------


def test_plan_edit_times_skips_the_plan_commits_of_planned_stems(tmp_path):
    project = init_repo(tmp_path / "p")
    commit_file(project, "a", "1", "plan: SD_01_x")
    assert cycle.plan_edit_times(project, ["SD_01_x"]) == []
    commit_file(project, "b", "2", "plan: tweak the milestones")
    commit_file(project, "c", "3", "unrelated")
    assert len(cycle.plan_edit_times(project, ["SD_01_x"])) == 1
    assert len(cycle.plan_edit_times(project, [])) == 2


def test_a_hand_edit_older_than_the_review_leaves_the_dispositions_step(tmp_path):
    root = make_root(tmp_path)
    project = make_build(root)
    commit_file(project, "ms.txt", "1", "plan: hand edit")
    report = write(root / ".ai" / "reports" / f"AR_MODE1_PREREVIEW_{BUILD}.md")
    set_mtime(report, 1000)
    assert step_of(root).action.startswith("disposition the Mode-1 review's findings")
    set_mtime(report, -1000)
    assert step_of(root).stage == "build"


def test_the_dispositions_step_lists_every_round_joined(tmp_path):
    root = make_root(tmp_path)
    make_build(root)
    write(root / ".ai" / "reports" / f"AR_MODE1_PREREVIEW_{BUILD}.md")
    write(root / ".ai" / "reports" / f"AR_MODE1_PREREVIEW_{BUILD}_r2.md")
    assert f"({'AR_MODE1_PREREVIEW_b.md'}, AR_MODE1_PREREVIEW_b_r2.md)" in step_of(root).action


def test_a_complete_build_state_is_done_and_a_short_one_is_not(tmp_path):
    root = make_root(tmp_path)
    project = make_build(root, milestones=3)
    set_state(project, last_processed_milestone=2)
    assert stage_of(root, "build").status == "todo"
    set_state(project, last_processed_milestone=3)
    assert stage_of(root, "build").status == "done"


def test_an_unreadable_foreman_state_is_started_but_not_done(tmp_path):
    root = make_root(tmp_path)
    project = make_build(root)
    write(project / ".ai" / "foreman_state.json", "{")
    result = build_cycle(root, BUILD)
    assert result.started is True
    assert {s.name: s for s in result.stages}["build"].status == "todo"


def test_stage_names_and_order(tmp_path):
    root, _ = closed_factory(tmp_path)
    names = [s.name for s in build_cycle(root, BUILD).stages]
    assert names == [
        "scaffold", "plan", "plan review", "build", "gates", "givens", "build review", "close packet"
    ]
    assert all(s.status in ("done", "todo", "skipped") for s in build_cycle(root, BUILD).stages)


def test_a_missing_build_directory_still_yields_the_scaffold_step(tmp_path):
    root = make_root(tmp_path)
    assert step_of(root, "ghost").command == "deltactl init ghost"


def test_cmd_next_refuses_a_non_directory_and_lists_the_builds(tmp_path, capsys):
    root = make_root(tmp_path)
    make_build(root)
    write(root / "data" / "afile")
    for name in ("afile", "ghost"):
        with pytest.raises(FileNotFoundError) as caught:
            cycle.cmd_next(root, name)
        message = str(caught.value)
        assert f"data/{name}" in message
        assert f"Builds here: {BUILD}." in message
        assert f"deltactl init {name}" in message
    assert capsys.readouterr().out == ""


def test_cmd_next_with_no_builds_says_none(tmp_path):
    root = make_root(tmp_path)
    with pytest.raises(FileNotFoundError, match="Builds here: none."):
        cycle.cmd_next(root, "ghost")


def test_cmd_next_prints_to_the_given_stream(tmp_path):
    import io

    root = make_root(tmp_path)
    make_build(root)
    out = io.StringIO()
    assert cycle.cmd_next(root, BUILD, out) == 0
    assert out.getvalue().splitlines() == render(build_cycle(root, BUILD))


def test_next_report_is_the_render_of_the_cycle(tmp_path):
    root = make_root(tmp_path)
    make_build(root)
    assert cycle.next_report(root, BUILD) == render(build_cycle(root, BUILD))
