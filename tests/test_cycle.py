"""The build cycle and `deltactl next`: DeltaConsoleCycle §4.1 cases 1-33.

Every repository is synthetic and local. No test reaches a clipboard tool.
"""

import io
import json
import os
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from delta_console import cycle, workflows
from delta_console.build_records import console_root, satellite_root
from delta_console.cli import main
from delta_console.gate import GateScript
from delta_console.promote_build import PROMOTED_BUILD_TRAILER
from delta_console.satellite import PROMOTION_COMMIT_TRAILER
from tests.gitrepo import commit_file, git, init_repo

_REAL_COPY = cycle.copy_to_clipboard
_THREAD = "0a1b2c3d-0a1b-2c3d-4e5f-0a1b2c3d4e5f"
_LONG_AGO = datetime(2020, 1, 1, tzinfo=timezone.utc).timestamp()


def _refuse(*args, **kwargs):
    raise AssertionError(f"a clipboard tool was reached: {args}")


@pytest.fixture(autouse=True)
def _isolation(tmp_path, monkeypatch):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setattr(workflows, "NEXT_REPORT", None)
    monkeypatch.setattr(cycle, "copy_to_clipboard", _refuse)


def _table(*rows):
    lines = ["| step | command | reason | result |", "|---|---|---|---|"]
    lines += [f"| {step} | {command} | {reason} | {result} |" for step, command, reason, result in rows]
    return "\n".join(lines) + "\n"


def _scripted(step, result="OPERATOR", reason=""):
    return (step, f"`run {step}`", reason, result)


def _by_hand(step, command):
    return (step, f"`{command} (the Operator, by hand); {command} --dry`", "", "OPERATOR")


