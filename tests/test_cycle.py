"""The build cycle, `deltactl next` (DeltaConsoleCycle §4.1 REQUIRED 1–25).

Every fixture is a synthetic framework root, build and satellite with real git, made under
`tmp_path`. No test reaches `claude`, `docker` or `poetry`: an autouse fixture makes any such child
fail at once.
"""

import asyncio
import io
import json
import os
import subprocess
from pathlib import Path

import pytest

from delta_console import cycle
from delta_console import workflows
from delta_console.build_records import satellite_root
from delta_console.cli import main, parse_arguments
from delta_console.cycle import (
    ARCHITECT,
    INTEGRATION,
    OPERATOR,
    PROJECT_ARCHITECT,
    REVIEWER,
    build_cycle,
    build_names,
    close_packet_committed,
    cmd_next,
    gate_report_id,
    hand_run_commands,
    missing_satellite_givens,
    next_report,
    pending_operator_steps,
    render,
    review_reports,
)
from delta_console.gate import GateScript
from tests.gitrepo import commit_file, git, init_repo

B = "b1"
SD = "SD_01_Alpha"
UUID = "0f8fad5b-d9cb-469f-a165-70867728950e"
FACTORY_SPAN = "the §7.2 gate span (preflight, every directive's gate, cleanup)"
RERUN = " (rerun: §7.2 changed)"
_REAL_RUN = subprocess.run


# --------------------------------------------------------------------------------------------
# Fixtures and helpers
# --------------------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def no_live_boundary(monkeypatch):
    """Only `git` may run: a `claude`, `docker` or `poetry` child fails the test at once."""

    def guarded_run(argv, *args, **kwargs):
        if not argv or Path(str(argv[0])).name != "git":
            raise AssertionError(f"a non-git child reached: {argv!r}")
        return _REAL_RUN(argv, *args, **kwargs)

    async def refuse_spawn(*args, **kwargs):
        raise AssertionError(f"create_subprocess_exec reached: {args!r}")

    monkeypatch.setattr(subprocess, "run", guarded_run)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", refuse_spawn)


@pytest.fixture(autouse=True)
def git_identity(monkeypatch):
    for key in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(key, "cycle test")
    for key in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(key, "cycle@test.invalid")


@pytest.fixture(autouse=True)
def operator_cwd(tmp_path, monkeypatch):
    cwd = tmp_path / "operator-cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setattr(workflows, "NEXT_REPORT", None)
    return cwd


@pytest.fixture
def root(tmp_path):
    """A framework root: a git repository on `main` that ignores its `data/`."""
    path = tmp_path / "fw-root"
    init_repo(path)
    commit_file(path, ".gitignore", "data/\n", "ignore data")
    (path / "data").mkdir()
    return path.resolve()


@pytest.fixture
def sat(tmp_path):
    """A satellite repository on `main`."""
    path = tmp_path / "sat"
    init_repo(path)
    return path.resolve()


