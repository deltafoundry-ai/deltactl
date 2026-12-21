"""§4.1 1-27: the build cycle over synthetic git repositories and artifact files.

Every boundary `plan` and `run` would reach is stubbed; `next` itself runs only `git`, on
repositories each test makes.
"""

import json
import os
from pathlib import Path

import pytest

from delta_console import workflows
from delta_console.anchors import record_path
from delta_console.build_records import satellite_root
from delta_console.cli import main
from delta_console.cycle import (
    ARCHITECT,
    INTEGRATION,
    OPERATOR,
    PROJECT_ARCHITECT,
    REVIEWER,
    build_cycle,
    build_names,
    gate_report_id,
    hand_run_commands,
    missing_review_givens,
    next_report,
    pending_operator_steps,
    render,
    review_reports,
)
from delta_console.gate import GateScript
from tests.gitrepo import commit_file, git, init_repo

BUILD = "bld-7"
STEM = "SD_01_alpha"
UUID_LOG = "0b8f3c1e-5a2d-4f6b-9c7e-1d2a3b4c5d6e.jsonl"
BEFORE, AT_REVIEW, AFTER = 1_600_000_000, 1_700_000_000, 1_800_000_000
GATE_ACTION = "the §7.2 gate span (preflight, every directive's gate, cleanup)"


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    """No session of the host's, no reporter left over, and no factory boundary reachable."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(workflows, "NEXT_REPORT", None)

    def unreachable(*args, **kwargs):
        raise AssertionError("a boundary was reached")

    async def unreachable_async(*args, **kwargs):
        raise AssertionError("a boundary was reached")

    monkeypatch.setattr(workflows, "preflight", unreachable)
    monkeypatch.setattr(workflows, "preflight_flag", unreachable)
    for name in ("run_script", "compose_up", "host_install", "venv_install"):
        monkeypatch.setattr(workflows, name, unreachable_async)


def write(path: Path, text: str = "x\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def empty_commit(repo: Path, message: str) -> str:
    git(repo, "commit", "--allow-empty", "-m", message)
    return git(repo, "rev-parse", "HEAD").stdout.strip()


def report_text(result="PASS", rows=(), accepted=None) -> str:
    lines = ["# Gate"]
    if result is not None:
        lines.append(f"**Overall Result:** {result}")
    if accepted is not None:
        lines.append(f"**Accepted by the Operator:** {accepted}")
    lines += ["", "| step | command | evidence | result |", "|---|---|---|---|"]
    lines += [f"| {step} | {command} | {evidence} | {outcome} |" for step, command, evidence, outcome in rows]
    return "\n".join(lines) + "\n"


class World:
    """A framework root holding one build, factory or satellite."""

    def __init__(self, tmp_path: Path, monkeypatch, *, satellite=False, build=BUILD, compose=True):
        self.monkeypatch = monkeypatch
        self.build = build
        self.root = (tmp_path / "fw").resolve()
        init_repo(self.root, commit=False)
        write(self.root / ".gitignore", "data/\n")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-m", "framework")
        self.project = self.root / "data" / build
        self.sat = init_repo((tmp_path / "sat").resolve()) if satellite else None
        self.records = self.sat or self.root
        self.reports = self.records / ".ai" / "reports"
        self.compose = compose

    def scaffold(self):
        init_repo(self.project)
        if self.sat is not None:
            write(self.project / ".ai" / "source_root", f"{self.sat}\n")
        elif self.compose:
            write(self.project / "docker-compose.yml", "services: {}\n")
        return self

    def plan(self, stems=(STEM,), milestones=2, *, golden=True):
        for number in range(1, milestones + 1):
            write(self.project / ".ai" / "milestones" / f"MILESTONE_{number}.md")
        for stem in stems:
            write(self.project / ".ai" / "milestones" / f"MILESTONE_PLAN_{stem}.md")
            if golden:
                write(self.records / ".ai" / "_directives" / f"{stem}.golden.md")
        git(self.project, "add", "-A")
        git(self.project, "commit", "--allow-empty", "-m", f"plan: {stems[0] if stems else 'x'}")
        return self

    def hand_edit(self, when: int):
        self.monkeypatch.setenv("GIT_COMMITTER_DATE", f"@{when} +0000")
        empty_commit(self.project, "plan: review rows H1-H3")
        self.monkeypatch.delenv("GIT_COMMITTER_DATE")
        return self

    def warnings(self, root=None, name=None):
        base = self.reports if root is None else root / ".ai" / "reports"
        write(base / f"PLAN_WARNINGS_{name or self.build}.md")
        return self

    def brief(self):
        write(self.sat / ".ai" / "reports" / f"REVIEW_BRIEF_{self.build}.md")
        return self

    def review(self, prefix="AR_MODE1_PREREVIEW", *, root=None, mtime=AT_REVIEW):
        base = self.reports if root is None else root / ".ai" / "reports"
        path = write(base / f"{prefix}_{self.build}.md")
        os.utime(path, (mtime, mtime))
        return self

    def build_review(self, *, root=None):
        return self.review("AR_MODE2_BUILDREVIEW", root=root)

    def state(self, last=2, operator_review=None):
        data = {"last_processed_milestone": last}
        if operator_review is not None:
            data["operator_review"] = operator_review
        write(self.project / ".ai" / "foreman_state.json", json.dumps(data))
        return self

    def gate(self, stem=STEM, result="PASS", rows=(), accepted=None):
        if self.sat is None:
            path = self.project / ".ai" / "reports" / f"GATE_{gate_report_id(stem)}_OPERATOR_PASS.md"
        else:
            path = self.sat / ".ai" / "reports" / f"GATE_{stem}_{self.build}.md"
        write(path, report_text(result, rows, accepted))
        return self

    def preconditions(self):
        write(self.root / ".ai" / "reports" / f"PRECONDITIONS_{self.build}.md")
        return self

    def anchors(self, stem=STEM, *, root=None):
        write(record_path(root or self.records, self.build, stem), "{}\n")
        return self

    def scope(self, text):
        path = self.project / ".ai" / "SCOPE.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
        return self

    def close(self, *, root=None, extra=""):
        empty_commit(root or self.records, f"close\n\nClose-Packet: {self.build}{extra}")
        return self

    def built(self, stems=(STEM,)):
        """Scaffolded, planned, reviewed and run to the last milestone."""
        self.scaffold().plan(stems)
        if self.sat is not None:
            self.brief()
        return self.review().state(2)

    def finished(self, stems=(STEM,)):
        """Every one of the eight stages done."""
        self.built(stems)
        for stem in stems:
            self.gate(stem).anchors(stem)
        if self.sat is None:
            self.preconditions()
        return self.build_review().close()

    def cycle(self):
        return build_cycle(self.root, self.build)

    def stage(self, name, cycle=None):
        return next(stage for stage in (cycle or self.cycle()).stages if stage.name == name)

    def argv(self, *rest):
        return ["--framework-root", str(self.root), *rest]


@pytest.fixture
def factory(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


@pytest.fixture
def satellite(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch, satellite=True)


# ---- 1, 10 ------------------------------------------------------------------------------------


def walk(world) -> dict:
    """Carry one factory build through every stage; the next step after each artifact."""
    steps = {}

    def take(label):
        steps[label] = world.cycle().next

    world.project.mkdir(parents=True)
    take("init")
    world.scaffold()
    take("plan")
    world.plan()
    take("warnings")
    world.warnings()
    world.hand_edit(BEFORE)
    take("review")
    world.review()
    take("dispositions")
    world.hand_edit(AFTER)
    take("run")
    world.state(1, operator_review={"milestone": 1, "summary": "seam was guessed"})
    take("pause")
    world.state(1)
    take("short")
    world.state(2)
    take("gates")
    world.gate(result="FAIL")
    take("gates fail")
    world.gate()
    take("preconditions")
    world.preconditions()
    take("anchors")
    world.anchors()
    take("build review")
    world.build_review()
    take("close")
    world.close()
    take("closed")
    return steps


def test_1_each_artifact_moves_the_next_step_to_its_owner_and_command(factory):
    root, b = factory.root, BUILD
    session = f"deltactl session architect --build {b}"
    steps = walk(factory)
    expected = {
        "init": (OPERATOR, f"deltactl init {b}"),
        "plan": (OPERATOR, f"deltactl plan --directive <directive> ... --build {b}"),
        "warnings": (ARCHITECT, session),
        "review": (REVIEWER, f"deltactl session reviewer --plan {b}"),
        "dispositions": (ARCHITECT, session),
        "run": (OPERATOR, f"deltactl run --build {b}"),
        "pause": (ARCHITECT, session),
        "short": (OPERATOR, f"deltactl run --build {b}"),
        "gates": (INTEGRATION, f"deltactl session integration --build {b}"),
        "gates fail": (INTEGRATION, f"deltactl session integration --build {b}"),
        "preconditions": (ARCHITECT, session),
        "anchors": (ARCHITECT, session),
        "build review": (REVIEWER, f"deltactl session reviewer --build {b}"),
        "close": (ARCHITECT, session),
        "closed": (OPERATOR, f"deltactl promote build --from data/{b} --to <new framework root>"),
    }
    assert {label: (step.owner, step.command) for label, step in steps.items()} == expected
    assert f"PLAN_WARNINGS_{b}.md" in steps["warnings"].action
    assert "of the edited plan" in steps["review"].action
    assert f"deltactl run --build {b}" in steps["dispositions"].action
    assert "milestone 1" in steps["pause"].action and "seam was guessed" in steps["pause"].action
    assert steps["gates"].action == GATE_ACTION
    assert f"{root}/.ai/reports/PRECONDITIONS_{b}.md (the Framework Architect's precondition record)" in (
        steps["preconditions"].action
    )
    assert f"anchors for {STEM} (deltactl eval anchors --directive {STEM} --build {b})" in steps["anchors"].action
    assert steps["closed"].action == (
        "the cycle is closed: promote the build into a new framework root, or plan the next build"
    )
    assert [stage.status for stage in factory.cycle().stages] == ["done"] * 8


def test_1_a_failing_gate_report_shows_in_the_evidence(factory):
    factory.built().gate(result="FAIL")
    assert factory.stage("gates").evidence == "SD01 FAIL"


def test_10_every_step_carries_its_stage_and_the_architects_command_is_the_session(factory):
    steps = walk(factory)
    assert {label: step.stage for label, step in steps.items()} == {
        "init": "scaffold",
        "plan": "plan",
        "warnings": "plan review",
        "review": "plan review",
        "dispositions": "plan review",
        "run": "build",
        "pause": "build",
        "short": "build",
        "gates": "gates",
        "gates fail": "gates",
        "preconditions": "givens",
        "anchors": "givens",
        "build review": "build review",
        "close": "close packet",
        "closed": "closed",
    }
    commands = {step.command for label, step in steps.items() if step.owner == ARCHITECT}
    assert commands == {f"deltactl session architect --build {BUILD}"}


# ---- 2 ----------------------------------------------------------------------------------------


def test_2_a_plan_review_not_run_before_the_build_is_skipped_and_the_cycle_still_closes(factory):
    factory.scaffold().plan().state(1)
    cycle = factory.cycle()
    assert factory.stage("plan review", cycle).status == "skipped"
    assert cycle.next.stage == "build"
    factory.state(2).gate().preconditions().anchors().build_review().close()
    cycle = factory.cycle()
    assert factory.stage("plan review", cycle).status == "skipped"
    assert cycle.next.stage == "closed"


def test_2_a_review_awaiting_dispositions_reads_done(factory):
    factory.scaffold().plan().review()
    cycle = factory.cycle()
    assert cycle.next.stage == "plan review" and cycle.next.owner == ARCHITECT
    assert factory.stage("plan review", cycle).status == "done"


def test_2_a_review_that_ran_reads_done_on_a_superseded_build(factory):
    factory.scaffold().plan().review().close(extra="\nSuperseded-By: bld-8")
    assert factory.stage("plan review").status == "done"


# ---- 3 ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name, started",
    [("claude_code_events.jsonl", False), ("session-notes.jsonl", False), (UUID_LOG, True)],
)
def test_3_only_a_uuid_log_shows_the_build_started(factory, name, started):
    factory.scaffold().plan()
    write(factory.project / ".claude" / name)
    cycle = factory.cycle()
    assert cycle.started is started
    assert factory.stage("plan review", cycle).status == ("skipped" if started else "todo")


def test_3_a_uuid_log_in_a_subdirectory_does_not_count(factory):
    factory.scaffold().plan()
    write(factory.project / ".claude" / "sub" / UUID_LOG)
    assert factory.cycle().started is False


# ---- 4, 5, 6 ----------------------------------------------------------------------------------


def test_4_review_reports_takes_a_later_round_and_not_a_longer_build_name(tmp_path):
    for name in ("AR_X_b1.md", "AR_X_b1_r2.md", "AR_X_b10.md", "AR_X_b1-2.md"):
        write(tmp_path / name)
    assert [path.name for path in review_reports(tmp_path, "AR_X", "b1")] == ["AR_X_b1.md", "AR_X_b1_r2.md"]


@pytest.mark.parametrize(
    "message",
    [f"close\n\nClose-Packet: {BUILD}0", f"the Close-Packet trailer of {BUILD} comes later"],
)
def test_5_the_close_packet_trailer_matches_the_build_exactly(factory, message):
    factory.finished()
    git(factory.root, "reset", "--hard", "HEAD~1")
    assert factory.stage("close packet").status == "todo"
    empty_commit(factory.root, message)
    assert factory.stage("close packet").status == "todo"


@pytest.mark.parametrize(
    "stem, expected",
    [("SD_03a_Thing", "SD03a"), ("SD_01_Thing", "SD01"), ("DeltaConsoleCore", "DeltaConsoleCore")],
)
def test_6_gate_report_id(stem, expected):
    assert gate_report_id(stem) == expected


# ---- 7 ----------------------------------------------------------------------------------------


def snapshot(base: Path) -> dict:
    return {
        str(path): (path.lstat().st_mtime_ns, path.lstat().st_size)
        for path in base.rglob("*")
    }


@pytest.mark.parametrize("kind", ["factory", "satellite"])
def test_7_next_writes_nothing(request, capsys, kind):
    world = request.getfixturevalue(kind)
    world.finished()
    empty_commit(world.records, f"promote\n\nPromoted-Build: {BUILD}")
    before = (snapshot(world.root), snapshot(world.records))
    assert main(world.argv("next", "--build", BUILD)) == 0
    assert "promoted" in capsys.readouterr().out
    assert (snapshot(world.root), snapshot(world.records)) == before


# ---- 8, 11, 27 --------------------------------------------------------------------------------


def test_8_next_takes_build(factory, capsys):
    factory.scaffold()
    assert main(factory.argv("next", "--build", BUILD)) == 0
    assert capsys.readouterr().out.splitlines()[0] == f"=== deltactl next — {BUILD}"


def test_8_next_defaults_to_the_sessions_project(factory, capsys):
    factory.scaffold()
    write(Path.cwd() / ".delta" / "session.json", json.dumps({"project": BUILD}))
    assert main(factory.argv("next")) == 0
    assert capsys.readouterr().out.splitlines()[0] == f"=== deltactl next — {BUILD}"


def test_27_with_no_build_and_an_empty_session_next_exits_2(factory, capsys):
    factory.scaffold()
    assert main(factory.argv("next")) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "error: no build — pass --build or run `deltactl plan` first" in captured.err


@pytest.mark.parametrize("name", ["a-file", "no-such-build"])
def test_11_next_refuses_a_name_with_no_build_directory(factory, capsys, name):
    factory.scaffold()
    write(factory.root / "data" / "a-file")
    assert main(factory.argv("next", "--build", name)) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert f"data/{name}" in captured.err
    assert f"Builds here: {BUILD}." in captured.err
    assert f"deltactl init {name}" in captured.err


# ---- 9 ----------------------------------------------------------------------------------------


def stub_run(monkeypatch, code):
    async def run_script(root, key, args, on_line):
        return code

    async def compose_up(target_dir, on_line):
        return 0

    monkeypatch.setattr(workflows, "preflight_flag", lambda root, key: "--build")
    monkeypatch.setattr(workflows, "run_script", run_script)
    monkeypatch.setattr(workflows, "compose_up", compose_up)


@pytest.mark.parametrize("code, owner", [(0, INTEGRATION), (2, ARCHITECT)])
def test_9_run_ends_with_the_report(factory, monkeypatch, capsys, code, owner):
    factory.built()
    if code == 2:
        factory.state(1, operator_review={"milestone": 1, "summary": "s"})
    stub_run(monkeypatch, code)
    assert main(factory.argv("run", "--build", BUILD, "--thread", "t")) == code
    assert workflows.NEXT_REPORT is next_report
    lines = capsys.readouterr().out.splitlines()
    report = next_report(factory.root, BUILD)
    assert lines[-len(report):] == report
    assert report[-2].startswith(f"Next — {owner}: ")


def test_9_run_prints_no_report_after_exit_1(factory, monkeypatch, capsys):
    factory.built()
    stub_run(monkeypatch, 1)
    assert main(factory.argv("run", "--build", BUILD, "--thread", "t")) == 1
    assert "deltactl next" not in capsys.readouterr().out


def test_9_plan_ends_with_the_report(factory, monkeypatch, capsys):
    commit_file(factory.root, "d.md", "directive\n")
    factory.scaffold()
    git(factory.project, "add", "-A")
    git(factory.project, "commit", "-m", "scaffold")

    async def run_script(root, key, args, on_line):
        write(factory.project / ".ai" / "milestones" / "MILESTONE_1.md")
        return 0

    monkeypatch.setattr(workflows, "preflight_flag", lambda root, key: "--build")
    monkeypatch.setattr(workflows, "run_script", run_script)
    assert main(factory.argv("plan", "--directive", "d.md", "--build", BUILD)) == 0
    out = capsys.readouterr().out
    report = next_report(factory.root, BUILD)
    assert out.splitlines()[-len(report):] == report
    assert report[0] == f"=== deltactl next — {BUILD}"
    assert "Next: deltactl run" not in out


# ---- 12 ---------------------------------------------------------------------------------------


def test_12_a_superseded_build_ends_its_cycle(factory):
    factory.scaffold().plan().close(extra="\nSuperseded-By: bld-8")
    cycle = factory.cycle()
    assert cycle.next.owner == OPERATOR and cycle.next.stage == "superseded"
    assert cycle.next.action == f"none: the cycle ended, {BUILD} was superseded by bld-8"
    assert cycle.next.command == "deltactl next --build bld-8"
    assert cycle.stages[-1].name == "superseded"
    assert "todo" not in [stage.status for stage in cycle.stages]
    assert factory.stage("gates", cycle).status == "skipped"


def test_12_a_superseded_by_on_another_builds_packet_does_not_apply(factory):
    factory.scaffold()
    empty_commit(factory.root, "close\n\nClose-Packet: other\nSuperseded-By: bld-8")
    assert factory.cycle().next.stage == "plan"


def test_12_a_commit_closing_two_builds_supersedes_each(factory):
    factory.scaffold()
    empty_commit(factory.root, f"close\n\nClose-Packet: other\nClose-Packet: {BUILD}\nSuperseded-By: bld-8")
    cycle = factory.cycle()
    assert cycle.next.command == "deltactl next --build bld-8"
    assert factory.stage("close packet", cycle).status == "done"


def test_12_a_later_close_without_superseded_by_leaves_it_superseded(factory):
    factory.scaffold().close(extra="\nSuperseded-By: bld-8").close()
    assert factory.cycle().next.command == "deltactl next --build bld-8"


# ---- 13 ---------------------------------------------------------------------------------------


def test_13a_a_satellite_build_walks_every_stage(satellite):
    sat, b = satellite.sat, BUILD
    session = f"deltactl session architect --build {b}"
    satellite.scaffold().plan()
    steps = [satellite.cycle().next]
    satellite.warnings().brief()
    steps.append(satellite.cycle().next)
    satellite.review()
    steps.append(satellite.cycle().next)
    satellite.state(1, operator_review={"milestone": 1, "summary": "s"})
    steps.append(satellite.cycle().next)
    satellite.state(2)
    gates = satellite.cycle().next
    steps.append(gates)
    satellite.gate()
    steps.append(satellite.cycle().next)
    satellite.anchors()
    steps.append(satellite.cycle().next)
    satellite.build_review()
    steps.append(satellite.cycle().next)
    satellite.close()
    closed = satellite.cycle().next
    steps.append(closed)

    assert [(step.owner, step.command) for step in steps] == [
        (PROJECT_ARCHITECT, session),
        (REVIEWER, f"deltactl session reviewer --plan {b}"),
        (PROJECT_ARCHITECT, session),
        (PROJECT_ARCHITECT, session),
        (PROJECT_ARCHITECT, session),
        (PROJECT_ARCHITECT, session),
        (REVIEWER, f"deltactl session reviewer --build {b}"),
        (PROJECT_ARCHITECT, session),
        (PROJECT_ARCHITECT, f"deltactl promote satellite --build {b} --repo {sat} --dry-run"),
    ]
    assert gates.action == (
        "the §7.2 gate span on the host (preflight, each directive's gate scripts through "
        f"`deltactl gate run`, cleanup), one report per directive at {sat}/.ai/reports/GATE_<directive>_{b}.md"
    )
    assert closed.stage == "closed"
    assert closed.action == (
        f"the cycle is closed: promote the build into the satellite {sat} "
        "(its dry run, then without --dry-run), or plan the next build"
    )


@pytest.mark.parametrize("by", ["hand-edit", "record"], ids=["13b", "13c"])
def test_13bc_without_the_brief_the_plan_review_stays_the_project_architects(satellite, by):
    satellite.scaffold().plan()
    satellite.hand_edit(BEFORE) if by == "hand-edit" else satellite.warnings()
    step = satellite.cycle().next
    assert (step.owner, step.stage) == (PROJECT_ARCHITECT, "plan review")
    assert f"REVIEW_BRIEF_{BUILD}.md" in step.action


def test_13d_with_the_brief_the_reviewer_reads_it_and_writes_in_the_satellite(satellite):
    satellite.scaffold().plan().warnings().brief()
    step = satellite.cycle().next
    assert (step.owner, step.command) == (REVIEWER, f"deltactl session reviewer --plan {BUILD}")
    assert f"{satellite.sat}/.ai/reports/REVIEW_BRIEF_{BUILD}.md" in step.action
    assert f"{satellite.sat}/.ai/reports/AR_MODE1_PREREVIEW_{BUILD}.md" in step.action
    assert f"{satellite.root}/.ai" not in step.action


def test_13e_the_build_review_names_the_brief_and_its_report(satellite):
    satellite.built().gate().anchors()
    step = satellite.cycle().next
    assert step.command == f"deltactl session reviewer --build {BUILD}"
    assert f"{satellite.sat}/.ai/reports/REVIEW_BRIEF_{BUILD}.md" in step.action
    assert f"{satellite.sat}/.ai/reports/AR_MODE2_BUILDREVIEW_{BUILD}.md" in step.action


def test_13f_a_plan_review_at_the_framework_root_does_not_count(satellite):
    satellite.scaffold().plan().warnings().brief().review(root=satellite.root)
    assert satellite.stage("plan review").status == "todo"
    satellite.review()
    assert satellite.stage("plan review").status == "done"


def test_13g_a_build_review_at_the_framework_root_does_not_count(satellite):
    satellite.built().build_review(root=satellite.root)
    assert satellite.stage("build review").status == "todo"
    satellite.build_review()
    assert satellite.stage("build review").status == "done"


def test_13h_an_anchors_record_at_the_framework_root_does_not_count(satellite):
    satellite.built(("Alpha", "Beta")).anchors("Alpha").anchors("Beta", root=satellite.root)
    assert satellite.stage("givens").status == "todo"
    satellite.anchors("Beta")
    assert satellite.stage("givens").status == "done"


def test_13i_a_close_packet_at_the_framework_root_does_not_count(satellite):
    satellite.built().close(root=satellite.root)
    assert satellite.stage("close packet").status == "todo"
    satellite.close()
    assert satellite.stage("close packet").status == "done"


def test_13j_only_the_recorded_satellites_records_move_the_plan_review(satellite, tmp_path):
    other = init_repo(tmp_path / "other-sat")
    satellite.warnings(root=other)
    write(other / ".ai" / "reports" / f"REVIEW_BRIEF_{BUILD}.md")
    satellite.scaffold().plan()
    assert satellite.cycle().next.owner == PROJECT_ARCHITECT
    satellite.warnings().brief()
    assert satellite.cycle().next.owner == REVIEWER


def test_13k_a_replicated_project_architect_persona_makes_no_satellite(factory):
    factory.compose = False
    factory.scaffold().plan()
    write(factory.project / "blueprints" / "personas" / "PROJECT_ARCHITECT.md")
    assert satellite_root(factory.project) is None
    assert factory.cycle().next.owner == ARCHITECT


def test_13l_the_record_wins_over_a_compose_file(satellite):
    satellite.scaffold().plan()
    write(satellite.project / "docker-compose.yml", "services: {}\n")
    assert satellite.cycle().next.owner == PROJECT_ARCHITECT


@pytest.mark.parametrize(
    "compose, owner", [(False, PROJECT_ARCHITECT), (True, ARCHITECT)], ids=["13m", "13n"]
)
def test_13mn_the_legacy_persona_without_a_record(tmp_path, monkeypatch, compose, owner):
    world = World(tmp_path, monkeypatch, compose=compose)
    console = tmp_path / "console"
    monkeypatch.setitem(satellite_root.__globals__, "console_root", lambda: console)
    world.scaffold().plan()
    write(world.project / "blueprints" / "personas" / "CONSOLE_ARCHITECT.md")
    assert satellite_root(world.project) == (None if compose else console)
    assert world.cycle().next.owner == owner


def test_13o_the_givens_are_the_planned_directives_records_and_the_brief(satellite):
    sat = satellite.sat
    satellite.built(("Alpha", "Beta"))
    write(sat / ".ai" / "_directives" / "Unplanned.golden.md")
    satellite.anchors("Alpha").anchors("Beta")
    assert satellite.stage("givens").status == "done"

    record_path(sat, BUILD, "Beta").unlink()
    satellite.gate("Alpha").gate("Beta")
    cycle = satellite.cycle()
    assert satellite.stage("givens", cycle).evidence == "1 missing"
    line = (
        f"anchors for Beta (deltactl eval anchors --directive Beta --build {BUILD} "
        f"--directives-dir {sat}/.ai/_directives)"
    )
    assert cycle.next.action == f"write the build review's givens: {line}"

    satellite.anchors("Beta")
    (sat / ".ai" / "reports" / f"REVIEW_BRIEF_{BUILD}.md").unlink()
    assert satellite.cycle().next.action == (
        "write the build review's givens: "
        f"{sat}/.ai/reports/REVIEW_BRIEF_{BUILD}.md (the Project Architect's review brief)"
    )


def test_13p_a_blank_record_is_no_record(factory):
    factory.scaffold().plan()
    write(factory.project / ".ai" / "source_root", "  \n")
    assert satellite_root(factory.project) is None
    assert factory.cycle().next.owner == ARCHITECT


# ---- 14 ---------------------------------------------------------------------------------------


def test_14_the_scripts_report_is_the_one_the_gate_stage_reads(factory):
    script = GateScript(path=Path("scripts/verify_sd03a_alpha.py"), num=3, suffix="a")
    factory.built(("SD_03a_Alpha",))
    write(factory.project / ".ai" / "reports" / script.report_name, report_text())
    assert script.report_name == f"GATE_{gate_report_id('SD_03a_Alpha')}_OPERATOR_PASS.md"
    assert factory.stage("gates").evidence == "SD03a PASS"
    assert factory.stage("gates").status == "done"


# ---- 15 ---------------------------------------------------------------------------------------


def test_15a_the_warnings_record_alone_moves_the_plan_review_to_the_reviewer(factory):
    factory.scaffold().plan().warnings(name=f"{BUILD}0")
    assert factory.cycle().next.owner == ARCHITECT
    factory.warnings()
    cycle = factory.cycle()
    assert cycle.next.owner == REVIEWER
    assert "edited" not in cycle.next.action
    assert f"PLAN_WARNINGS_{BUILD}.md" in factory.stage("plan review", cycle).evidence


def test_15b_a_satellite_reads_its_own_warnings_record(satellite):
    satellite.scaffold().plan().brief().warnings(root=satellite.root)
    assert satellite.cycle().next.owner == PROJECT_ARCHITECT
    satellite.warnings()
    assert satellite.cycle().next.owner == REVIEWER


# ---- 16, 24 -----------------------------------------------------------------------------------


def test_16_with_no_planned_stem_the_gates_stage_is_not_done(factory):
    factory.built(())
    cycle = factory.cycle()
    assert (factory.stage("gates", cycle).status, factory.stage("gates", cycle).evidence) == (
        "todo",
        "no directives",
    )
    assert (cycle.next.stage, cycle.next.action) == ("gates", GATE_ACTION)


def test_24_a_rerun_stem_does_not_stand_in_for_a_planned_one(factory):
    factory.built(()).scope('{"gates_rerun": ["SD_01_alpha"]}').gate()
    cycle = factory.cycle()
    assert factory.stage("gates", cycle).evidence == "no directives"
    assert factory.stage("gates", cycle).status == "todo"
    assert cycle.next.stage == "gates"


# ---- 17 ---------------------------------------------------------------------------------------

SCRIPTED = ("S1", "`check`", "not run", "OPERATOR")
HAND = ("S2", "`deltactl reap --yes (the Operator, by hand); deltactl reap`", "not run", "OPERATOR")
HAND_B = ("S3", "`reset-host` (the Operator, by hand)", "not run", "OPERATOR")


def two_stems(satellite):
    return satellite.built(("Alpha", "Beta")).gate("Alpha").gate("Beta")


def gate_step_is_pa(satellite):
    step = satellite.cycle().next
    assert (step.owner, step.stage) == (PROJECT_ARCHITECT, "gates")
    assert step.command == f"deltactl session architect --build {BUILD}"


def test_17a_a_pending_operator_row_is_the_operators_step(satellite):
    two_stems(satellite).gate("Alpha", rows=[SCRIPTED])
    cycle = satellite.cycle()
    gates = satellite.stage("gates", cycle)
    assert (gates.status, gates.evidence) == ("todo", "Alpha PASS (1 Operator step(s) pending) · Beta PASS")
    assert cycle.next.owner == OPERATOR
    assert cycle.next.command == f"DELTA_GATE_OPERATOR=1 deltactl gate run --build {BUILD} --directive Alpha"
    assert cycle.next.action == (
        "the gate span's 1 pending Operator step(s) (Alpha 1): approve them as one block and run "
        "them, then the Project Architect records each in its report; or decline each with a reason "
        "in its report"
    )


@pytest.mark.parametrize(
    "reason, status",
    [("", "todo"), ("-", "todo"), ("—", "todo"), ("no budget", "done")],
    ids=["17b", "17b-dash", "17b-em-dash", "17c"],
)
def test_17bc_a_declined_row_needs_a_reason(satellite, reason, status):
    satellite.built().gate(rows=[("S1", "`check`", reason, "DECLINED")])
    assert satellite.stage("gates").status == status


def test_17d_another_stems_fail_keeps_the_step_the_project_architects(satellite):
    two_stems(satellite).gate("Alpha", rows=[SCRIPTED]).gate("Beta", result="FAIL")
    gate_step_is_pa(satellite)


def test_17e_an_accepted_fail_lets_the_stage_be_done(satellite):
    satellite.built().gate(result="FAIL", accepted="fixed at promotion")
    gates = satellite.stage("gates")
    assert (gates.status, gates.evidence) == ("done", f"{STEM} FAIL (accepted)")


@pytest.mark.parametrize("reason", ["", "-", "—"])
def test_17f_an_empty_reason_accepts_nothing(satellite, reason):
    satellite.built().gate(result="FAIL", accepted=reason)
    assert satellite.stage("gates").evidence == f"{STEM} FAIL"
    gate_step_is_pa(satellite)


def test_17g_an_accepted_fail_still_waits_on_a_pending_operator_step(satellite):
    two_stems(satellite).gate("Alpha", result="FAIL", accepted="variance").gate("Beta", rows=[SCRIPTED])
    step = satellite.cycle().next
    assert step.owner == OPERATOR and step.command.endswith("--directive Beta")


def test_17h_an_acceptance_on_a_report_with_no_result_accepts_nothing(satellite):
    satellite.built().gate(result=None, accepted="variance")
    assert satellite.stage("gates").status == "todo"
    gate_step_is_pa(satellite)


def test_17i_a_hand_run_row_names_its_own_command(satellite):
    satellite.built().gate(rows=[HAND])
    cycle = satellite.cycle()
    assert satellite.stage("gates", cycle).evidence == f"{STEM} PASS (1 Operator step(s) pending)"
    assert (cycle.next.owner, cycle.next.command) == (OPERATOR, "deltactl reap --yes")
    assert cycle.next.action == (
        f"the gate span's 1 pending Operator step(s) run by hand ({STEM} 1): run each, then the "
        "Project Architect records each in its report; or decline each with a reason in its report"
    )
    assert "DELTA_GATE_OPERATOR" not in cycle.next.command


def test_17j_scripted_rows_are_rerun_first_then_the_hand_run_ones(satellite):
    two_stems(satellite).gate("Alpha", rows=[SCRIPTED, HAND]).gate("Beta", rows=[HAND_B])
    step = satellite.cycle().next
    assert step.command == f"DELTA_GATE_OPERATOR=1 deltactl gate run --build {BUILD} --directive Alpha"
    assert "the gate span's 1 pending Operator step(s) (Alpha 1):" in step.action
    satellite.gate("Alpha", rows=[HAND])
    step = satellite.cycle().next
    assert step.command == "deltactl reap --yes; reset-host"
    assert "step(s) run by hand (Alpha 1, Beta 1):" in step.action


def test_17k_the_rerun_names_every_stem_joined_by_a_space(satellite):
    satellite.built(("A", "B")).gate("A", rows=[SCRIPTED]).gate("B", rows=[SCRIPTED])
    assert satellite.cycle().next.command == (
        f"DELTA_GATE_OPERATOR=1 deltactl gate run --build {BUILD} --directive A B"
    )


def test_17_an_escaped_pipe_is_not_a_cell_boundary():
    report = report_text(rows=[(r"S \| 1", r"`a \| b` (the Operator, by hand)", "not run", "OPERATOR")])
    assert pending_operator_steps(report) == ["S | 1"]
    assert hand_run_commands(report) == ["a | b"]


# ---- 18, 19, 20, 23 ---------------------------------------------------------------------------


def test_18_a_scoped_build_runs_the_changed_gate_again(satellite):
    satellite.built(("Alpha",)).gate("Alpha").scope('{"gates_rerun": ["Beta"]}')
    cycle = satellite.cycle()
    gates = satellite.stage("gates", cycle)
    assert (gates.status, gates.evidence) == ("todo", "Alpha PASS · Beta missing (rerun: §7.2 changed)")
    assert (cycle.next.owner, cycle.next.stage) == (PROJECT_ARCHITECT, "gates")
    satellite.gate("Beta")
    gates = satellite.stage("gates")
    assert (gates.status, gates.evidence) == ("done", "Alpha PASS · Beta PASS (rerun: §7.2 changed)")


def test_18_a_planned_stem_listed_for_rerun_is_gated_once(satellite):
    satellite.built(("Alpha",)).gate("Alpha").scope('{"gates_rerun": ["Alpha"]}')
    assert satellite.stage("gates").evidence == "Alpha PASS"


@pytest.mark.parametrize("text", [None, '{"gates_rerun": [], "changed": ["X"]}'])
def test_19_no_rerun_entry_leaves_the_gates_as_they_were(factory, text):
    factory.built().gate()
    if text is not None:
        factory.scope(text)
    gates = factory.stage("gates")
    assert (gates.status, gates.evidence) == ("done", "SD01 PASS")


@pytest.mark.parametrize(
    "content, why",
    [
        (b"\xff\xfe\x00", "unreadable"),
        ("{", "not JSON"),
        ("[]", "not an object"),
        ("{}", "no gates_rerun list"),
        ('{"gates_rerun": "X"}', "no gates_rerun list"),
        ('{"gates_rerun": [""]}', "a gates_rerun entry is not a stem"),
        ('{"gates_rerun": [3]}', "a gates_rerun entry is not a stem"),
    ],
)
def test_20_an_ill_formed_scope_file_keeps_the_gates_open(factory, capsys, content, why):
    factory.built().gate().scope(content)
    assert main(factory.argv("next", "--build", BUILD)) == 0
    assert f"  [todo] gates  .ai/SCOPE.json ill-formed: {why}" in capsys.readouterr().out.splitlines()


def test_23_a_factory_builds_rerun_gate(factory):
    factory.built(("SD_01_x",)).gate("SD_01_x").scope('{"gates_rerun": ["SD_02_y"]}')
    cycle = factory.cycle()
    gates = factory.stage("gates", cycle)
    assert (gates.status, gates.evidence) == ("todo", "SD01 PASS · SD02 missing (rerun: §7.2 changed)")
    assert (cycle.next.owner, cycle.next.action) == (INTEGRATION, GATE_ACTION)
    factory.gate("SD_02_y")
    gates = factory.stage("gates")
    assert (gates.status, gates.evidence) == ("done", "SD01 PASS · SD02 PASS (rerun: §7.2 changed)")


# ---- 21 ---------------------------------------------------------------------------------------


def promote(world, build=BUILD) -> str:
    return empty_commit(world.records, f"promote\n\nPromoted-Build: {build}")


def release(repo: Path, promotion: str, tag="v1.0.0") -> str:
    git(repo, "checkout", "-b", "release")
    sha = empty_commit(repo, f"release\n\nPromotion-Commit: {promotion}")
    if tag:
        git(repo, "tag", tag)
    git(repo, "checkout", "main")
    return sha


def released(world) -> tuple[str, str]:
    world.finished()
    promotion = promote(world)
    return promotion, release(world.sat, promotion)


def manifest(repo: Path, extra="") -> None:
    write(repo / "hard-assets.toml", f'[satellite]\nthreshold = "none open"\n{extra}')


def remote_ref(repo: Path, ref: str, sha: str, remote="public") -> None:
    if remote not in git(repo, "remote").stdout.split():
        git(repo, "remote", "add", remote, "/nonexistent-remote-x")
    git(repo, "update-ref", ref, sha)


def test_21a_a_promoted_build_asks_for_the_release_dry_run(satellite):
    satellite.finished()
    sha = promote(satellite)
    cycle = satellite.cycle()
    last = cycle.stages[-1]
    assert (last.name, last.status, last.evidence) == (
        "promoted",
        "done",
        f"Promoted-Build: {BUILD} ({sha[:12]})",
    )
    assert (cycle.next.owner, cycle.next.stage) == (PROJECT_ARCHITECT, "promoted")
    assert cycle.next.action == (
        f"{BUILD} is promoted ({sha[:12]}): the repository's own check on the promoted tree, then "
        "release it (its dry run first), or plan the next build"
    )
    assert cycle.next.command == f"deltactl promote release --tag <tag> --repo {satellite.sat} --dry-run"


def test_21b_another_builds_promotion_does_not_promote(satellite):
    satellite.finished()
    promote(satellite, f"{BUILD}0")
    cycle = satellite.cycle()
    assert cycle.next.stage == "closed"
    assert cycle.stages[-1].name == "close packet"


def test_21c_a_release_on_another_branch_asks_for_the_publish_dry_run(satellite):
    _, sha = released(satellite)
    cycle = satellite.cycle()
    assert (cycle.stages[-1].name, cycle.stages[-1].evidence) == ("released", f"{sha[:12]} v1.0.0")
    assert (cycle.next.owner, cycle.next.stage) == (OPERATOR, "released")
    assert cycle.next.command == (
        f"deltactl promote publish --tag v1.0.0 --remote <release remote> --repo {satellite.sat} --dry-run"
    )
    assert cycle.next.action == (
        f"{BUILD} is released ({sha[:12]}): publish it to the release remote (its dry run first), "
        "or plan the next build (a publish made from another clone shows here after `git fetch`)"
    )


def test_21d_an_untagged_release(satellite):
    satellite.finished()
    sha = release(satellite.sat, promote(satellite), tag=None)
    cycle = satellite.cycle()
    assert cycle.stages[-1].evidence == f"{sha[:12]} untagged"
    assert "--tag <tag>" in cycle.next.command


def test_21e_a_release_of_another_promotion_does_not_count(satellite):
    satellite.finished()
    promote(satellite)
    release(satellite.sat, "0" * 40)
    assert satellite.cycle().next.stage == "promoted"


def test_21f_a_factory_promotion_in_place_asks_the_architect_to_release(factory):
    factory.finished()
    promote(factory)
    step = factory.cycle().next
    assert step.owner == ARCHITECT
    assert step.command == f"deltactl promote release --tag <tag> --repo {factory.root} --dry-run"


def test_21g_a_root_that_promotes_in_place_closes_with_promote_framework(factory):
    empty_commit(factory.root, "earlier\n\nPromoted-Build: dl-1")
    factory.finished()
    step = factory.cycle().next
    assert (step.owner, step.stage) == (OPERATOR, "closed")
    assert step.command == f"deltactl promote framework --build {BUILD} --dry-run"
    assert step.action == (
        f"the cycle is closed: promote the build into the framework repository {factory.root} "
        "(its dry run, then without --dry-run), or plan the next build"
    )


def test_21h_a_promotion_off_the_first_parent_line_does_not_count(factory):
    factory.finished()
    git(factory.root, "checkout", "-b", "side")
    empty_commit(factory.root, "earlier\n\nPromoted-Build: dl-1")
    git(factory.root, "checkout", "main")
    empty_commit(factory.root, "on main")
    git(factory.root, "merge", "--no-ff", "-m", "merge side", "side")
    assert factory.cycle().next.command == (
        f"deltactl promote build --from data/{BUILD} --to <new framework root>"
    )


def test_21i_a_remotes_published_branch_at_the_release_completes_the_cycle(satellite):
    _, sha = released(satellite)
    manifest(satellite.sat)
    remote_ref(satellite.sat, "refs/remotes/public/release", sha)
    cycle = satellite.cycle()
    ref = "refs/remotes/public/release"
    last = cycle.stages[-1]
    assert (last.name, last.status, last.evidence) == ("published", "done", f"{ref} ({sha[:12]})")
    assert (cycle.next.owner, cycle.next.stage, cycle.next.command) == (OPERATOR, "published", None)
    assert cycle.next.action == f"{BUILD} is published ({ref}): the cycle is complete, plan the next build"
    assert render(cycle)[-1].startswith("Next — Operator: ")


def test_21j_a_published_branch_past_the_release_is_published(satellite):
    _, sha = released(satellite)
    git(satellite.sat, "checkout", "release")
    later = empty_commit(satellite.sat, "docs")
    git(satellite.sat, "checkout", "main")
    manifest(satellite.sat)
    remote_ref(satellite.sat, "refs/remotes/public/release", later)
    last = satellite.cycle().stages[-1]
    assert (last.name, last.evidence) == ("published", f"refs/remotes/public/release ({later[:12]})")
    assert sha != later


def test_21k_no_other_ref_reads_published(satellite):
    promotion, sha = released(satellite)
    manifest(satellite.sat)
    remote_ref(satellite.sat, "refs/remotes/public/release", promotion)
    remote_ref(satellite.sat, "refs/remotes/public/main", sha)
    git(satellite.sat, "update-ref", "refs/remotes/stray/release", sha)
    cycle = satellite.cycle()
    assert cycle.stages[-1].name == "released"
    assert cycle.next.command.startswith("deltactl promote publish")


def test_21l_the_manifests_published_branch_is_the_one_read(satellite):
    _, sha = released(satellite)
    manifest(satellite.sat, 'published_branch = "main"\n')
    remote_ref(satellite.sat, "refs/remotes/public/release", sha)
    assert satellite.cycle().stages[-1].name == "released"
    remote_ref(satellite.sat, "refs/remotes/public/main", sha)
    assert satellite.cycle().stages[-1].name == "published"


@pytest.mark.parametrize("text", [None, "[satellite\n", "[satellite]\n"], ids=["none", "not-toml", "no-threshold"])
def test_21m_without_a_readable_manifest_the_build_stays_released(satellite, text):
    _, sha = released(satellite)
    if text is not None:
        write(satellite.sat / "hard-assets.toml", text)
    remote_ref(satellite.sat, "refs/remotes/public/release", sha)
    assert satellite.cycle().stages[-1].name == "released"


# ---- 22, 25, 26 -------------------------------------------------------------------------------


def test_22_render_names_the_operator(factory):
    factory.project.mkdir(parents=True)
    lines = render(factory.cycle())
    index = next(i for i, line in enumerate(lines) if line.startswith("Next — "))
    assert lines[index].startswith("Next — Operator: ")
    assert lines[index + 1] == f"  deltactl init {BUILD}"


@pytest.mark.parametrize(
    "result, reason, status, evidence",
    [
        ("FAIL", "variance", "done", "SD01 FAIL (accepted)"),
        ("FAIL", "-", "todo", "SD01 FAIL"),
        (None, "variance", "todo", "SD01 UNREADABLE"),
    ],
)
def test_25_a_factory_builds_accepted_fail(factory, result, reason, status, evidence):
    factory.built(("SD_01_x",)).gate("SD_01_x", result=result, accepted=reason)
    cycle = factory.cycle()
    gates = factory.stage("gates", cycle)
    assert (gates.status, gates.evidence) == (status, evidence)
    if status == "todo":
        assert (cycle.next.owner, cycle.next.stage) == (INTEGRATION, "gates")


def test_26_build_names_lists_only_directories_holding_git(factory, tmp_path):
    factory.scaffold()
    (factory.root / "data" / "nogit").mkdir()
    write(factory.root / "data" / "afile")
    assert build_names(factory.root) == [BUILD]
    assert build_names(tmp_path / "bare-root") == []


def test_missing_review_givens_reads_every_golden_of_the_root(factory):
    write(factory.root / ".ai" / "_directives" / "Other.golden.md")
    missing = missing_review_givens(factory.root, BUILD)
    assert missing[-1] == f"anchors for Other (deltactl eval anchors --directive Other --build {BUILD})"
    assert len(missing) == 2


def test_a_commit_in_an_enclosing_repository_is_not_read(tmp_path):
    outer = init_repo(tmp_path / "outer")
    commit_file(outer, "f", "x", f"close\n\nClose-Packet: {BUILD}")
    inner = outer / "plain-root"
    write(inner / "data" / BUILD / "keep")
    stage = next(s for s in build_cycle(inner, BUILD).stages if s.name == "close packet")
    assert stage.status == "todo"