class World:
    """A framework root, one build under it and, for a satellite build, its satellite."""

    def __init__(self, tmp_path, *, satellite=False, build="b1", repo=True):
        self.build = build
        self.root = init_repo(tmp_path / "root")
        commit_file(self.root, ".gitignore", "data/\n")
        self.project = self.root / "data" / build
        self.project.mkdir(parents=True)
        if repo:
            init_repo(self.project)
        self.sat = None
        if satellite:
            self.sat = init_repo(tmp_path / "sat")
            self.put(self.project / ".ai" / "source_root", f"{self.sat}\n")

    @property
    def records(self):
        return self.sat or self.root

    @property
    def reports(self):
        return self.records / ".ai" / "reports"

    @property
    def architect(self):
        return "Project Architect" if self.sat else "Framework Architect"

    @property
    def session(self):
        return f"deltactl session architect --build {self.build}"

    def put(self, path, text="x\n"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def commit(self, repo, message="records"):
        git(repo, "add", "-A")
        git(repo, "commit", "--allow-empty", "-m", message)
        return git(repo, "rev-parse", "HEAD").stdout.strip()

    def plan(self, *stems, milestones=1):
        stems = stems or ("SD_01_x",)
        directory = self.project / ".ai" / "milestones"
        for number in range(1, milestones + 1):
            self.put(directory / f"MILESTONE_{number}.md")
        for stem in stems:
            self.put(directory / f"MILESTONE_PLAN_{stem}.md")
            self.commit(self.project, f"plan: {stem}")

    def hand_edit(self):
        self.commit(self.project, "plan: review rows")

    def review(self, prefix="AR_MODE1_PREREVIEW"):
        return self.put(self.reports / f"{prefix}_{self.build}.md")

    def state(self, last=1, **extra):
        self.put(
            self.project / ".ai" / "foreman_state.json",
            json.dumps({"last_processed_milestone": last, **extra}),
        )

    def report_path(self, stem="SD_01_x"):
        if self.sat:
            return self.reports / f"GATE_{stem}_{self.build}.md"
        name = f"GATE_{cycle.gate_report_id(stem)}_OPERATOR_PASS.md"
        return self.project / ".ai" / "reports" / name

    def report(self, stem="SD_01_x", result="PASS", *, accepted=None, rows=()):
        text = "# gate\n"
        if result is not None:
            text += f"**Overall Result:** {result}\n"
        if accepted is not None:
            text += f"**Accepted by the Operator:** {accepted}\n"
        if rows:
            text += _table(*rows)
        return self.put(self.report_path(stem), text)

    def golden(self, stem):
        return self.put(self.records / ".ai" / "_directives" / f"{stem}.golden.md")

    def anchors(self, stem, repo=None):
        repo = repo or self.records
        return self.put(repo / ".ai" / "reports" / "anchors" / self.build / f"{stem}.json", "{}\n")

    def brief(self):
        return self.put(self.reports / f"REVIEW_BRIEF_{self.build}.md")

    def warnings(self, repo=None, build=None):
        repo = repo or self.records
        return self.put(repo / ".ai" / "reports" / f"PLAN_WARNINGS_{build or self.build}.md")

    def givens(self, *stems):
        if self.sat:
            self.brief()
        else:
            self.put(cycle.preconditions_path(self.root, self.build))
        for stem in stems or ("SD_01_x",):
            self.golden(stem)
            self.anchors(stem)
        self.commit(self.records)

    def close(self, *, extra=""):
        return self.commit(self.records, f"close\n\nClose-Packet: {self.build}\n{extra}")

    def built(self, *stems):
        """Planned and built to the last milestone."""
        self.plan(*stems)
        self.state()

    def closed(self):
        self.built()
        self.review()
        self.report()
        self.givens()
        self.review("AR_MODE2_BUILDREVIEW")
        self.close()

    def cycle(self):
        return cycle.build_cycle(self.root, self.build)

    def next(self):
        return self.cycle().next

    def stage(self, name):
        return next(stage for stage in self.cycle().stages if stage.name == name)


def _expect(step, stage, owner, command):
    assert (step.stage, step.owner, step.command) == (stage, owner, command), step


# --- 1, 10: the walk -------------------------------------------------------------------------------


def test_01_and_10_a_factory_build_walks_every_stage(tmp_path):
    world = World(tmp_path, repo=False)
    b, fa, session = world.build, "Framework Architect", world.session
    reports = world.root / ".ai" / "reports"
    run = f"deltactl run --build {b}"

    _expect(world.next(), "scaffold", "Operator", f"deltactl init {b}")
    init_repo(world.project)
    _expect(
        world.next(), "plan", "Operator", f"deltactl plan --directive <directive> ... --build {b}"
    )

    world.plan("SD_01_x", milestones=2)
    step = world.next()
    _expect(step, "plan review", fa, session)
    assert f"PLAN_WARNINGS_{b}.md" in step.action

    world.hand_edit()
    step = world.next()
    _expect(step, "plan review", "Adversarial Reviewer", f"deltactl session reviewer --plan {b}")
    assert "of the edited plan" in step.action

    review = world.review()
    step = world.next()
    _expect(step, "plan review", fa, session)
    assert step.action == (
        f"disposition the Mode-1 review's findings (AR_MODE1_PREREVIEW_{b}.md); the run is then "
        f"the Operator's (`{run}`)"
    )
    assert world.stage("plan review").status == "done"

    os.utime(review, (_LONG_AGO, _LONG_AGO))
    _expect(world.next(), "build", "Operator", run)

    world.state(0, operator_review={"milestone": 1, "summary": "look here"})
    step = world.next()
    _expect(step, "build", fa, session)
    assert step.action == (
        "disposition the operator-review pause at milestone 1: look here — resuming is then the "
        f"Operator's (`{run}`)"
    )

    world.state(1)
    _expect(world.next(), "build", "Operator", run)

    world.state(2)
    step = world.next()
    _expect(step, "gates", "Integration Engineer", f"deltactl session integration --build {b}")
    assert step.action == "the §7.2 gate span (preflight, every directive's gate, cleanup)"

    world.report(result="FAIL")
    _expect(world.next(), "gates", fa, session)
    assert world.stage("gates").evidence == "SD01 FAIL"

    world.report()
    world.golden("SD_01_x")
    preconditions = f"{reports}/PRECONDITIONS_{b}.md"
    step = world.next()
    _expect(step, "givens", fa, session)
    assert step.action == (
        f"write the givens the build review needs: {preconditions} (the Framework Architect's "
        "precondition record); anchors for SD_01_x (deltactl eval anchors --directive SD_01_x "
        f"--build {b})"
    )

    world.givens()
    _expect(
        world.next(), "build review", "Adversarial Reviewer", f"deltactl session reviewer --build {b}"
    )
    world.review("AR_MODE2_BUILDREVIEW")
    _expect(world.next(), "close packet", fa, session)

    world.close()
    result = world.cycle()
    assert [stage.status for stage in result.stages] == ["done"] * 8
    _expect(
        result.next,
        "closed",
        "Operator",
        f"deltactl promote build --from data/{b} --to <new framework root>",
    )
    assert result.next.action == (
        "the cycle is closed: promote the build into a new framework root, or plan the next build"
    )


# --- 2-9, 11 ---------------------------------------------------------------------------------------


def test_02_a_plan_review_not_run_before_the_build_is_skipped(tmp_path):
    world = World(tmp_path)
    world.built()
    assert world.stage("plan review").status == "skipped"
    assert world.next().stage == "gates"

    world.report()
    world.givens()
    world.review("AR_MODE2_BUILDREVIEW")
    world.close()
    assert world.next().stage == "closed"


def test_02_a_plan_review_that_ran_reads_done(tmp_path):
    world = World(tmp_path)
    world.plan()
    world.review()
    assert world.stage("plan review").status == "done"
    assert world.next().stage == "plan review"

    world.close(extra="Superseded-By: b2")
    assert world.stage("plan review").status == "done"


@pytest.mark.parametrize(
    ("name", "started"),
    [
        ("claude_code_events.jsonl", False),
        ("notes.jsonl", False),
        (f"{_THREAD}.jsonl", True),
    ],
)
def test_03_only_a_thread_log_shows_a_build_started(tmp_path, name, started):
    world = World(tmp_path)
    world.plan()
    world.put(world.project / ".claude" / name)

    assert world.cycle().started is started
    assert world.stage("plan review").status == ("skipped" if started else "todo")


def test_04_review_reports_takes_a_later_round_and_not_a_longer_build(tmp_path):
    for name in ("AR_MODE1_PREREVIEW_b1_2.md", "AR_MODE1_PREREVIEW_b1.md",
                 "AR_MODE1_PREREVIEW_b10.md"):
        (tmp_path / name).write_text("x")

    found = cycle.review_reports(tmp_path, "AR_MODE1_PREREVIEW", "b1")

    assert [path.name for path in found] == [
        "AR_MODE1_PREREVIEW_b1.md",
        "AR_MODE1_PREREVIEW_b1_2.md",
    ]


def test_05_the_close_packet_trailer_matches_exactly(tmp_path):
    world = World(tmp_path)
    world.commit(world.root, "close\n\nClose-Packet: b10")
    world.commit(world.root, "a message naming Close-Packet: b1 and no trailer\n\nend.")

    assert not cycle.close_packet_committed(world.root, "b1")
    assert world.stage("close packet").status == "todo"
    world.close()
    assert cycle.close_packet_committed(world.root, "b1")


def test_05_a_comma_in_one_close_packet_value_closes_neither_build(tmp_path):
    world = World(tmp_path)
    world.commit(world.root, "close\n\nClose-Packet: b1, b2")
    assert not cycle.close_packet_committed(world.root, "b1")
    assert not cycle.close_packet_committed(world.root, "b2")

    world.commit(world.root, "close\n\nClose-Packet: b0\nClose-Packet: b1")
    assert cycle.close_packet_committed(world.root, "b1")


def test_a_git_that_times_out_ends_next_and_never_a_finished_run(tmp_path, monkeypatch, capsys):
    world = World(tmp_path)
    world.built()

    def slow(repo, args, run):
        raise subprocess.TimeoutExpired(["git", *args], cycle._GIT_TIMEOUT_SECONDS)

    monkeypatch.setattr(cycle, "_git", slow)

    assert main(["--framework-root", str(world.root), "next", "--build", "b1"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "timed out after 10 seconds" in captured.err

    first, second = cycle.next_report(world.root, "b1")
    assert first.startswith("next step not read: ") and "timed out" in first
    assert second == "  deltactl next --build b1"


@pytest.mark.parametrize(
    ("stem", "report_id"),
    [("SD_03a_thing", "SD03a"), ("SD_01_thing", "SD01"), ("DeltaConsoleCore", "DeltaConsoleCore")],
)
def test_06_gate_report_id(stem, report_id):
    assert cycle.gate_report_id(stem) == report_id


def _files(root):
    return {
        str(path): (path.stat().st_mtime_ns, path.stat().st_size)
        for path in root.rglob("*")
        if path.is_file()
    }


def test_07_next_writes_nothing(tmp_path, capsys):
    world = World(tmp_path)
    world.closed()
    before = _files(world.root)

    assert main(["next", "--framework-root", str(world.root), "--build", "b1"]) == 0

    assert _files(world.root) == before
    assert capsys.readouterr().out.startswith("=== deltactl next — b1\n")


def test_08_next_defaults_to_the_session_build(tmp_path, capsys):
    world = World(tmp_path)
    world.put(Path(".delta") / "session.json", '{"project": "b1"}')

    assert main(["next", "--framework-root", str(world.root)]) == 0

    assert "=== deltactl next — b1" in capsys.readouterr().out


def test_27_and_08_no_build_and_no_session_exits_2(tmp_path, capsys):
    world = World(tmp_path)

    assert main(["next", "--framework-root", str(world.root)]) == 2

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "error: no build — pass --build or run `deltactl plan` first" in captured.err


def _fake_boundary(monkeypatch, run_script):
    async def compose_up(target, echo):
        raise AssertionError("no container in this test")

    monkeypatch.setattr(workflows, "compose_up", compose_up)
    monkeypatch.setattr(workflows, "preflight_flag", lambda root, key: "--build")
    monkeypatch.setattr(workflows, "run_script", run_script)
    monkeypatch.setattr(workflows, "NEXT_REPORT", cycle.next_report)


@pytest.mark.parametrize(
    ("code", "extra", "owner"),
    [
        (0, {}, "Integration Engineer"),
        (2, {"operator_review": {"milestone": 1, "summary": "s"}}, "Framework Architect"),
        (1, {}, None),
    ],
)
async def test_09_run_prints_the_report_after_exit_0_and_2(
    tmp_path, monkeypatch, capsys, code, extra, owner
):
    world = World(tmp_path)
    world.plan()

    async def run_script(root, key, args, on_line):
        world.state(1, **extra)
        return code

    _fake_boundary(monkeypatch, run_script)

    assert await workflows.cmd_run("b1", "t1", world.root) == code

    out = capsys.readouterr().out
    if owner is None:
        assert "deltactl next" not in out
    else:
        assert "=== deltactl next — b1" in out
        assert f"Next — {owner}: " in out


async def test_09_plan_ends_with_the_report(tmp_path, monkeypatch, capsys):
    root = tmp_path / "plain"
    project = init_repo(root / "data" / "b1")
    (root / "d.md").write_text("directive\n")

    async def run_script(at, key, args, on_line):
        (project / ".ai" / "milestones").mkdir(parents=True)
        (project / ".ai" / "milestones" / "MILESTONE_1.md").write_text("m\n")
        return 0

    _fake_boundary(monkeypatch, run_script)

    assert await workflows.cmd_plan(["d.md"], "b1", root) == 0

    out = capsys.readouterr().out
    assert "=== deltactl next — b1" in out
    assert "Next: deltactl run" not in out


@pytest.mark.parametrize("name", ["afile", "nothing"])
def test_11_a_name_with_no_directory_is_refused_naming_the_builds(tmp_path, capsys, name):
    world = World(tmp_path)
    world.put(world.root / "data" / "afile")

    assert main(["next", "--framework-root", str(world.root), "--build", name]) == 2

    captured = capsys.readouterr()
    assert captured.out == ""
    assert f"data/{name}" in captured.err
    assert "Builds here: b1." in captured.err
    assert f"deltactl init {name}" in captured.err


# --- 12: superseded --------------------------------------------------------------------------------


def test_12_a_superseding_commit_ends_the_cycle(tmp_path):
    world = World(tmp_path)
    world.plan()
    world.commit(world.root, "c\n\nClose-Packet: other\nClose-Packet: b1\nSuperseded-By: b2")

    result = world.cycle()

    _expect(result.next, "superseded", "Operator", "deltactl next --build b2")
    assert result.next.action == "none: the cycle ended, b1 was superseded by b2"
    assert result.stages[-1].name == "superseded"
    assert "todo" not in [stage.status for stage in result.stages]
    assert world.stage("build").status == "skipped"

    world.close()  # a later close of b1 with no successor leaves it superseded
    assert world.next().command == "deltactl next --build b2"


def test_12_another_builds_successor_does_not_apply(tmp_path):
    world = World(tmp_path)
    world.commit(world.root, "c\n\nClose-Packet: other\nSuperseded-By: b2")
    world.close()

    assert "superseded" not in [stage.name for stage in world.cycle().stages]


# --- 13: a satellite build -------------------------------------------------------------------------


def test_13a_b_d_e_a_satellite_build_walks_every_stage(tmp_path):
    world = World(tmp_path, satellite=True)
    b, pa, session = world.build, "Project Architect", world.session
    report = f"{world.reports}/AR_MODE1_PREREVIEW_{b}.md"
    brief = f"{world.reports}/REVIEW_BRIEF_{b}.md"
    run = f"deltactl run --build {b}"
    world.plan("Alpha", milestones=1)

    world.hand_edit()
    step = world.next()  # (b): dispositioned by a hand-edit, the brief absent
    _expect(step, "plan review", pa, session)
    assert brief in step.action

    world.brief()
    world.commit(world.sat)
    step = world.next()  # (d)
    _expect(step, "plan review", "Adversarial Reviewer", f"deltactl session reviewer --plan {b}")
    assert brief in step.action and report in step.action
    assert str(world.root / ".ai") not in step.action

    review = world.review()
    step = world.next()
    _expect(step, "plan review", pa, session)
    assert step.action == (
        f"disposition the Mode-1 review's findings ({report}); the run is then the Operator's "
        f"(`{run}`)"
    )

    os.utime(review, (_LONG_AGO, _LONG_AGO))
    world.state(0, operator_review={"milestone": 1, "summary": "s"})
    step = world.next()
    _expect(step, "build", pa, session)
    assert step.action == (
        f"disposition the operator-review pause at milestone 1: s — resuming is then the "
        f"Operator's (`{run}`)"
    )

    world.state(1)
    step = world.next()
    _expect(step, "gates", pa, session)
    assert step.action == (
        "the §7.2 gate span on the host (preflight, each directive's gate scripts through "
        "`deltactl gate run`, cleanup), one report per directive at "
        f"{world.sat}/.ai/reports/GATE_<directive>_{b}.md"
    )

    world.report("Alpha")
    world.golden("Alpha")
    world.anchors("Alpha")
    world.commit(world.sat)
    world.review("AR_MODE2_BUILDREVIEW").unlink()
    step = world.next()  # (e)
    _expect(step, "build review", "Adversarial Reviewer", f"deltactl session reviewer --build {b}")
    assert brief in step.action
    assert f"{world.reports}/AR_MODE2_BUILDREVIEW_{b}.md" in step.action

    world.review("AR_MODE2_BUILDREVIEW")
    _expect(world.next(), "close packet", pa, session)
    world.close()
    step = world.next()
    _expect(
        step, "closed", pa, f"deltactl promote satellite --build {b} --repo {world.sat} --dry-run"
    )
    assert step.action == (
        f"the cycle is closed: promote the build into the satellite {world.sat} (its dry run, "
        "then without --dry-run), or plan the next build"
    )


def test_13c_dispositioned_by_the_record_alone_still_needs_the_brief(tmp_path):
    world = World(tmp_path, satellite=True)
    world.plan("Alpha")
    world.warnings()
    world.commit(world.sat)

    step = world.next()

    assert step.owner == "Project Architect"
    assert "REVIEW_BRIEF_b1.md" in step.action


@pytest.mark.parametrize(
    ("prefix", "stage"),
    [("AR_MODE1_PREREVIEW", "plan review"), ("AR_MODE2_BUILDREVIEW", "build review")],
)
def test_13f_g_a_framework_root_review_does_not_count(tmp_path, prefix, stage):
    world = World(tmp_path, satellite=True)
    world.plan("Alpha")
    world.put(world.root / ".ai" / "reports" / f"{prefix}_b1.md")
    assert world.stage(stage).status == "todo"

    world.review(prefix)
    assert world.stage(stage).status == "done"


def test_13h_a_framework_root_anchors_record_does_not_count(tmp_path):
    world = World(tmp_path, satellite=True)
    world.plan("Alpha", "Beta")
    world.brief()
    world.golden("Alpha")
    world.golden("Beta")
    world.anchors("Beta")
    world.anchors("Alpha", repo=world.root)
    world.commit(world.sat)
    assert world.stage("givens").status == "todo"

    world.anchors("Alpha")
    world.commit(world.sat)
    assert world.stage("givens").status == "done"


def test_13i_a_framework_root_close_packet_does_not_count(tmp_path):
    world = World(tmp_path, satellite=True)
    world.commit(world.root, "c\n\nClose-Packet: b1")
    assert world.stage("close packet").status == "todo"

    world.close()
    assert world.stage("close packet").status == "done"


def test_13j_only_the_recorded_satellites_records_move_the_review(tmp_path):
    world = World(tmp_path, satellite=True)
    world.plan("Alpha")
    other = init_repo(tmp_path / "other")
    world.put(other / ".ai" / "reports" / "REVIEW_BRIEF_b1.md")
    world.warnings(repo=other)
    world.commit(other)
    assert world.next().owner == "Project Architect"

    world.brief()
    world.warnings()
    world.commit(world.sat)
    assert world.next().owner == "Adversarial Reviewer"


def test_13k_a_persona_alone_makes_no_satellite_build(tmp_path):
    world = World(tmp_path)
    world.put(world.project / "docker-compose.yml")
    world.put(world.project / "blueprints" / "personas" / "PROJECT_ARCHITECT.md")
    world.plan()

    assert satellite_root(world.project) is None
    assert world.next().owner == "Framework Architect"


def test_13l_a_record_beats_a_compose_file(tmp_path):
    world = World(tmp_path, satellite=True)
    world.put(world.project / "docker-compose.yml")

    assert satellite_root(world.project) == world.sat


@pytest.mark.parametrize("compose", [False, True])
def test_13m_n_the_console_persona_without_a_record(tmp_path, compose):
    world = World(tmp_path)
    world.put(world.project / "blueprints" / "personas" / "CONSOLE_ARCHITECT.md")
    if compose:
        world.put(world.project / "docker-compose.yml")

    found = satellite_root(world.project)

    if compose:
        assert found is None
    else:  # the suite patches `console_root` to an empty directory of its own
        assert found is not None and found.name.startswith("empty_console_root")
        assert found != console_root()


def test_13o_the_givens_are_the_planned_directives_records(tmp_path):
    world = World(tmp_path, satellite=True)
    world.plan("Alpha")
    world.golden("Unplanned")
    world.givens("Alpha")
    assert world.stage("givens").status == "done"

    record = world.anchors("Alpha")
    record.unlink()
    world.commit(world.sat)
    anchor = (
        "anchors for Alpha (deltactl eval anchors --directive Alpha --build b1 --directives-dir "
        f"{world.sat}/.ai/_directives)"
    )
    assert world.stage("givens").evidence == "1 missing"
    assert cycle.missing_satellite_givens("b1", world.sat, ["Alpha"]) == [anchor]

    world.anchors("Alpha")
    (world.reports / "REVIEW_BRIEF_b1.md").unlink()
    assert cycle.missing_satellite_givens("b1", world.sat, ["Alpha"]) == [
        f"{world.reports}/REVIEW_BRIEF_b1.md (the Project Architect's review brief)"
    ]


def test_13p_a_blank_record_is_no_record(tmp_path):
    world = World(tmp_path)
    world.put(world.project / "docker-compose.yml")
    world.put(world.project / ".ai" / "source_root", "  \n")

    assert satellite_root(world.project) is None


# --- 14-16 -----------------------------------------------------------------------------------------


def test_14_the_report_a_script_names_is_the_one_read(tmp_path):
    script = GateScript(tmp_path / "verify_sd03a_x.py", 3, "a")

    assert script.report_name == f"GATE_{cycle.gate_report_id('SD_03a_x')}_OPERATOR_PASS.md"


def test_15a_the_warnings_record_alone_moves_the_review(tmp_path):
    world = World(tmp_path)
    world.plan()
    world.warnings(build="b10")
    world.commit(world.root)
    assert world.next().owner == "Framework Architect"

    world.warnings()
    world.commit(world.root)
    step = world.next()

    assert step.owner == "Adversarial Reviewer"
    assert "edited" not in step.action
    assert "PLAN_WARNINGS_b1.md" in world.stage("plan review").evidence


def test_15b_a_satellite_builds_record_is_the_satellites(tmp_path):
    world = World(tmp_path, satellite=True)
    world.plan("Alpha")
    world.brief()
    world.commit(world.sat)
    world.warnings(repo=world.root)
    world.commit(world.root)
    assert world.next().owner == "Project Architect"

    world.warnings()
    world.commit(world.sat)
    assert world.next().owner == "Adversarial Reviewer"


def test_16_and_24_the_planned_stems_alone_decide_no_directives(tmp_path):
    world = World(tmp_path)
    world.put(world.project / ".ai" / "milestones" / "MILESTONE_1.md")
    world.state()
    for scope in (None, '{"gates_rerun": ["SD_01_x"]}'):
        if scope:
            world.put(world.project / ".ai" / "SCOPE.json", scope)
            world.report()
        assert world.stage("gates") == cycle.Stage("gates", "todo", "no directives")
        _expect(
            world.next(),
            "gates",
            "Integration Engineer",
            "deltactl session integration --build b1",
        )


# --- 17: a satellite build's gate reports ----------------------------------------------------------


@pytest.fixture
def gated(tmp_path):
    world = World(tmp_path, satellite=True)
    world.built("Alpha", "Beta")
    return world


def _dated(path, when=_LONG_AGO):
    os.utime(path, (when, when))


def _ran(world, stem, started="2021-01-01T00:00:00Z", outcome="exit 0", mode="operator"):
    index = world.project / ".ai" / "reports" / "gate_runs" / "RUNS.md"
    old = index.read_text() if index.is_file() else ""
    script = f"verify_{stem.lower()}.py"
    world.put(
        index, f"{old}| {started} | `{script}` | 1 | {outcome} | 1.0s | `l` | — | `h` | {mode} |\n"
    )


def _gate_command(*stems):
    return f"DELTA_GATE_OPERATOR=1 deltactl gate run --build b1 --directive {' '.join(stems)}"


def _recording(*reports):
    listed = "; ".join(f"{path} (step(s) {rows})" for path, rows in reports)
    return (
        f"record the Operator's results in {listed}: ask the Operator for each, and keep the row "
        "of one not done OPERATOR, with why in its evidence"
    )


def test_17a_a_pending_row_is_the_operators(gated):
    gated.report("Alpha", rows=[_scripted("s1")])
    gated.report("Beta")

    step = gated.next()

    _expect(step, "gates", "Operator", _gate_command("Alpha"))
    assert step.action == (
        "the gate span's 1 pending Operator step(s) (Alpha 1): approve them as one block and run "
        "them, then the Project Architect records each in its report; or decline each with a "
        "reason in its report"
    )
    assert step.handback is None
    assert gated.stage("gates").evidence == "Alpha PASS (1 Operator step(s) pending) · Beta PASS"


@pytest.mark.parametrize(
    ("reason", "status"),
    [("", "todo"), ("-", "todo"), ("—", "todo"), ("not needed", "done")],
)
def test_17b_c_a_declined_row_needs_a_reason(gated, reason, status):
    gated.report("Alpha", rows=[_scripted("s1", "DECLINED", reason)])
    gated.report("Beta")

    assert gated.stage("gates").status == status


def test_17d_another_stems_fail_comes_first(gated):
    gated.report("Alpha", rows=[_scripted("s1")])
    gated.report("Beta", "FAIL")

    step = gated.next()

    _expect(step, "gates", "Project Architect", gated.session)
    assert step.action.startswith("fix the defect recorded in ")


def test_17e_an_accepted_fail_counts(gated):
    gated.report("Alpha", "FAIL", accepted="flaky host")
    gated.report("Beta")

    assert gated.stage("gates") == cycle.Stage("gates", "done", "Alpha FAIL (accepted) · Beta PASS")


@pytest.mark.parametrize("reason", ["", "-", "—"])
def test_17f_an_empty_reason_accepts_nothing(gated, reason):
    gated.report("Alpha", "FAIL", accepted=reason)
    gated.report("Beta")

    assert gated.stage("gates").status == "todo"
    assert gated.next().action.startswith("fix the defect recorded in ")


def test_17g_an_accepted_fail_still_waits_on_pending_rows(gated):
    gated.report("Alpha", "FAIL", accepted="why")
    gated.report("Beta", rows=[_scripted("s1")])

    assert gated.next().command == _gate_command("Beta")


def test_17h_the_line_without_a_result_accepts_nothing(gated):
    gated.report("Alpha", None, accepted="why")
    gated.report("Beta")

    assert gated.stage("gates").status == "todo"
    assert gated.stage("gates").evidence == "Alpha UNREADABLE · Beta PASS"


def test_17i_a_hand_run_row_is_run_by_hand(gated):
    row = ("s1", "`deltactl reap --yes (the Operator, by hand); deltactl reap`", "", "OPERATOR")
    gated.report("Alpha", rows=[row])
    gated.report("Beta")

    step = gated.next()

    _expect(step, "gates", "Operator", "deltactl reap --yes")
    assert step.action == (
        "the gate span's 1 pending Operator step(s) run by hand (Alpha 1): run each, then the "
        "Project Architect (`deltactl session architect --build b1`) records each in its report; "
        "or decline each with a reason in its report"
    )
    assert "Alpha PASS (1 Operator step(s) pending)" in gated.stage("gates").evidence


def test_17j_scripted_rows_first_then_the_hand_run_ones(gated):
    hand_a, hand_b = _by_hand("h1", "one"), _by_hand("h2", "two")
    gated.report("Alpha", rows=[_scripted("s1"), hand_a])
    gated.report("Beta", rows=[hand_b])

    step = gated.next()
    assert step.command == _gate_command("Alpha")
    assert "1 pending Operator step(s) (Alpha 1)" in step.action

    gated.report("Alpha", rows=[_scripted("s1", "PASS"), hand_a])
    step = gated.next()
    assert step.command == "one; two"
    assert "2 pending Operator step(s) run by hand (Alpha 1, Beta 1)" in step.action


def test_17k_the_stems_are_joined_by_one_space(gated):
    gated.report("Alpha", rows=[_scripted("s1")])
    gated.report("Beta", rows=[_scripted("s2")])

    assert gated.next().command == _gate_command("Alpha", "Beta")


@pytest.mark.parametrize("outcome", ["exit 0", "exit 1", "interrupted"])
def test_17l_a_run_after_the_report_is_recorded_by_the_architect(gated, outcome):
    rows = [_scripted("s1"), _scripted("s2", "DECLINED"), _by_hand("h1", "one")]
    path = gated.report("Alpha", rows=rows)
    gated.report("Beta")
    _dated(path)
    _ran(gated, "Alpha", outcome=outcome)

    step = gated.next()

    _expect(step, "gates", "Project Architect", gated.session)
    assert step.action == _recording((path, "s1, s2"))
    assert "(3 Operator step(s) pending)" in gated.stage("gates").evidence


@pytest.mark.parametrize(
    ("started", "mode"),
    [("2021-01-01T00:00:00Z", "—"), ("2019-01-01T00:00:00Z", "operator")],
)
def test_17m_another_run_does_not_count(gated, started, mode):
    path = gated.report("Alpha", rows=[_scripted("s1")])
    gated.report("Beta")
    _dated(path)
    _ran(gated, "Alpha", started, mode=mode)
    _ran(gated, "Beta")

    assert gated.next().command == _gate_command("Alpha")


def test_17n_only_the_unrun_stems_are_named(gated):
    first = gated.report("Alpha", rows=[_scripted("s1")])
    second = gated.report("Beta", rows=[_scripted("s2")])
    _dated(first)
    _dated(second)
    _ran(gated, "Alpha")

    step = gated.next()
    assert step.command == _gate_command("Beta")
    assert "1 pending Operator step(s) (Beta 1)" in step.action
    assert step.handback is None

    _ran(gated, "Beta")
    assert gated.next().action == _recording((first, "s1"), (second, "s2"))


def test_17o_hand_run_rows_alone_carry_the_handback(gated):
    first = gated.report("Alpha", rows=[_by_hand("h1", "one")])
    second = gated.report("Beta", rows=[_by_hand("h2", "two")])

    step = gated.next()

    assert step.owner == "Operator"
    assert step.handback == _recording((first, "h1"), (second, "h2"))


# --- 18-20, 23, 25: reruns and accepted FAILs ------------------------------------------------------


def _scope(world, text):
    world.put(world.project / ".ai" / "SCOPE.json", text)


def test_18_a_satellite_builds_rerun_gate(tmp_path):
    world = World(tmp_path, satellite=True)
    world.built("Alpha")
    world.report("Alpha")
    _scope(world, '{"gates_rerun": ["Beta"]}')

    assert world.stage("gates") == cycle.Stage(
        "gates", "todo", "Alpha PASS · Beta missing (rerun: §7.2 changed)"
    )
    _expect(world.next(), "gates", "Project Architect", world.session)

    world.report("Beta")
    assert world.stage("gates") == cycle.Stage(
        "gates", "done", "Alpha PASS · Beta PASS (rerun: §7.2 changed)"
    )

    _scope(world, '{"gates_rerun": ["Alpha"]}')
    assert world.stage("gates").evidence == "Alpha PASS"


@pytest.mark.parametrize("scope", [None, '{"gates_rerun": [], "changed": ["X"]}'])
def test_19_no_rerun_entries_change_nothing(tmp_path, scope):
    world = World(tmp_path)
    world.built()
    world.report()
    if scope:
        _scope(world, scope)

    assert world.stage("gates") == cycle.Stage("gates", "done", "SD01 PASS")


@pytest.mark.parametrize(
    ("content", "why"),
    [
        (b"\xff\xfe\x00", "unreadable"),
        (b"{", "not JSON"),
        (b"[]", "not an object"),
        (b"{}", "no gates_rerun list"),
        (b'{"gates_rerun": "X"}', "no gates_rerun list"),
        (b'{"gates_rerun": [""]}', "a gates_rerun entry is not a stem"),
        (b'{"gates_rerun": [3]}', "a gates_rerun entry is not a stem"),
    ],
)
def test_20_an_ill_formed_scope_record(tmp_path, content, why):
    world = World(tmp_path)
    world.built()
    world.report()
    (world.project / ".ai" / "SCOPE.json").write_bytes(content)

    assert world.stage("gates") == cycle.Stage("gates", "todo", f".ai/SCOPE.json ill-formed: {why}")
    assert main(["next", "--framework-root", str(world.root), "--build", "b1"]) == 0


def test_22_render_names_the_operator(tmp_path):
    world = World(tmp_path, repo=False)

    lines = cycle.render(world.cycle())

    at = next(i for i, line in enumerate(lines) if line.startswith("Next — Operator: "))
    assert lines[at + 1] == "  deltactl init b1"
    assert lines[0] == "=== deltactl next — b1"
    assert lines[1] == "  [todo] scaffold  no data/b1/.git"


def test_23_a_factory_builds_rerun_gate(tmp_path):
    world = World(tmp_path)
    world.built()
    world.report()
    _scope(world, '{"gates_rerun": ["SD_02_y"]}')

    assert world.stage("gates") == cycle.Stage(
        "gates", "todo", "SD01 PASS · SD02 missing (rerun: §7.2 changed)"
    )
    assert world.next().owner == "Integration Engineer"

    world.report("SD_02_y")
    assert world.stage("gates") == cycle.Stage(
        "gates", "done", "SD01 PASS · SD02 PASS (rerun: §7.2 changed)"
    )


@pytest.mark.parametrize(
    ("result", "reason", "status", "owner"),
    [
        ("FAIL", "known flake", "done", None),
        ("FAIL", "-", "todo", "Framework Architect"),
        (None, "known flake", "todo", "Integration Engineer"),
    ],
)
def test_25_a_factory_builds_accepted_fail(tmp_path, result, reason, status, owner):
    world = World(tmp_path)
    world.built()
    world.report(result=result, accepted=reason)

    stage = world.stage("gates")

    assert stage.status == status
    if owner is None:
        assert stage.evidence == "SD01 FAIL (accepted)"
    else:
        assert world.next().owner == owner


# --- 21: promoted, released, published -------------------------------------------------------------


def _promote(world):
    return world.commit(world.records, f"promote\n\n{PROMOTED_BUILD_TRAILER}: {world.build}")


def _release(world, promotion, *tags):
    git(world.sat, "checkout", "-b", "release")
    release = world.commit(world.sat, f"release\n\n{PROMOTION_COMMIT_TRAILER}: {promotion}")
    for tag in tags:
        git(world.sat, "tag", tag)
    git(world.sat, "checkout", "main")
    return release


@pytest.fixture
def shipped(tmp_path):
    world = World(tmp_path, satellite=True)
    world.built("SD_01_x")
    world.review()
    world.report()
    world.givens()
    world.review("AR_MODE2_BUILDREVIEW")
    world.close()
    return world


def test_21a_a_promoted_build(shipped):
    sha = _promote(shipped)

    result = shipped.cycle()

    assert result.stages[-1] == cycle.Stage(
        "promoted", "done", f"Promoted-Build: b1 ({sha[:12]})"
    )
    _expect(
        result.next,
        "promoted",
        "Project Architect",
        f"deltactl promote release --tag <tag> --repo {shipped.sat} --dry-run",
    )
    assert result.next.action == (
        f"b1 is promoted ({sha[:12]}): the repository's own check on the promoted tree, then "
        "release it (its dry run first), or plan the next build"
    )


def test_21b_a_longer_build_name_does_not_promote(shipped):
    shipped.commit(shipped.sat, "promote\n\nPromoted-Build: b10")

    assert shipped.next().stage == "closed"


@pytest.mark.parametrize(
    ("tags", "listed", "named"),
    [
        (("v1.0.0",), "v1.0.0", "v1.0.0"),
        ((), "untagged", "<tag>"),
        (("v1.0.0", "v1.0.1"), "v1.0.0, v1.0.1", "<tag>"),
    ],
)
def test_21c_d_n_a_released_build(shipped, tags, listed, named):
    release = _release(shipped, _promote(shipped), *tags)

    result = shipped.cycle()

    assert result.stages[-1] == cycle.Stage("released", "done", f"{release[:12]} {listed}")
    assert (result.next.owner, result.next.stage) == ("Operator", "released")
    assert f"--tag {named} " in result.next.command
    assert result.next.command.startswith("deltactl promote publish ")
    assert result.next.action == (
        f"b1 is released ({release[:12]}): publish it to the release remote (its dry run first), "
        "or plan the next build (a publish made from another clone shows here after `git fetch`)"
    )


def test_21e_a_release_of_another_promotion_does_not_count(shipped):
    _promote(shipped)
    _release(shipped, "0" * 40, "v1.0.0")

    assert shipped.next().stage == "promoted"


def test_21f_a_factory_build_promoted_in_place(tmp_path):
    world = World(tmp_path)
    world.closed()
    _promote(world)

    _expect(
        world.next(),
        "promoted",
        "Framework Architect",
        f"deltactl promote release --tag <tag> --repo {world.root} --dry-run",
    )


def test_21g_a_root_that_promotes_in_place(tmp_path):
    world = World(tmp_path)
    world.commit(world.root, "promote\n\nPromoted-Build: other")
    world.closed()

    step = world.next()

    _expect(step, "closed", "Operator", "deltactl promote framework --build b1 --dry-run")
    assert step.action == (
        f"the cycle is closed: promote the build into the framework repository {world.root} (its "
        "dry run, then without --dry-run), or plan the next build"
    )


def test_21h_a_promotion_off_the_first_parent_line_does_not_count(tmp_path):
    world = World(tmp_path)
    git(world.root, "checkout", "-b", "side")
    world.commit(world.root, "promote\n\nPromoted-Build: other")
    git(world.root, "checkout", "main")
    world.commit(world.root, "main moves")
    git(world.root, "merge", "--no-ff", "side", "-m", "merge side")
    world.closed()

    assert world.next().command == (
        "deltactl promote build --from data/b1 --to <new framework root>"
    )


def _manifest(world, extra=""):
    world.put(world.sat / "hard-assets.toml", f'[satellite]\nthreshold = "0.9"\n{extra}')


def _remote(world, sha, ref="refs/remotes/public/release"):
    git(world.sat, "remote", "add", "public", "/nowhere", check=False)
    git(world.sat, "update-ref", ref, sha)


def test_21i_a_published_build(shipped):
    release = _release(shipped, _promote(shipped), "v1.0.0")
    _manifest(shipped)
    _remote(shipped, release)

    result = shipped.cycle()

    ref = "refs/remotes/public/release"
    assert result.stages[-1] == cycle.Stage("published", "done", f"{ref} ({release[:12]})")
    _expect(result.next, "published", "Operator", None)
    assert result.next.action == (
        f"b1 is published ({ref}): the cycle is complete, plan the next build"
    )


def test_21j_a_ref_after_the_release_is_published(shipped):
    release = _release(shipped, _promote(shipped), "v1.0.0")
    git(shipped.sat, "checkout", "release")
    later = shipped.commit(shipped.sat, "later")
    git(shipped.sat, "checkout", "main")
    _manifest(shipped)
    _remote(shipped, later)

    assert later != release
    assert shipped.cycle().stages[-1].evidence == f"refs/remotes/public/release ({later[:12]})"


def test_21k_refs_that_do_not_publish(shipped):
    promotion = _promote(shipped)
    release = _release(shipped, promotion, "v1.0.0")
    _manifest(shipped)
    _remote(shipped, promotion)
    _remote(shipped, release, "refs/remotes/public/main")
    _remote(shipped, release, "refs/remotes/stray/release")

    assert shipped.next().stage == "released"


def test_21l_the_manifests_published_branch(shipped):
    release = _release(shipped, _promote(shipped), "v1.0.0")
    _manifest(shipped, 'published_branch = "main"\n')
    _remote(shipped, release)
    assert shipped.next().stage == "released"

    _remote(shipped, release, "refs/remotes/public/main")
    assert shipped.next().stage == "published"


@pytest.mark.parametrize("manifest", [None, "not = = toml", '[satellite]\nname = "x"\n'])
def test_21m_no_usable_manifest_keeps_released(shipped, manifest):
    release = _release(shipped, _promote(shipped), "v1.0.0")
    if manifest is not None:
        shipped.put(shipped.sat / "hard-assets.toml", manifest)
    _remote(shipped, release)

    assert shipped.next().stage == "released"


# --- 26, 28, 29 ------------------------------------------------------------------------------------


def test_26_build_names_lists_directories_holding_git(tmp_path):
    world = World(tmp_path)
    (world.root / "data" / "nogit").mkdir()
    world.put(world.root / "data" / "afile")

    assert cycle.build_names(world.root) == ["b1"]
    assert cycle.build_names(tmp_path / "nowhere") == []


def test_28_a_milestone_at_the_build_root_is_no_plan(tmp_path):
    world = World(tmp_path)
    world.put(world.project / "MILESTONE_1.md")

    assert world.stage("plan").status == "todo"
    assert world.next().stage == "plan"


def test_29_every_git_call_has_no_stdin_and_a_timeout(tmp_path):
    repo = init_repo(tmp_path / "repo")
    seen = []

    def run(*args, **kwargs):
        seen.append(kwargs)
        return subprocess.run(*args, **kwargs)

    assert cycle.released_by(repo, "abc", run=run) is None
    assert cycle.REVIEWER == "Adversarial Reviewer"
    assert seen
    assert all(k["stdin"] is subprocess.DEVNULL and k["timeout"] == 10 for k in seen)


# --- 30: a record counts once committed ------------------------------------------------------------


def _commit_step(world, *paths):
    return f"commit {', '.join(map(str, paths))}, then the plan review"


def test_30a_a_record_counts_once_committed(tmp_path):
    world = World(tmp_path)
    world.plan()
    record = world.warnings()
    name = record.name

    def uncommitted():
        step = world.next()
        _expect(step, "plan review", "Framework Architect", world.session)
        assert step.action == _commit_step(world, record)
        assert world.stage("plan review").evidence.endswith(
            f"; warnings record {name}; not committed: {name}"
        )

    uncommitted()
    git(world.root, "add", str(record))
    uncommitted()
    world.commit(world.root)
    assert world.next().owner == "Adversarial Reviewer"
    record.write_text("edited\n")
    uncommitted()


def test_30b_an_uncommitted_record_beside_a_hand_edit(tmp_path):
    world = World(tmp_path)
    world.plan()
    world.hand_edit()
    assert world.next().owner == "Adversarial Reviewer"

    record = world.warnings()
    assert world.next().action == _commit_step(world, record)


def test_30c_the_brief_is_named_first(tmp_path):
    world = World(tmp_path, satellite=True)
    world.plan("Alpha")
    record, brief = world.warnings(), world.brief()
    assert world.next().action == _commit_step(world, brief, record)

    git(world.sat, "add", str(record))
    git(world.sat, "commit", "-m", "record")
    assert world.next().action == _commit_step(world, brief)


def test_30d_an_uncommitted_anchors_record(tmp_path):
    world = World(tmp_path)
    world.built()
    world.report()
    world.golden("SD_01_x")
    preconditions = world.put(cycle.preconditions_path(world.root, "b1"))
    world.commit(world.root)
    record = world.anchors("SD_01_x")

    assert world.stage("givens").evidence == "0 missing, 1 not committed"
    assert world.next().action == f"commit {record}, then the build review"

    record.unlink()
    preconditions.write_text("edited\n")
    assert world.stage("givens").evidence == "1 missing, 1 not committed"
    assert world.next().action == (
        "write the givens the build review needs: anchors for SD_01_x (deltactl eval anchors "
        f"--directive SD_01_x --build b1); and commit {preconditions}"
    )


def test_30e_a_satellite_builds_edited_givens(tmp_path):
    world = World(tmp_path, satellite=True)
    world.built("Alpha")
    world.report("Alpha")
    world.review()
    world.givens("Alpha")
    brief, record = world.brief(), world.anchors("Alpha")
    brief.write_text("edited\n")
    record.write_text('{"edited": 1}\n')

    step = world.next()

    assert step.owner == "Project Architect"
    assert step.action == f"commit {brief}, {record}, then the build review"


def test_30f_an_ignored_record_is_not_committed(tmp_path):
    world = World(tmp_path)
    world.plan()
    commit_file(world.root, ".gitignore", "data/\n.ai/\n")
    record = world.warnings()

    assert world.next().action == _commit_step(world, record)


def test_30g_with_no_repository_a_record_counts(tmp_path):
    root = tmp_path / "plain"
    milestones = init_repo(root / "data" / "b1") / ".ai" / "milestones"
    milestones.mkdir(parents=True)
    (milestones / "MILESTONE_1.md").write_text("m\n")
    (root / ".ai" / "reports").mkdir(parents=True)
    (root / ".ai" / "reports" / "PLAN_WARNINGS_b1.md").write_text("w\n")

    assert cycle.build_cycle(root, "b1").next.owner == "Adversarial Reviewer"


def test_30h_uncommitted_records(tmp_path):
    repo = init_repo(tmp_path / "repo")
    commit_file(repo, "record.md", "r\n")
    paths = [repo / "record.md", repo / "absent.md"]

    def times_out(args, **kwargs):
        raise subprocess.TimeoutExpired(args, 10)

    assert cycle.uncommitted_records(repo, paths) == []
    assert cycle.uncommitted_records(repo, paths, run=times_out) == [repo / "record.md"]


def test_30i_next_leaves_the_index_alone(tmp_path, capsys):
    world = World(tmp_path)
    world.plan()
    record = world.warnings()
    world.commit(world.root)
    later = time.time() + 50
    os.utime(record, (later, later))
    index = world.root / ".git" / "index"
    before = (index.read_bytes(), index.stat().st_mtime_ns)

    assert main(["next", "--framework-root", str(world.root), "--build", "b1"]) == 0

    assert (index.read_bytes(), index.stat().st_mtime_ns) == before


def test_30j_an_uncommitted_build_review_counts(tmp_path):
    world = World(tmp_path)
    world.review("AR_MODE2_BUILDREVIEW")

    assert world.stage("build review").status == "done"


# --- 31: a span stopped on a FAIL ------------------------------------------------------------------


def _fix_action(*paths):
    return (
        f"fix the defect recorded in {', '.join(map(str, paths))}, or accept the FAIL (the line "
        "`**Accepted by the Operator:** <reason>` in its report); a commit that changes the "
        "build's code then resumes the gate span"
    )


def _resume_action(stems, container="rebuild the build's container, "):
    return (
        f"resume the §7.2 gate span after the fix: {container}re-run the gate of {stems} as its "
        "next attempt, then the gates not yet run, then cleanup"
    )


@pytest.fixture
def stopped(tmp_path):
    world = World(tmp_path)
    world.built("SD_01_a", "SD_02_b")
    world.put(world.project / "scripts" / "verify.py")
    world.report("SD_01_a", "FAIL")
    world.commit(world.project, "gate 1")
    return world


def _is_fix(world, *stems):
    step = world.next()
    _expect(step, "gates", world.architect, world.session)
    assert step.action == _fix_action(*(world.report_path(stem) for stem in stems))


def _is_resumption(world, stems="SD_01_a"):
    step = world.next()
    _expect(step, "gates", "Integration Engineer", "deltactl session integration --build b1")
    assert step.action == _resume_action(stems)


def _code(world):
    commit_file(world.project, "modules/a.py", f"# {time.monotonic_ns()}\n")


def test_31a_b_c_fix_then_resume(stopped, monkeypatch):
    _is_fix(stopped, "SD_01_a")
    reported = git(stopped.project, "log", "-1", "--format=%ct").stdout.strip()

    commit_file(stopped.project, ".ai/note.md", "n\n")
    _is_fix(stopped, "SD_01_a")

    monkeypatch.setenv("GIT_COMMITTER_DATE", f"@{reported} +0000")  # the report's own second
    _code(stopped)
    _is_resumption(stopped)


def test_31d_a_second_fail_needs_a_new_fix(stopped):
    _code(stopped)
    path = stopped.report("SD_01_a", "FAIL", rows=[_scripted("again", "FAIL")])
    later = time.time() + 5
    os.utime(path, (later, later))
    _is_fix(stopped, "SD_01_a")

    stopped.commit(stopped.project, "gate 1 again")
    _is_fix(stopped, "SD_01_a")


def test_31e_an_uncommitted_report_older_than_the_fix(stopped):
    _code(stopped)
    path = stopped.report("SD_01_a", "FAIL", rows=[_scripted("again", "FAIL")])
    _dated(path)

    _is_resumption(stopped)


def test_31f_only_the_unfixed_report_is_named(stopped):
    _code(stopped)
    stopped.report("SD_02_b", "FAIL")
    stopped.commit(stopped.project, "gate 2")
    _is_fix(stopped, "SD_02_b")

    _code(stopped)
    _is_resumption(stopped, "SD_01_a, SD_02_b")


def test_31g_a_satellites_report_is_dated_by_its_commit(tmp_path, monkeypatch):
    world = World(tmp_path, satellite=True)
    world.built("Alpha")
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-01-02T00:00:00Z")
    commit_file(world.project, "modules/a.py", "1\n")
    path = world.report("Alpha", "FAIL")
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-01-03T00:00:00Z")
    world.commit(world.sat, "gate")
    _is_fix(world, "Alpha")
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-01-04T00:00:00Z")
    commit_file(world.project, "modules/a.py", "2\n")
    # A checkout resets a file's time: only the commit's date says when the FAIL was recorded.
    os.utime(path)

    step = world.next()

    _expect(step, "gates", "Project Architect", world.session)
    assert step.action == _resume_action("Alpha", container="")


def test_a_fail_beside_a_pending_row_is_the_architects_fix(tmp_path):
    world = World(tmp_path, satellite=True)
    world.built("Alpha", "Beta")
    world.report("Alpha", rows=[_scripted("2b")])
    path = world.report("Beta", "FAIL")
    world.commit(world.sat, "gate")

    step = world.next()

    _expect(step, "gates", "Project Architect", world.session)
    assert step.action.startswith("fix the defect recorded in ") and path.name in step.action


def test_a_factory_reports_pending_rows_are_not_read(tmp_path):
    world = World(tmp_path)
    world.built()
    world.report(rows=[_scripted("2b")])
    assert world.stage("gates").status == "done"


def test_a_step_with_no_command_prints_no_command_line():
    step = cycle.NextStep("Operator", "nothing to run", None, stage="published")
    shown = cycle.render(cycle.Cycle("b1", (cycle.Stage("x", "done", "e"),), step))
    assert shown == ["=== deltactl next — b1", "  [done] x  e", "Next — Operator: nothing to run"]


def test_the_dispositions_step_names_every_review_round(tmp_path):
    world = World(tmp_path)
    world.plan()
    world.review()
    world.put(world.reports / "AR_MODE1_PREREVIEW_b1_r2.md")
    assert "(AR_MODE1_PREREVIEW_b1.md, AR_MODE1_PREREVIEW_b1_r2.md)" in world.next().action


def test_a_build_directory_not_there_yet_gives_the_scaffold_step(tmp_path):
    world = World(tmp_path)
    step = cycle.build_cycle(world.root, "ghost").next
    _expect(step, "scaffold", "Operator", "deltactl init ghost")


def test_cmd_next_prints_to_the_stream_it_is_given(tmp_path, capsys):
    world = World(tmp_path)
    out = io.StringIO()
    assert cycle.cmd_next(world.root, "b1", out) == 0
    assert out.getvalue().splitlines() == cycle.render(world.cycle())
    assert capsys.readouterr().out == ""


def test_31g_a_satellite_builds_fail(tmp_path, monkeypatch):
    world = World(tmp_path, satellite=True)
    world.built("Alpha")
    commit_file(world.project, "modules/a.py", "1\n")
    world.report("Alpha", "FAIL")
    world.commit(world.sat, "gate")
    _is_fix(world, "Alpha")

    later = f"@{int(time.time()) + 100} +0000"
    monkeypatch.setenv("GIT_COMMITTER_DATE", later)
    commit_file(world.project, ".ai/note.md", "n\n")
    _is_fix(world, "Alpha")

    commit_file(world.project, "modules/a.py", "2\n")
    step = world.next()
    _expect(step, "gates", "Project Architect", world.session)
    assert step.action == _resume_action("Alpha", container="")


# --- 32: the command, printed or copied ------------------------------------------------------------


@pytest.fixture
def copied(monkeypatch):
    calls = []
    monkeypatch.setattr(cycle, "copy_to_clipboard", calls.append)
    return calls


def test_32a_command_only(tmp_path, capsys, copied):
    world = World(tmp_path, repo=False)

    assert cycle.cmd_next(world.root, "b1", command_only=True) == 0

    assert capsys.readouterr().out == "deltactl init b1\n"
    assert copied == []


def test_32b_copy(tmp_path, capsys, copied):
    world = World(tmp_path, repo=False)

    assert cycle.cmd_next(world.root, "b1", copy=True) == 0

    captured = capsys.readouterr()
    assert captured.out == "\n".join(cycle.render(world.cycle())) + "\n"
    assert captured.err == "copied: deltactl init b1\n"
    assert copied == ["deltactl init b1"]


def test_32c_a_step_with_no_command(shipped, capsys, copied):
    release = _release(shipped, _promote(shipped), "v1.0.0")
    _manifest(shipped)
    _remote(shipped, release)
    message = (
        "the next step on b1 has no command: b1 is published (refs/remotes/public/release): the "
        "cycle is complete, plan the next build"
    )

    with pytest.raises(RuntimeError) as error:
        cycle.cmd_next(shipped.root, "b1", command_only=True)
    assert str(error.value) == message
    assert capsys.readouterr().out == ""

    with pytest.raises(RuntimeError) as error:
        cycle.cmd_next(shipped.root, "b1", copy=True)
    assert str(error.value) == f"nothing copied: {message}"
    assert capsys.readouterr().out == "\n".join(cycle.render(shipped.cycle())) + "\n"
    assert copied == []


def test_32d_a_failed_copy_says_nothing_was_copied(tmp_path, capsys, monkeypatch):
    world = World(tmp_path, repo=False)

    def fails(text):
        raise RuntimeError("nothing copied: broken")

    monkeypatch.setattr(cycle, "copy_to_clipboard", fails)

    assert main(["next", "--copy", "--framework-root", str(world.root), "--build", "b1"]) == 2

    err = capsys.readouterr().err
    assert "copied: deltactl" not in err
    assert "error: nothing copied: broken" in err


class _Tools:
    """A `run` and a `which` over named clipboard tools."""

    def __init__(self, present, outcomes=None):
        self.present = present
        self.outcomes = outcomes or {}
        self.calls = []

    def which(self, name):
        return f"/bin/{name}" if name in self.present else None

    def run(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        outcome = self.outcomes.get(argv[0], 0)
        if isinstance(outcome, Exception):
            raise outcome
        return subprocess.CompletedProcess(argv, outcome)


@pytest.mark.parametrize(
    ("platform", "present", "argv"),
    [
        ("darwin", {"pbcopy"}, ["pbcopy"]),
        ("linux", {"wl-copy", "xclip"}, ["wl-copy"]),
        ("linux", {"xclip"}, ["xclip", "-selection", "clipboard"]),
    ],
)
def test_32e_the_tool_and_its_call(platform, present, argv):
    tools = _Tools(present)

    _REAL_COPY("é x", run=tools.run, which=tools.which, platform=platform)

    assert tools.calls == [
        (
            argv,
            {
                "input": "é x".encode("utf-8"),
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
                "timeout": 5,
                "env": {**os.environ, "LC_ALL": "en_US.UTF-8"},
            },
        )
    ]


def test_32f_xclip_follows_a_failed_wl_copy():
    tools = _Tools({"wl-copy", "xclip"}, {"wl-copy": 1})

    _REAL_COPY("x", run=tools.run, which=tools.which, platform="linux")

    assert [argv[0] for argv, _ in tools.calls] == ["wl-copy", "xclip"]


@pytest.mark.parametrize(
    ("platform", "present", "outcomes", "message"),
    [
        ("darwin", set(), {}, "no clipboard tool on PATH (pbcopy)"),
        ("linux", set(), {}, "no clipboard tool on PATH (wl-copy or xclip)"),
        ("darwin", {"pbcopy"}, {"pbcopy": 1}, "pbcopy exited 1"),
        ("darwin", {"pbcopy"}, {"pbcopy": OSError("boom")}, "pbcopy: boom"),
        (
            "linux",
            {"wl-copy", "xclip"},
            {"wl-copy": 1, "xclip": subprocess.TimeoutExpired("xclip", 5)},
            "wl-copy exited 1; xclip timed out after 5 s",
        ),
    ],
)
def test_32g_each_refusal(platform, present, outcomes, message):
    tools = _Tools(present, outcomes)

    with pytest.raises(RuntimeError) as error:
        _REAL_COPY("x", run=tools.run, which=tools.which, platform=platform)

    assert str(error.value) == f"nothing copied: {message}"


def test_32h_through_main(tmp_path, capsys, copied):
    world = World(tmp_path, repo=False)
    args = ["next", "--framework-root", str(world.root), "--build", "b1"]

    assert main([*args, "--command"]) == 0
    assert capsys.readouterr().out == "deltactl init b1\n"

    assert main([*args, "--copy"]) == 0
    assert capsys.readouterr().err == "copied: deltactl init b1\n"

    with pytest.raises(SystemExit) as exit_:
        main([*args, "--copy", "--command"])
    assert exit_.value.code == 2


# --- 33: escaped pipes -----------------------------------------------------------------------------


def test_33_an_escaped_pipe_is_a_literal():
    report = (
        "| a \\| b | c | OPERATOR |\n"
        "| h | `docker ps \\| grep x (the Operator, by hand)` | OPERATOR |\n"
    )

    assert cycle.pending_operator_steps(report) == ["a | b", "h"]
    assert cycle.hand_run_commands(report) == ["docker ps | grep x"]