def write(path: Path, text: str = "x\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def trailer_commit(repo: Path, *trailers: str, subject: str = "close packet") -> str:
    args = ["commit", "--allow-empty", "-m", subject]
    if trailers:
        args += ["-m", "\n".join(trailers)]
    git(repo, *args)
    return git(repo, "rev-parse", "HEAD").stdout.strip()


def project_of(root: Path, build: str = B) -> Path:
    return root / "data" / build


def factory_build(root: Path, build: str = B, stems=(SD,), milestones: int = 2) -> Path:
    """`data/<build>` scaffolded, with its compose file, and planned from `stems`."""
    project = project_of(root, build)
    init_repo(project)
    write(project / "docker-compose.yml", "services: {}\n")
    plan_files(project, stems, milestones)
    git(project, "add", "-A")
    git(project, "commit", "-m", f"plan: {stems[0]}" if stems else "plan: milestones")
    return project


def satellite_build(
    root: Path, sat: Path, build: str = B, stems=("A",), milestones: int = 2, compose: bool = False
) -> Path:
    """`data/<build>`, a build of `sat` (its `.ai/source_root` names it), planned from `stems`."""
    project = project_of(root, build)
    init_repo(project)
    write(project / ".ai" / "source_root", f"{sat}\n")
    if compose:
        write(project / "docker-compose.yml", "services: {}\n")
    plan_files(project, stems, milestones)
    git(project, "add", "-A")
    git(project, "commit", "-m", f"plan: {stems[0]}")
    return project


def plan_files(project: Path, stems, milestones: int) -> None:
    for n in range(1, milestones + 1):
        write(project / ".ai" / "milestones" / f"MILESTONE_{n}.md", f"# Milestone {n}\n")
    for stem in stems:
        write(project / ".ai" / "milestones" / f"MILESTONE_PLAN_{stem}.md", f"# {stem}\n")


def hand_edit(project: Path, subject: str = "plan: fix milestone 2") -> None:
    commit_file(project, ".ai/milestones/MILESTONE_2.md", f"# edited {subject}\n", subject)


def foreman(project: Path, last: int, review: dict | None = None) -> None:
    state: dict = {"last_processed_milestone": last}
    if review is not None:
        state["operator_review"] = review
    write(project / ".ai" / "foreman_state.json", json.dumps(state))


def gate_text(result: str | None = "PASS", rows=(), accepted: str | None = None) -> str:
    lines = ["# Gate report", ""]
    if result is not None:
        lines.append(f"**Overall Result:** {result}")
    if accepted is not None:
        lines.append(f"**Accepted by the Operator:** {accepted}")
    if rows:
        lines += ["", "| step | command | note | result |", "|---|---|---|---|"]
        lines += [f"| {a} | {b} | {c} | {d} |" for a, b, c, d in rows]
    return "\n".join(lines) + "\n"


def factory_gate(project: Path, stem: str, text: str) -> Path:
    return write(project / ".ai" / "reports" / f"GATE_{gate_report_id(stem)}_OPERATOR_PASS.md", text)


def sat_gate(sat: Path, stem: str, text: str, build: str = B) -> Path:
    return write(sat / ".ai" / "reports" / f"GATE_{stem}_{build}.md", text)


def reports(repo: Path) -> Path:
    return repo / ".ai" / "reports"


def close_factory(root: Path, build: str = B, stems=(SD,)) -> Path:
    """A factory build every stage of which is done: its close packet is committed at the root."""
    project = factory_build(root, build, stems)
    foreman(project, 2)
    for stem in stems:
        factory_gate(project, stem, gate_text("PASS"))
    write(reports(root) / f"PRECONDITIONS_{build}.md")
    write(reports(root) / f"AR_MODE2_BUILDREVIEW_{build}.md")
    trailer_commit(root, f"Close-Packet: {build}")
    return project


def close_satellite(root: Path, sat: Path, build: str = B, stems=("A",)) -> Path:
    """A satellite build every stage of which is done: its close packet is in the satellite."""
    project = satellite_build(root, sat, build, stems)
    foreman(project, 2)
    write(reports(sat) / f"REVIEW_BRIEF_{build}.md")
    for stem in stems:
        sat_gate(sat, stem, gate_text("PASS"))
    write(reports(sat) / f"AR_MODE2_BUILDREVIEW_{build}.md")
    trailer_commit(sat, f"Close-Packet: {build}")
    return project


def stage(c, name: str):
    matches = [s for s in c.stages if s.name == name]
    assert len(matches) == 1, c.stages
    return matches[0]


def gates_to_check(root: Path, sat: Path | None = None, stems=("A",)) -> Path:
    """A satellite build (with `sat`) or a factory build, built to its last milestone."""
    if sat is None:
        project = factory_build(root, B, stems)
    else:
        project = satellite_build(root, sat, B, stems)
        write(reports(sat) / f"REVIEW_BRIEF_{B}.md")
    foreman(project, 2)
    return project


# --------------------------------------------------------------------------------------------
# 1 and 10 — one factory build walked through every stage
# --------------------------------------------------------------------------------------------


def walk_factory(root: Path) -> list[tuple[str, cycle.Cycle]]:
    walk = []
    write(root / ".ai" / "_directives" / f"{SD}.golden.md", "# golden\n")
    project_of(root).mkdir()

    def look(label):
        walk.append((label, build_cycle(root, B)))

    look("init")
    # (the plan stage's step, between these two, is the separate plan probe below)
    project = factory_build(root)
    look("warnings")
    hand_edit(project)
    look("mode1")
    review = write(reports(root) / f"AR_MODE1_PREREVIEW_{B}.md")
    look("dispositions")
    edit_time = int(git(project, "log", "-1", "--format=%ct").stdout.strip())
    os.utime(review, (edit_time - 100, edit_time - 100))
    look("run after hand-edit")
    foreman(project, 1, {"milestone": 1, "summary": "the seam is unclear"})
    look("operator review")
    foreman(project, 1)
    look("short")
    foreman(project, 2)
    look("gates")
    factory_gate(project, SD, gate_text("FAIL"))
    look("gates fail")
    factory_gate(project, SD, gate_text("PASS"))
    look("givens")
    write(reports(root) / f"PRECONDITIONS_{B}.md")
    write(reports(root) / "anchors" / B / f"{SD}.json", "{}\n")
    look("build review")
    write(reports(root) / f"AR_MODE2_BUILDREVIEW_{B}.md")
    look("close packet")
    trailer_commit(root, f"Close-Packet: {B}")
    look("closed")
    return walk


def test_walking_a_factory_build_moves_the_next_step_through_every_owner(root):
    walk = dict(walk_factory(root))
    arch = f"deltactl session architect --build {B}"

    step = walk["init"].next
    assert (step.owner, step.command) == (OPERATOR, f"deltactl init {B}")

    step = walk["warnings"].next
    assert (step.owner, step.command) == (ARCHITECT, arch)
    assert f"PLAN_WARNINGS_{B}.md" in step.action

    step = walk["mode1"].next
    assert (step.owner, step.command) == (REVIEWER, f"deltactl session reviewer --plan {B}")
    assert "of the edited plan" in step.action

    step = walk["dispositions"].next
    assert (step.owner, step.command) == (ARCHITECT, arch)
    assert f"deltactl run --build {B}" in step.action

    step = walk["run after hand-edit"].next
    assert (step.owner, step.command) == (OPERATOR, f"deltactl run --build {B}")

    step = walk["operator review"].next
    assert (step.owner, step.command) == (ARCHITECT, arch)
    assert "milestone 1" in step.action and "the seam is unclear" in step.action
    assert f"deltactl run --build {B}" in step.action

    step = walk["short"].next
    assert (step.owner, step.command) == (OPERATOR, f"deltactl run --build {B}")

    step = walk["gates"].next
    assert step == cycle.NextStep(
        INTEGRATION, FACTORY_SPAN, f"deltactl session integration --build {B}", "gates"
    )

    step = walk["gates fail"].next
    assert (step.owner, step.action) == (INTEGRATION, FACTORY_SPAN)
    assert stage(walk["gates fail"], "gates").evidence == "SD01 FAIL"

    step = walk["givens"].next
    assert (step.owner, step.command) == (ARCHITECT, arch)
    assert (
        f"{root}/.ai/reports/PRECONDITIONS_{B}.md (the Framework Architect's precondition record)"
        in step.action
    )
    assert f"anchors for {SD} (deltactl eval anchors --directive {SD} --build {B})" in step.action

    step = walk["build review"].next
    assert (step.owner, step.command) == (REVIEWER, f"deltactl session reviewer --build {B}")

    step = walk["close packet"].next
    assert (step.owner, step.command) == (ARCHITECT, arch)

    closed = walk["closed"]
    assert all(s.status == "done" for s in closed.stages)
    assert closed.next.owner == OPERATOR
    assert closed.next.action == (
        "the cycle is closed: promote the build into a new framework root, or plan the next build"
    )
    assert closed.next.command == f"deltactl promote build --from data/{B} --to <new framework root>"


def test_the_plan_step_names_the_plan_command_by_value(root):
    init_repo(project_of(root))
    step = build_cycle(root, B).next
    assert (step.owner, step.stage) == (OPERATOR, "plan")
    assert step.command == f"deltactl plan --directive <directive> ... --build {B}"


def test_each_walked_step_carries_its_stage_and_every_architect_step_its_session(root):
    expected = {
        "init": "scaffold",
        "warnings": "plan review",
        "mode1": "plan review",
        "dispositions": "plan review",
        "run after hand-edit": "build",
        "operator review": "build",
        "short": "build",
        "gates": "gates",
        "gates fail": "gates",
        "givens": "givens",
        "build review": "build review",
        "close packet": "close packet",
        "closed": "closed",
    }
    walk = walk_factory(root)
    for label, c in walk:
        if label in expected:
            assert c.next.stage == expected[label], label
        if c.next.owner == ARCHITECT:
            assert c.next.command == f"deltactl session architect --build {B}", label
    assert {label for label, c in walk if c.next.owner == ARCHITECT} == {
        "warnings",
        "dispositions",
        "operator review",
        "givens",
        "close packet",
    }


# --------------------------------------------------------------------------------------------
# 2 — the plan review: skipped, done, done on a superseded build
# --------------------------------------------------------------------------------------------


def test_a_plan_review_not_run_before_the_build_is_skipped_and_never_next(root):
    close_factory(root)
    c = build_cycle(root, B)
    assert stage(c, "plan review").status == "skipped"
    assert c.next.stage == "closed"
    assert c.next.owner == OPERATOR


def test_a_plan_review_that_ran_is_done_while_its_findings_await_disposition(root):
    project = factory_build(root)
    hand_edit(project)
    write(reports(root) / f"AR_MODE1_PREREVIEW_{B}.md")
    c = build_cycle(root, B)
    assert stage(c, "plan review").status == "done"
    assert (c.next.owner, c.next.stage) == (ARCHITECT, "plan review")


def test_a_plan_review_that_ran_is_done_on_a_superseded_build(root):
    factory_build(root)
    write(reports(root) / f"AR_MODE1_PREREVIEW_{B}.md")
    trailer_commit(root, f"Close-Packet: {B}", "Superseded-By: b2")
    c = build_cycle(root, B)
    assert stage(c, "plan review").status == "done"
    assert c.next.stage == "superseded"


# --------------------------------------------------------------------------------------------
# 3 — the build started: a thread's uuid log, never claude_code_events.jsonl
# --------------------------------------------------------------------------------------------


def test_only_a_uuid_jsonl_directly_in_dot_claude_shows_the_build_started(root):
    project = factory_build(root)
    write(project / ".claude" / "claude_code_events.jsonl", "{}\n")
    write(project / ".claude" / "notes.jsonl", "{}\n")
    write(project / ".claude" / "sub" / f"{UUID}.jsonl", "{}\n")
    c = build_cycle(root, B)
    assert c.started is False
    assert stage(c, "build").evidence == "not started"
    write(project / ".claude" / f"{UUID}.jsonl", "{}\n")
    c = build_cycle(root, B)
    assert c.started is True
    assert stage(c, "plan review").status == "skipped"


# --------------------------------------------------------------------------------------------
# 4, 5, 6 — the readers
# --------------------------------------------------------------------------------------------


def test_review_reports_takes_a_later_round_and_not_a_longer_build_name(tmp_path):
    d = tmp_path / "reports"
    for name in (
        "AR_MODE1_PREREVIEW_cde-42-1.md",
        "AR_MODE1_PREREVIEW_cde-42-1_r2.md",
        "AR_MODE1_PREREVIEW_cde-42-10.md",
        "AR_MODE1_PREREVIEW_cde-42-1.txt",
    ):
        write(d / name)
    found = review_reports(d, "AR_MODE1_PREREVIEW", "cde-42-1")
    assert [p.name for p in found] == [
        "AR_MODE1_PREREVIEW_cde-42-1.md",
        "AR_MODE1_PREREVIEW_cde-42-1_r2.md",
    ]


def test_the_close_packet_trailer_matches_the_build_exactly(root):
    close_factory(root, stems=(SD,))
    # close_factory committed `Close-Packet: b1`; a fresh root for the decoys:
    other = root.parent / "fw-other"
    init_repo(other)
    trailer_commit(other, f"Close-Packet: {B}0")
    trailer_commit(other, "The Close-Packet b1 is still to come.", subject=f"close packet for {B}")
    assert close_packet_committed(other, B) is False
    assert close_packet_committed(root, B) is True
    git(other, "commit", "--allow-empty", "-m", "real", "-m", f"Close-Packet: {B}")
    assert close_packet_committed(other, B) is True


def test_the_close_packet_stage_ignores_a_longer_build_and_prose(root):
    project = factory_build(root)
    foreman(project, 2)
    factory_gate(project, SD, gate_text("PASS"))
    write(reports(root) / f"PRECONDITIONS_{B}.md")
    write(reports(root) / f"AR_MODE2_BUILDREVIEW_{B}.md")
    trailer_commit(root, f"Close-Packet: {B}0")
    trailer_commit(root, "We discussed Close-Packet and b1 here.", subject="notes")
    c = build_cycle(root, B)
    assert stage(c, "close packet").status == "todo"
    assert c.next.stage == "close packet"


def test_gate_report_id_maps_sd_stems_and_leaves_others():
    assert gate_report_id("SD_03a_Planning_Engine") == "SD03a"
    assert gate_report_id("SD_01_Core") == "SD01"
    assert gate_report_id("DeltaConsoleCore") == "DeltaConsoleCore"


def test_pending_operator_steps_reads_unescaped_pipes_and_declined_reasons():
    report = gate_text(
        "PASS",
        rows=[
            ("S1", r"`a \| b`", "", "OPERATOR"),
            ("S2", "`c`", "—", "DECLINED"),
            ("S3", "`d`", "out of scope", "DECLINED"),
            ("S4", "`e`", "", "PASS"),
        ],
    )
    assert pending_operator_steps(report) == ["S1", "S2"]


def test_hand_run_commands_takes_the_marked_part_of_the_first_marked_cell():
    report = gate_text(
        "PASS",
        rows=[
            ("S1", "`deltactl reap --yes (the Operator, by hand); deltactl reap`", "", "OPERATOR"),
            ("S2", "`scripted`", "", "OPERATOR"),
        ],
    )
    assert hand_run_commands(report) == ["deltactl reap --yes"]


# --------------------------------------------------------------------------------------------
# 7 — next writes nothing
# --------------------------------------------------------------------------------------------


def _tree(path: Path) -> dict[str, tuple[int, int]]:
    out = {}
    for dirpath, _dirs, files in os.walk(path):
        for name in files:
            p = Path(dirpath) / name
            st = p.stat()
            out[str(p)] = (st.st_mtime_ns, st.st_size)
    return out


def test_next_writes_nothing_under_the_framework_root(root):
    project = factory_build(root)
    hand_edit(project)
    write(reports(root) / f"AR_MODE1_PREREVIEW_{B}.md")
    foreman(project, 2)
    factory_gate(project, SD, gate_text("PASS"))
    write(root / ".ai" / "_directives" / f"{SD}.golden.md")
    trailer_commit(root, "Promoted-Build: elsewhere")
    before = _tree(root)
    assert cmd_next(root, B, out=io.StringIO()) == 0
    assert _tree(root) == before


# --------------------------------------------------------------------------------------------
# 8 and 11 — the command: --build, the session's project, a missing build
# --------------------------------------------------------------------------------------------


def test_next_takes_build_and_defaults_to_the_session_project(root, operator_cwd, capsys):
    factory_build(root)
    assert main(["--framework-root", str(root), "next", "--build", B]) == 0
    out = capsys.readouterr().out
    assert out.startswith(f"=== deltactl next — {B}\n")
    write(operator_cwd / ".delta" / "session.json", json.dumps({"project": B}))
    assert main(["next", "--framework-root", str(root)]) == 0
    assert capsys.readouterr().out == out


def test_next_with_no_build_and_no_session_exits_two_naming_build(root, capsys):
    assert main(["next", "--framework-root", str(root)]) == 2
    captured = capsys.readouterr()
    assert "no build" in captured.err and "--build" in captured.err
    assert "=== deltactl next" not in captured.out


def test_next_with_no_build_and_no_session_names_the_plan_command(root, capsys):
    assert main(["next", "--framework-root", str(root)]) == 2
    assert "error: no build — pass --build or run `deltactl plan` first" in capsys.readouterr().err


@pytest.mark.parametrize("kind", ["file", "absent"])
def test_next_on_a_name_with_no_build_directory_exits_two_naming_the_builds(root, capsys, kind):
    factory_build(root)
    if kind == "file":
        write(root / "data" / "stray", "not a build\n")
    assert main(["--framework-root", str(root), "next", "--build", "stray"]) == 2
    captured = capsys.readouterr()
    assert "=== deltactl next" not in captured.out
    assert "data/stray" in captured.err
    assert f"Builds here: {B}." in captured.err
    assert "deltactl init stray" in captured.err
    assert build_names(root) == [B]


def test_build_names_lists_only_directories_holding_git(root):
    factory_build(root)
    (root / "data" / "nogit").mkdir()
    write(root / "data" / "afile")
    assert build_names(root) == [B]
    assert build_names(root / "elsewhere") == []


def test_cmd_next_refusal_names_none_when_there_are_no_builds(root):
    with pytest.raises(FileNotFoundError, match=r"Builds here: none\."):
        cmd_next(root, "ghost", out=io.StringIO())


# --------------------------------------------------------------------------------------------
# 9 — Core's plan and run end with the report
# --------------------------------------------------------------------------------------------


@pytest.fixture
def workflow_stubs(root, monkeypatch):
    calls = {"foreman_rc": 0}

    def preflight_flag(framework_root, key):
        return "--build"

    async def run_script(framework_root, key, args, on_line):
        return calls["foreman_rc"] if key == "foreman" else 0

    async def compose_up(target_dir, on_line):
        return 0

    def ok_git(project_dir, args):
        return subprocess.CompletedProcess(["git", *args], 0, stdout="", stderr="")

    monkeypatch.setattr(workflows, "preflight_flag", preflight_flag)
    monkeypatch.setattr(workflows, "run_script", run_script)
    monkeypatch.setattr(workflows, "compose_up", compose_up)
    monkeypatch.setattr(workflows, "ensure_on_main_clean", lambda project_dir: None)
    monkeypatch.setattr(workflows, "create_delta_branch", lambda project_dir, name: "delta/x")
    monkeypatch.setattr(workflows, "planned_source", lambda root, project, directive: None)
    monkeypatch.setattr(workflows, "_git", ok_git)
    monkeypatch.setitem(workflows.cmd_plan.__kwdefaults__, "scope", lambda p, planned: None)
    parse_arguments(["next"])  # Cycle's register sets the hook, as every parse does
    assert workflows.NEXT_REPORT is cycle.next_report
    return calls


async def test_run_prints_the_report_after_exit_zero_naming_the_integration_engineer(
    root, workflow_stubs, capsys
):
    project = factory_build(root)
    foreman(project, 2)
    assert await workflows.cmd_run(B, "t-1", root) == 0
    out = capsys.readouterr().out
    assert f"=== deltactl next — {B}\n" in out
    assert f"Next — {INTEGRATION}: " in out


async def test_run_prints_the_report_after_exit_two_naming_the_architect_on_a_pause(
    root, workflow_stubs, capsys
):
    project = factory_build(root)
    foreman(project, 1, {"milestone": 1, "summary": "a pause"})
    workflow_stubs["foreman_rc"] = 2
    assert await workflows.cmd_run(B, "t-1", root) == 2
    out = capsys.readouterr().out
    assert f"Next — {ARCHITECT}: " in out


async def test_run_prints_nothing_after_exit_one(root, workflow_stubs, capsys):
    project = factory_build(root)
    foreman(project, 2)
    workflow_stubs["foreman_rc"] = 1
    assert await workflows.cmd_run(B, "t-1", root) == 1
    assert "=== deltactl next" not in capsys.readouterr().out


async def test_plan_ends_with_the_report_instead_of_the_fixed_next(root, workflow_stubs, capsys):
    factory_build(root)
    assert await workflows.cmd_plan(["d.md"], B, root) == 0
    out = capsys.readouterr().out
    assert "Next: deltactl run" not in out
    assert out.endswith("\n".join(next_report(root, B)) + "\n")


# --------------------------------------------------------------------------------------------
# 12 — supersession
# --------------------------------------------------------------------------------------------


def test_a_superseding_close_packet_ends_the_cycle(root):
    factory_build(root)
    trailer_commit(root, f"Close-Packet: {B}", "Superseded-By: b2")
    c = build_cycle(root, B)
    assert c.next == cycle.NextStep(
        OPERATOR, f"none: the cycle ended, {B} was superseded by b2", "deltactl next --build b2",
        "superseded",
    )
    assert c.stages[-1] == cycle.Stage("superseded", "done", "Superseded-By: b2")
    assert all(s.status != "todo" for s in c.stages)
    assert stage(c, "build").status == "skipped"
    assert stage(c, "gates").status == "skipped"


def test_a_superseded_by_on_a_commit_closing_another_build_does_not_apply(root):
    factory_build(root)
    trailer_commit(root, "Close-Packet: b9", "Superseded-By: b2")
    c = build_cycle(root, B)
    assert "superseded" not in [s.name for s in c.stages]
    assert c.next.stage != "superseded"


def test_a_commit_closing_two_builds_supersedes_each(root):
    factory_build(root)
    git(root, "commit", "--allow-empty", "-m", "close", "-m",
        f"Close-Packet: b9\nClose-Packet: {B}\nSuperseded-By: b2")
    c = build_cycle(root, B)
    assert stage(c, "close packet").status == "done"
    assert c.next.command == "deltactl next --build b2"


def test_a_later_close_without_superseded_by_leaves_it_superseded(root):
    factory_build(root)
    trailer_commit(root, f"Close-Packet: {B}", "Superseded-By: b2")
    trailer_commit(root, f"Close-Packet: {B}", subject="close again")
    c = build_cycle(root, B)
    assert c.next.command == "deltactl next --build b2"
    assert c.stages[-1].name == "superseded"


# --------------------------------------------------------------------------------------------
# 13 — a satellite build
# --------------------------------------------------------------------------------------------


def test_13a_a_satellite_build_walked_names_the_project_architect_and_the_satellite(root, sat):
    arch = f"deltactl session architect --build {B}"
    brief = reports(sat) / f"REVIEW_BRIEF_{B}.md"
    write(sat / ".ai" / "_directives" / "A.golden.md")
    project = satellite_build(root, sat)

    step = build_cycle(root, B).next
    assert (step.owner, step.command, step.stage) == (PROJECT_ARCHITECT, arch, "plan review")
    assert str(brief) in step.action

    write(reports(sat) / f"PLAN_WARNINGS_{B}.md")
    write(brief)
    step = build_cycle(root, B).next
    assert (step.owner, step.command) == (REVIEWER, f"deltactl session reviewer --plan {B}")
    assert str(brief) in step.action
    assert f"{sat}/.ai/reports/AR_MODE1_PREREVIEW_{B}.md" in step.action

    write(reports(sat) / f"AR_MODE1_PREREVIEW_{B}.md")
    step = build_cycle(root, B).next
    assert (step.owner, step.command, step.stage) == (PROJECT_ARCHITECT, arch, "plan review")

    foreman(project, 1, {"milestone": 1, "summary": "pause"})
    step = build_cycle(root, B).next
    assert (step.owner, step.command, step.stage) == (PROJECT_ARCHITECT, arch, "build")

    foreman(project, 2)
    step = build_cycle(root, B).next
    assert (step.owner, step.command, step.stage) == (PROJECT_ARCHITECT, arch, "gates")
    assert step.action == (
        "the §7.2 gate span on the host (preflight, each directive's gate scripts through "
        f"`deltactl gate run`, cleanup), one report per directive at "
        f"{sat}/.ai/reports/GATE_<directive>_{B}.md"
    )

    sat_gate(sat, "A", gate_text("PASS"))
    step = build_cycle(root, B).next
    assert (step.owner, step.command, step.stage) == (PROJECT_ARCHITECT, arch, "givens")
    assert (
        f"anchors for A (deltactl eval anchors --directive A --build {B} "
        f"--directives-dir {sat}/.ai/_directives)" in step.action
    )

    write(reports(sat) / "anchors" / B / "A.json", "{}\n")
    step = build_cycle(root, B).next
    assert (step.owner, step.command) == (REVIEWER, f"deltactl session reviewer --build {B}")

    write(reports(sat) / f"AR_MODE2_BUILDREVIEW_{B}.md")
    step = build_cycle(root, B).next
    assert (step.owner, step.command, step.stage) == (PROJECT_ARCHITECT, arch, "close packet")

    trailer_commit(sat, f"Close-Packet: {B}")
    c = build_cycle(root, B)
    assert all(s.status == "done" for s in c.stages)
    assert c.next == cycle.NextStep(
        PROJECT_ARCHITECT,
        f"the cycle is closed: promote the build into the satellite {sat} (its dry run, then "
        "without --dry-run), or plan the next build",
        f"deltactl promote satellite --build {B} --repo {sat} --dry-run",
        "closed",
    )


def test_13b_a_hand_edit_without_the_brief_keeps_the_plan_review_the_project_architects(root, sat):
    project = satellite_build(root, sat)
    hand_edit(project)
    step = build_cycle(root, B).next
    assert step.owner == PROJECT_ARCHITECT
    assert str(reports(sat) / f"REVIEW_BRIEF_{B}.md") in step.action


def test_13c_the_record_without_the_brief_keeps_the_plan_review_the_project_architects(root, sat):
    satellite_build(root, sat)
    write(reports(sat) / f"PLAN_WARNINGS_{B}.md")
    step = build_cycle(root, B).next
    assert step.owner == PROJECT_ARCHITECT
    assert str(reports(sat) / f"REVIEW_BRIEF_{B}.md") in step.action


def test_13d_with_the_brief_the_plan_review_is_the_reviewers_naming_the_satellite_report(root, sat):
    project = satellite_build(root, sat)
    hand_edit(project)
    write(reports(sat) / f"REVIEW_BRIEF_{B}.md")
    step = build_cycle(root, B).next
    assert (step.owner, step.command) == (REVIEWER, f"deltactl session reviewer --plan {B}")
    assert str(reports(sat) / f"REVIEW_BRIEF_{B}.md") in step.action
    assert f"{sat}/.ai/reports/AR_MODE1_PREREVIEW_{B}.md" in step.action
    assert f"{root}/.ai/reports" not in step.action


def test_13e_the_build_review_names_the_brief_and_the_satellite_report(root, sat):
    project = satellite_build(root, sat)
    foreman(project, 2)
    write(reports(sat) / f"REVIEW_BRIEF_{B}.md")
    sat_gate(sat, "A", gate_text("PASS"))
    step = build_cycle(root, B).next
    assert (step.owner, step.command) == (REVIEWER, f"deltactl session reviewer --build {B}")
    assert str(reports(sat) / f"REVIEW_BRIEF_{B}.md") in step.action
    assert f"{sat}/.ai/reports/AR_MODE2_BUILDREVIEW_{B}.md" in step.action


def test_13f_a_framework_root_mode1_report_does_not_count_for_a_satellite_build(root, sat):
    project = satellite_build(root, sat)
    hand_edit(project)
    write(reports(sat) / f"REVIEW_BRIEF_{B}.md")
    write(reports(root) / f"AR_MODE1_PREREVIEW_{B}.md")
    assert stage(build_cycle(root, B), "plan review").status == "todo"
    write(reports(sat) / f"AR_MODE1_PREREVIEW_{B}.md")
    assert stage(build_cycle(root, B), "plan review").status == "done"


def test_13g_a_framework_root_mode2_report_does_not_count_for_a_satellite_build(root, sat):
    project = satellite_build(root, sat)
    foreman(project, 2)
    write(reports(sat) / f"REVIEW_BRIEF_{B}.md")
    sat_gate(sat, "A", gate_text("PASS"))
    write(reports(root) / f"AR_MODE2_BUILDREVIEW_{B}.md")
    assert stage(build_cycle(root, B), "build review").status == "todo"
    write(reports(sat) / f"AR_MODE2_BUILDREVIEW_{B}.md")
    assert stage(build_cycle(root, B), "build review").status == "done"


def test_13h_a_framework_root_anchors_record_does_not_count_for_a_satellite_build(root, sat):
    project = satellite_build(root, sat, stems=("A", "C"))
    foreman(project, 2)
    write(reports(sat) / f"REVIEW_BRIEF_{B}.md")
    for stem in ("A", "C"):
        write(sat / ".ai" / "_directives" / f"{stem}.golden.md")
        sat_gate(sat, stem, gate_text("PASS"))
    write(reports(sat) / "anchors" / B / "C.json", "{}\n")
    write(reports(root) / "anchors" / B / "A.json", "{}\n")
    c = build_cycle(root, B)
    assert stage(c, "givens") == cycle.Stage("givens", "todo", "1 missing")
    write(reports(sat) / "anchors" / B / "A.json", "{}\n")
    assert stage(build_cycle(root, B), "givens").status == "done"


def test_13i_a_framework_root_close_packet_does_not_count_for_a_satellite_build(root, sat):
    project = satellite_build(root, sat)
    foreman(project, 2)
    write(reports(sat) / f"REVIEW_BRIEF_{B}.md")
    sat_gate(sat, "A", gate_text("PASS"))
    write(reports(sat) / f"AR_MODE2_BUILDREVIEW_{B}.md")
    trailer_commit(root, f"Close-Packet: {B}")
    assert stage(build_cycle(root, B), "close packet").status == "todo"
    trailer_commit(sat, f"Close-Packet: {B}")
    assert stage(build_cycle(root, B), "close packet").status == "done"


def test_13j_a_build_reads_its_records_from_the_satellite_its_record_names(root, sat, tmp_path):
    other = tmp_path / "sat-other"
    init_repo(other)
    satellite_build(root, sat)
    write(reports(other) / f"REVIEW_BRIEF_{B}.md")
    write(reports(other) / f"PLAN_WARNINGS_{B}.md")
    assert build_cycle(root, B).next.owner == PROJECT_ARCHITECT
    write(reports(sat) / f"REVIEW_BRIEF_{B}.md")
    write(reports(sat) / f"PLAN_WARNINGS_{B}.md")
    assert build_cycle(root, B).next.owner == REVIEWER


def test_13k_a_replicated_project_architect_persona_without_the_record_is_a_factory_build(root):
    project = project_of(root)
    init_repo(project)
    write(project / "blueprints" / "personas" / "PROJECT_ARCHITECT.md")
    plan_files(project, (SD,), 2)
    git(project, "add", "-A")
    git(project, "commit", "-m", f"plan: {SD}")
    assert satellite_root(project) is None
    assert build_cycle(root, B).next.owner == ARCHITECT


def test_13l_a_build_with_the_record_is_a_satellite_build_even_with_a_compose_file(root, sat):
    project = satellite_build(root, sat, compose=True)
    assert satellite_root(project) == sat
    assert build_cycle(root, B).next.owner == PROJECT_ARCHITECT


def test_13m_a_console_architect_persona_without_record_or_compose_is_the_consoles(root):
    project = project_of(root)
    init_repo(project)
    write(project / "blueprints" / "personas" / "CONSOLE_ARCHITECT.md")
    # The suite's `console_root` is the empty tree conftest gives it; read it through the reader.
    assert satellite_root(project) == satellite_root.__globals__["console_root"]()


def test_13n_a_console_architect_persona_with_a_compose_file_is_a_factory_build(root):
    project = factory_build(root)
    write(project / "blueprints" / "personas" / "CONSOLE_ARCHITECT.md")
    assert satellite_root(project) is None
    assert build_cycle(root, B).next.owner == ARCHITECT


def test_13o_the_givens_are_the_planned_directives_anchors_and_the_brief(root, sat):
    project = satellite_build(root, sat)
    foreman(project, 2)
    sat_gate(sat, "A", gate_text("PASS"))
    brief = write(reports(sat) / f"REVIEW_BRIEF_{B}.md")
    write(sat / ".ai" / "_directives" / "A.golden.md")
    write(sat / ".ai" / "_directives" / "Z.golden.md")
    record = write(reports(sat) / "anchors" / B / "A.json", "{}\n")
    assert stage(build_cycle(root, B), "givens").status == "done"

    record.unlink()
    assert stage(build_cycle(root, B), "givens").evidence == "1 missing"
    assert missing_satellite_givens(B, sat, ["A"]) == [
        f"anchors for A (deltactl eval anchors --directive A --build {B} "
        f"--directives-dir {sat}/.ai/_directives)"
    ]

    write(record, "{}\n")
    brief.unlink()
    assert missing_satellite_givens(B, sat, ["A"]) == [
        f"{sat}/.ai/reports/REVIEW_BRIEF_{B}.md (the Project Architect's review brief)"
    ]


def test_13p_a_whitespace_record_is_no_record(root):
    project = factory_build(root)
    write(project / ".ai" / "source_root", "  \n")
    assert satellite_root(project) is None


# --------------------------------------------------------------------------------------------
# 14, 15, 16 — report names, the warnings record, no directives
# --------------------------------------------------------------------------------------------


def test_14_a_discovered_script_names_the_report_gate_report_id_reads(root):
    stem = "SD_03a_Planning_Engine"
    script = GateScript(path=Path("scripts/verify_sd03a_planning_engine.py"), num=3, suffix="a")
    assert script.report_name == f"GATE_{gate_report_id(stem)}_OPERATOR_PASS.md"
    project = gates_to_check(root, stems=(stem,))
    write(project / ".ai" / "reports" / script.report_name, gate_text("PASS"))
    c = build_cycle(root, B)
    assert stage(c, "gates") == cycle.Stage("gates", "done", "SD03a PASS")


def test_15_the_warnings_record_alone_moves_the_plan_review_to_the_reviewer(root):
    factory_build(root)
    record = write(reports(root) / f"PLAN_WARNINGS_{B}.md")
    c = build_cycle(root, B)
    assert (c.next.owner, c.next.command) == (REVIEWER, f"deltactl session reviewer --plan {B}")
    assert "edited" not in c.next.action
    assert str(record) in stage(c, "plan review").evidence


def test_15_a_record_for_a_longer_build_name_does_not(root):
    factory_build(root)
    write(reports(root) / f"PLAN_WARNINGS_{B}0.md")
    assert build_cycle(root, B).next.owner == ARCHITECT


def test_15_a_satellite_builds_record_in_its_satellite_moves_it(root, sat):
    satellite_build(root, sat)
    write(reports(sat) / f"REVIEW_BRIEF_{B}.md")
    write(reports(sat) / f"PLAN_WARNINGS_{B}.md")
    c = build_cycle(root, B)
    assert c.next.owner == REVIEWER
    assert "edited" not in c.next.action


def test_15_a_satellite_builds_record_at_the_framework_root_does_not(root, sat):
    satellite_build(root, sat)
    write(reports(sat) / f"REVIEW_BRIEF_{B}.md")
    write(reports(root) / f"PLAN_WARNINGS_{B}.md")
    assert build_cycle(root, B).next.owner == PROJECT_ARCHITECT


def test_16_a_build_with_no_plan_overlays_has_no_directives(root):
    gates_to_check(root, stems=())
    c = build_cycle(root, B)
    assert stage(c, "gates") == cycle.Stage("gates", "todo", "no directives")
    assert (c.next.owner, c.next.action) == (INTEGRATION, FACTORY_SPAN)


# --------------------------------------------------------------------------------------------
# 17 — a satellite build's gate reports
# --------------------------------------------------------------------------------------------

SCRIPTED = ("S2", "`run the probe`", "", "OPERATOR")
HAND = ("S3", "`deltactl reap --yes (the Operator, by hand); deltactl reap`", "", "OPERATOR")


def _span(sat):
    return (
        "the §7.2 gate span on the host (preflight, each directive's gate scripts through "
        f"`deltactl gate run`, cleanup), one report per directive at "
        f"{sat}/.ai/reports/GATE_<directive>_{B}.md"
    )


def test_17a_a_pending_operator_row_makes_the_step_the_operators(root, sat):
    gates_to_check(root, sat)
    sat_gate(sat, "A", gate_text("PASS", rows=[("S1", "`a`", "", "PASS"), SCRIPTED]))
    c = build_cycle(root, B)
    assert stage(c, "gates") == cycle.Stage("gates", "todo", "A PASS (1 Operator step(s) pending)")
    assert c.next == cycle.NextStep(
        OPERATOR,
        "the gate span's 1 pending Operator step(s) (A 1): approve them as one block and run "
        "them, then the Project Architect records each in its report; or decline each with a "
        "reason in its report",
        f"DELTA_GATE_OPERATOR=1 deltactl gate run --build {B} --directive A",
        "gates",
    )


def test_17b_a_declined_row_with_no_reason_keeps_the_gates_not_done(root, sat):
    gates_to_check(root, sat)
    sat_gate(sat, "A", gate_text("PASS", rows=[("S2", "`probe`", "—", "DECLINED")]))
    c = build_cycle(root, B)
    assert stage(c, "gates").status == "todo"
    assert c.next.owner == OPERATOR


def test_17c_a_declined_row_with_a_reason_lets_the_gates_be_done(root, sat):
    gates_to_check(root, sat)
    sat_gate(sat, "A", gate_text("PASS", rows=[("S2", "`probe`", "out of scope here", "DECLINED")]))
    assert stage(build_cycle(root, B), "gates") == cycle.Stage("gates", "done", "A PASS")


def test_17d_another_stems_fail_makes_the_step_the_gate_span_not_the_operators(root, sat):
    gates_to_check(root, sat, stems=("A", "B"))
    sat_gate(sat, "A", gate_text("PASS", rows=[SCRIPTED]))
    sat_gate(sat, "B", gate_text("FAIL"))
    c = build_cycle(root, B)
    assert stage(c, "gates").status == "todo"
    assert (c.next.owner, c.next.action) == (PROJECT_ARCHITECT, _span(sat))


def test_17e_an_accepted_fail_lets_the_gates_be_done(root, sat):
    gates_to_check(root, sat)
    sat_gate(sat, "A", gate_text("FAIL", accepted="the flaky probe is known"))
    assert stage(build_cycle(root, B), "gates") == cycle.Stage("gates", "done", "A FAIL (accepted)")


@pytest.mark.parametrize("reason", ["", "-", "—"])
def test_17f_a_fail_with_no_reason_is_still_a_fail(root, sat, reason):
    gates_to_check(root, sat)
    sat_gate(sat, "A", gate_text("FAIL", accepted=reason))
    c = build_cycle(root, B)
    assert stage(c, "gates") == cycle.Stage("gates", "todo", "A FAIL")
    assert (c.next.owner, c.next.action) == (PROJECT_ARCHITECT, _span(sat))


def test_17g_an_accepted_fail_still_waits_on_another_reports_pending_step(root, sat):
    gates_to_check(root, sat, stems=("A", "B"))
    sat_gate(sat, "A", gate_text("FAIL", accepted="known"))
    sat_gate(sat, "B", gate_text("PASS", rows=[SCRIPTED]))
    c = build_cycle(root, B)
    assert stage(c, "gates").evidence == "A FAIL (accepted) · B PASS (1 Operator step(s) pending)"
    assert c.next.command == f"DELTA_GATE_OPERATOR=1 deltactl gate run --build {B} --directive B"


def test_17h_the_accepted_line_on_a_report_with_no_overall_result_accepts_nothing(root, sat):
    gates_to_check(root, sat)
    sat_gate(sat, "A", gate_text(None, accepted="known"))
    c = build_cycle(root, B)
    assert stage(c, "gates") == cycle.Stage("gates", "todo", "A UNREADABLE")
    assert c.next.owner == PROJECT_ARCHITECT


def test_17i_a_hand_run_row_is_the_operators_by_hand(root, sat):
    gates_to_check(root, sat)
    sat_gate(sat, "A", gate_text("PASS", rows=[HAND]))
    c = build_cycle(root, B)
    assert stage(c, "gates") == cycle.Stage("gates", "todo", "A PASS (1 Operator step(s) pending)")
    assert c.next == cycle.NextStep(
        OPERATOR,
        "the gate span's 1 pending Operator step(s) run by hand (A 1): run each, then the "
        "Project Architect records each in its report; or decline each with a reason in its "
        "report",
        "deltactl reap --yes",
        "gates",
    )


def test_17j_a_scripted_row_comes_first_then_the_hand_run_commands(root, sat):
    gates_to_check(root, sat, stems=("A", "B"))
    hand_b = ("S9", "`deltactl gate cleanup --yes (the Operator, by hand)`", "", "OPERATOR")
    sat_gate(sat, "A", gate_text("PASS", rows=[SCRIPTED, HAND]))
    sat_gate(sat, "B", gate_text("PASS", rows=[hand_b]))
    step = build_cycle(root, B).next
    assert step.command == f"DELTA_GATE_OPERATOR=1 deltactl gate run --build {B} --directive A"
    assert step.action.startswith("the gate span's 1 pending Operator step(s) (A 1): ")

    recorded = ("S2", "`run the probe`", "", "PASS")
    sat_gate(sat, "A", gate_text("PASS", rows=[recorded, HAND]))
    step = build_cycle(root, B).next
    assert step.command == "deltactl reap --yes; deltactl gate cleanup --yes"
    assert step.action.startswith("the gate span's 2 pending Operator step(s) run by hand (A 1, B 1): ")


def test_17k_two_stems_scripted_rows_are_one_rerun_in_planned_order(root, sat):
    gates_to_check(root, sat, stems=("A", "B"))
    sat_gate(sat, "B", gate_text("PASS", rows=[SCRIPTED]))
    sat_gate(sat, "A", gate_text("PASS", rows=[SCRIPTED]))
    step = build_cycle(root, B).next
    assert step.command == f"DELTA_GATE_OPERATOR=1 deltactl gate run --build {B} --directive A B"
    assert "(A 1, B 1)" in step.action


# --------------------------------------------------------------------------------------------
# 18, 19, 20 — a scoped build's rerun gates
# --------------------------------------------------------------------------------------------


def scope(project: Path, text) -> None:
    path = project / ".ai" / "SCOPE.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text, encoding="utf-8")


def test_18_a_satellite_rerun_stem_is_gated_and_marked(root, sat):
    project = gates_to_check(root, sat, stems=("P",))
    sat_gate(sat, "P", gate_text("PASS"))
    scope(project, '{"gates_rerun": ["Q"]}')
    c = build_cycle(root, B)
    assert stage(c, "gates") == cycle.Stage("gates", "todo", f"P PASS · Q missing{RERUN}")
    assert (c.next.owner, c.next.action) == (PROJECT_ARCHITECT, _span(sat))
    sat_gate(sat, "Q", gate_text("PASS"))
    assert stage(build_cycle(root, B), "gates") == cycle.Stage("gates", "done", f"P PASS · Q PASS{RERUN}")


def test_18_a_planned_stem_rerun_is_gated_once_unmarked(root, sat):
    project = gates_to_check(root, sat, stems=("P",))
    sat_gate(sat, "P", gate_text("PASS"))
    scope(project, '{"gates_rerun": ["P"]}')
    assert stage(build_cycle(root, B), "gates") == cycle.Stage("gates", "done", "P PASS")


@pytest.mark.parametrize("text", [None, '{"gates_rerun": [], "changed": ["X"]}'])
def test_19_no_rerun_scope_reads_as_the_build_without_the_rule(root, text):
    project = gates_to_check(root, stems=(SD,))
    factory_gate(project, SD, gate_text("PASS"))
    baseline = stage(build_cycle(root, B), "gates")
    assert baseline == cycle.Stage("gates", "done", "SD01 PASS")
    if text is not None:
        scope(project, text)
    assert stage(build_cycle(root, B), "gates") == baseline
    factory_gate(project, SD, gate_text("FAIL"))
    failing = stage(build_cycle(root, B), "gates")
    assert failing == cycle.Stage("gates", "todo", "SD01 FAIL")


@pytest.mark.parametrize(
    ("text", "why"),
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
def test_20_an_ill_formed_scope_keeps_the_gates_not_done_and_next_exits_zero(root, text, why):
    project = gates_to_check(root, stems=(SD,))
    factory_gate(project, SD, gate_text("PASS"))
    scope(project, text)
    c = build_cycle(root, B)
    assert stage(c, "gates") == cycle.Stage("gates", "todo", f".ai/SCOPE.json ill-formed: {why}")
    assert c.next.stage == "gates"
    out = io.StringIO()
    assert cmd_next(root, B, out=out) == 0
    assert f"  [todo] gates  .ai/SCOPE.json ill-formed: {why}" in out.getvalue()


def test_23_a_factory_rerun_gate_is_read_by_its_report_id(root):
    project = gates_to_check(root, stems=("SD_01_X",))
    factory_gate(project, "SD_01_X", gate_text("PASS"))
    scope(project, '{"gates_rerun": ["SD_02_Y"]}')
    c = build_cycle(root, B)
    assert stage(c, "gates") == cycle.Stage("gates", "todo", f"SD01 PASS · SD02 missing{RERUN}")
    assert (c.next.owner, c.next.action) == (INTEGRATION, FACTORY_SPAN)
    factory_gate(project, "SD_02_Y", gate_text("PASS"))
    assert stage(build_cycle(root, B), "gates") == cycle.Stage(
        "gates", "done", f"SD01 PASS · SD02 PASS{RERUN}"
    )


def test_24_the_planned_stems_alone_decide_no_directives(root):
    project = gates_to_check(root, stems=())
    scope(project, f'{{"gates_rerun": ["{SD}"]}}')
    factory_gate(project, SD, gate_text("PASS"))
    c = build_cycle(root, B)
    assert stage(c, "gates") == cycle.Stage("gates", "todo", "no directives")
    assert (c.next.owner, c.next.action) == (INTEGRATION, FACTORY_SPAN)


def test_25_a_factory_accepted_fail_is_done(root):
    project = gates_to_check(root, stems=("SD_01_X",))
    factory_gate(project, "SD_01_X", gate_text("FAIL", accepted="the probe is known flaky"))
    assert stage(build_cycle(root, B), "gates") == cycle.Stage("gates", "done", "SD01 FAIL (accepted)")


def test_25_a_factory_fail_with_the_reason_dash_is_not_done(root):
    project = gates_to_check(root, stems=("SD_01_X",))
    factory_gate(project, "SD_01_X", gate_text("FAIL", accepted="-"))
    c = build_cycle(root, B)
    assert stage(c, "gates").status == "todo"
    assert (c.next.owner, c.next.action) == (INTEGRATION, FACTORY_SPAN)


def test_25_the_accepted_line_with_no_overall_result_is_not_done(root):
    project = gates_to_check(root, stems=("SD_01_X",))
    factory_gate(project, "SD_01_X", gate_text(None, accepted="known"))
    c = build_cycle(root, B)
    assert stage(c, "gates").status == "todo"
    assert (c.next.owner, c.next.action) == (INTEGRATION, FACTORY_SPAN)


# --------------------------------------------------------------------------------------------
# 21 — promoted, released, published
# --------------------------------------------------------------------------------------------


def promote_sat(root, sat):
    close_satellite(root, sat)
    return trailer_commit(sat, f"Promoted-Build: {B}", subject=f"promote {B}")


def release(sat, promo, tag: str | None = "v1.0.0", trailer: str | None = None) -> str:
    git(sat, "checkout", "-q", "-b", "release")
    rel = trailer_commit(sat, f"Promotion-Commit: {trailer or promo}", subject="release")
    if tag:
        git(sat, "tag", tag)
    git(sat, "checkout", "-q", "main")
    return rel


RELEASED_ACTION = (
    "{b} is released ({r}): publish it to the release remote (its dry run first), or plan the "
    "next build (a publish made from another clone shows here after `git fetch`)"
)


def test_21a_a_promoted_satellite_build_gains_the_promoted_stage(root, sat):
    promo = promote_sat(root, sat)
    c = build_cycle(root, B)
    assert c.stages[-1] == cycle.Stage("promoted", "done", f"Promoted-Build: {B} ({promo[:12]})")
    assert c.next == cycle.NextStep(
        PROJECT_ARCHITECT,
        f"{B} is promoted ({promo[:12]}): the repository's own check on the promoted tree, then "
        "release it (its dry run first), or plan the next build",
        f"deltactl promote release --tag <tag> --repo {sat} --dry-run",
        "promoted",
    )


def test_21b_a_longer_build_name_does_not_promote(root, sat):
    close_satellite(root, sat)
    trailer_commit(sat, f"Promoted-Build: {B}0")
    c = build_cycle(root, B)
    assert c.next.stage == "closed"
    assert "promoted" not in [s.name for s in c.stages]


def test_21c_a_release_on_another_branch_adds_the_released_stage(root, sat):
    promo = promote_sat(root, sat)
    rel = release(sat, promo)
    c = build_cycle(root, B)
    assert c.stages[-1] == cycle.Stage("released", "done", f"{rel[:12]} v1.0.0")
    assert c.next == cycle.NextStep(
        OPERATOR,
        RELEASED_ACTION.format(b=B, r=rel[:12]),
        f"deltactl promote publish --tag v1.0.0 --remote <release remote> --repo {sat} --dry-run",
        "released",
    )
    assert c.next.action.endswith(" (a publish made from another clone shows here after `git fetch`)")


def test_21d_an_untagged_release(root, sat):
    promo = promote_sat(root, sat)
    rel = release(sat, promo, tag=None)
    c = build_cycle(root, B)
    assert c.stages[-1].evidence == f"{rel[:12]} untagged"
    assert "--tag <tag>" in c.next.command


def test_21e_a_release_naming_another_promotion_does_not_count(root, sat):
    promo = promote_sat(root, sat)
    release(sat, promo, trailer="0" * 40)
    c = build_cycle(root, B)
    assert c.next.stage == "promoted"
    assert c.stages[-1].name == "promoted"


def test_21f_a_factory_build_promoted_in_its_framework_root(root):
    close_factory(root)
    promo = trailer_commit(root, f"Promoted-Build: {B}", subject="promote framework")
    c = build_cycle(root, B)
    assert c.stages[-1] == cycle.Stage("promoted", "done", f"Promoted-Build: {B} ({promo[:12]})")
    assert (c.next.owner, c.next.stage) == (ARCHITECT, "promoted")
    assert c.next.command == f"deltactl promote release --tag <tag> --repo {root} --dry-run"


def test_21g_a_root_whose_main_holds_a_promotion_promotes_in_place(root):
    trailer_commit(root, "Promoted-Build: b0", subject="an earlier promotion")
    close_factory(root)
    c = build_cycle(root, B)
    assert c.next == cycle.NextStep(
        OPERATOR,
        f"the cycle is closed: promote the build into the framework repository {root} (its dry "
        "run, then without --dry-run), or plan the next build",
        f"deltactl promote framework --build {B} --dry-run",
        "closed",
    )


def test_21h_a_promotion_off_the_first_parent_line_does_not(root):
    git(root, "checkout", "-q", "-b", "side")
    trailer_commit(root, "Promoted-Build: b0", subject="a promotion on a side branch")
    git(root, "checkout", "-q", "main")
    git(root, "merge", "--no-ff", "-q", "side", "-m", "merge side")
    close_factory(root)
    c = build_cycle(root, B)
    assert c.next.command == f"deltactl promote build --from data/{B} --to <new framework root>"


def publish_setup(root, sat, manifest: str | None = '[satellite]\nthreshold = "t"\n'):
    promo = promote_sat(root, sat)
    rel = release(sat, promo)
    if manifest is not None:
        write(sat / "hard-assets.toml", manifest)
    git(sat, "remote", "add", "public", str(sat.parent / "public.git"))
    return promo, rel


def test_21i_a_remotes_published_branch_at_the_release_adds_published(root, sat):
    _promo, rel = publish_setup(root, sat)
    assert build_cycle(root, B).next.stage == "released"
    git(sat, "update-ref", "refs/remotes/public/release", rel)
    c = build_cycle(root, B)
    assert c.stages[-1] == cycle.Stage(
        "published", "done", f"refs/remotes/public/release ({rel[:12]})"
    )
    assert c.next == cycle.NextStep(
        OPERATOR,
        f"{B} is published (refs/remotes/public/release): the cycle is complete, plan the next build",
        None,
        "published",
    )


def test_21j_the_ref_at_a_descendant_of_the_release_reads_published(root, sat):
    _promo, rel = publish_setup(root, sat)
    git(sat, "checkout", "-q", "release")
    child = trailer_commit(sat, subject="after the release")
    git(sat, "checkout", "-q", "main")
    git(sat, "update-ref", "refs/remotes/public/release", child)
    c = build_cycle(root, B)
    assert c.stages[-1] == cycle.Stage(
        "published", "done", f"refs/remotes/public/release ({child[:12]})"
    )


def test_21k_refs_before_the_release_on_another_branch_or_not_a_remote_keep_released(root, sat):
    promo, rel = publish_setup(root, sat)
    git(sat, "update-ref", "refs/remotes/public/release", promo)
    git(sat, "update-ref", "refs/remotes/public/main", rel)
    git(sat, "update-ref", "refs/remotes/x/release", rel)
    c = build_cycle(root, B)
    assert c.stages[-1].name == "released"
    assert c.next.command.startswith("deltactl promote publish --tag v1.0.0")


def test_21l_the_manifests_published_branch_names_the_ref(root, sat):
    _promo, rel = publish_setup(
        root, sat, manifest='[satellite]\nthreshold = "t"\npublished_branch = "main"\n'
    )
    git(sat, "update-ref", "refs/remotes/public/release", rel)
    assert build_cycle(root, B).stages[-1].name == "released"
    git(sat, "update-ref", "refs/remotes/public/main", rel)
    c = build_cycle(root, B)
    assert c.stages[-1] == cycle.Stage("published", "done", f"refs/remotes/public/main ({rel[:12]})")


@pytest.mark.parametrize(
    "manifest", [None, "this is [ not toml\n", '[satellite]\nbranch = "work"\n'],
    ids=["no-manifest", "not-toml", "no-threshold"],
)
def test_21m_a_manifest_absent_or_refused_keeps_released(root, sat, manifest):
    _promo, rel = publish_setup(root, sat, manifest=manifest)
    git(sat, "update-ref", "refs/remotes/public/release", rel)
    c = build_cycle(root, B)
    assert c.stages[-1].name == "released"
    assert c.next.stage == "released"


# --------------------------------------------------------------------------------------------
# 22 — render names the Operator by value
# --------------------------------------------------------------------------------------------


def test_22_render_names_the_operator_and_the_init_command(root):
    lines = render(build_cycle(root, B))
    assert lines[0] == f"=== deltactl next — {B}"
    assert lines[1] == f"  [todo] scaffold  no data/{B}/.git"
    index = next(i for i, line in enumerate(lines) if line.startswith("Next — "))
    assert lines[index].startswith("Next — Operator: ")
    assert lines[index + 1] == f"  deltactl init {B}"
    assert index + 2 == len(lines)


def test_render_omits_the_command_line_when_there_is_none():
    c = cycle.Cycle(B, (cycle.Stage("published", "done", "ref (abc)"),),
                    cycle.NextStep(OPERATOR, "done", None, "published"))
    assert render(c) == [
        f"=== deltactl next — {B}",
        "  [done] published  ref (abc)",
        "Next — Operator: done",
    ]
