"""`deltactl session <role>`: DeltaConsoleCycle §4.2 cases 1-34 and the open roles' 1-4.

Every repository is synthetic and local, and `claude` is a stub that records its runs.
"""

import json
import os
import sys

import pytest

from delta_console import cli, cycle, roles, session, workflows
from delta_console.cli import main
from delta_console.commands import cycle as cycle_command
from delta_console.framework import SHELL_GUARD_VAR
from tests.gitrepo import commit_file, init_repo
from tests.test_cycle import World

_CODING = "CLAUDE_CODING_AGENT.md"
_FILES = {
    "architect": "FRAMEWORK_ARCHITECT.md",
    "reviewer": "ADVERSARIAL_REVIEWER.md",
    "integration": "INTEGRATION_ENGINEER.md",
    "coding": _CODING,
}
_HINT_LINE = (
    "For a satellite's Project Architect: --project <satellite checkout>, or --build "
    "<satellite build>"
)


def _text(role):
    return f"# the {role} persona\nby value — {role}\n"


class Claude:
    """The stub `claude` on PATH, and what it was run with."""

    def __init__(self, record):
        self.record = record

    def runs(self):
        if not self.record.exists():
            return []
        return [json.loads(line) for line in self.record.read_text().splitlines()]


@pytest.fixture(autouse=True)
def claude(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    record = tmp_path / "claude_runs.jsonl"
    stub = bin_dir / "claude"
    stub.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "run = {'argv': sys.argv[1:], 'cwd': os.getcwd(), 'env': dict(os.environ)}\n"
        f"with open({str(record)!r}, 'a') as handle:\n"
        "    handle.write(json.dumps(run) + '\\n')\n"
        "sys.exit(int(os.environ.get('STUB_CLAUDE_EXIT', '0')))\n"
    )
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return Claude(record)


@pytest.fixture(autouse=True)
def _cwd(tmp_path, monkeypatch):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setattr(workflows, "NEXT_REPORT", None)


def _persona(tree, name, text):
    path = tree / "blueprints" / "personas" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _world(tmp_path, *, satellite=False):
    world = World(tmp_path, satellite=satellite)
    for role, name in _FILES.items():
        _persona(world.root, name, _text(role))
    if satellite:
        _persona(world.sat, "PROJECT_ARCHITECT.md", _text("project architect"))
    return world


def _checkout(tmp_path, *names, directory="checkout"):
    checkout = tmp_path / directory
    checkout.mkdir(parents=True, exist_ok=True)
    for name in names:
        _persona(checkout, name, f"# {name} of the checkout\n")
    return checkout


def _main(root, *argv):
    return main(["session", *argv, "--framework-root", str(root)])


def _started(claude, root, *argv):
    """Run a session that must start; return what `claude` was run with."""
    before = len(claude.runs())
    assert _main(root, *argv) == 0
    runs = claude.runs()
    assert len(runs) == before + 1
    return runs[-1]


def _refused(claude, capsys, root, *argv):
    """Run a session that must be refused with exit 2 and no run; return its stderr."""
    capsys.readouterr()
    before = len(claude.runs())
    assert _main(root, *argv) == 2
    assert len(claude.runs()) == before
    return capsys.readouterr().err


def _persona_argv(text):
    return ["--append-system-prompt", text]


def _step(build, stage, action):
    return f"Build {build} (data/{build}), stage '{stage}'. Your step: {action}."


def _refusal_lines(world, owner):
    step = world.next()
    return (
        f"the next step on {world.build} is not the {owner}'s:\n"
        f"  Next — {step.owner}: {step.action}\n"
        f"    {step.command}\n"
    )


def _reviewed_and_dispositioned(world):
    """A plan review older than the hand-edit that answered it: the run is next."""
    os.utime(world.review(), (0, 0))
    world.hand_edit()


def _on_gates(world, *stems):
    """Planned and built: the gate span is next."""
    world.built(*stems)
    return world


# --- The helpers' home ----------------------------------------------------------------------------


def test_every_role_helper_is_defined_in_roles_alone():
    helpers = [
        "is_open_role", "_near_builtin", "project_persona", "offered_roles", "_open_role_checkout",
        "refuse_project", "session_satellite", "reviewed_satellite", "persona_path",
        "available_roles", "session_cwd", "session_env", "session_argv", "session_banner",
        "_report_path", "review_brief", "plan_review_prompt", "satellite_plan_review_prompt",
        "review_prompt", "satellite_review_prompt", "step_prompt", "session_stage_prompt",
    ]  # fmt: skip
    for name in helpers:
        assert getattr(roles, name).__module__ == "delta_console.roles", name
        for module in (cli, session, cycle_command):
            found = getattr(module, name, None)
            assert found is None or found.__module__ == "delta_console.roles", (module, name)
    assert cycle_command._cmd_session.__module__ == "delta_console.commands.cycle"


# --- (1)-(11) -------------------------------------------------------------------------------------


@pytest.mark.parametrize(("model", "tail"), [(None, []), ("m-1", ["--model", "m-1"])])
def test_01_the_argv_with_and_without_a_model(tmp_path, model, tail):
    _persona(tmp_path, "FRAMEWORK_ARCHITECT.md", "the text\n")

    argv = roles.session_argv(tmp_path, "architect", model=model)

    assert argv == ["claude", "--append-system-prompt", "the text\n", *tail]


def test_02_a_missing_persona_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        roles.session_argv(tmp_path, "architect")


def test_03_a_role_the_tree_does_not_ship(tmp_path, claude, capsys):
    world = _world(tmp_path)
    missing = world.root / "blueprints" / "personas" / "ADVERSARIAL_REVIEWER.md"
    missing.unlink()

    error = _refused(claude, capsys, world.root, "reviewer")

    assert "'reviewer'" in error and str(missing) in error
    assert "Roles available here: architect, coding, integration" in error


@pytest.mark.parametrize("role", ["architect", "reviewer"])
def test_04_a_parent_role_runs_at_the_framework_root(tmp_path, claude, role):
    world = _world(tmp_path)

    run = _started(claude, world.root, role)

    assert run["cwd"] == str(world.root)
    assert run["argv"] == _persona_argv(_text(role))


def test_05_an_unknown_role_without_a_project(tmp_path, claude, capsys):
    world = _world(tmp_path)

    error = _refused(claude, capsys, world.root, "gardener")

    assert "architect, coding, integration, reviewer" in error
    assert "--project" in error


def test_07_a_target_role_runs_in_the_build_with_the_roots_persona(tmp_path, claude):
    world = _world(tmp_path)
    _persona(world.project, "INTEGRATION_ENGINEER.md", "the build's own copy\n")

    run = _started(claude, world.root, "integration", "--build", "b1", "--ad-hoc")

    assert run["cwd"] == str(world.project)
    assert run["argv"] == _persona_argv(_text("integration"))


def test_09_a_target_role_without_a_build(tmp_path, claude, capsys):
    world = _world(tmp_path)

    error = _refused(claude, capsys, world.root, "integration")

    assert "requires --build <build>" in error


@pytest.mark.parametrize("role", ["reviewer", "integration", "coding"])
def test_09_a_builds_name_given_as_a_project(tmp_path, claude, capsys, role):
    world = _world(tmp_path)

    error = _refused(claude, capsys, world.root, role, "--project", "b1")

    assert "did you mean --build b1?" in error


@pytest.mark.parametrize("role", ["reviewer", "integration", "coding"])
def test_09_a_checkout_given_as_a_project(tmp_path, claude, capsys, role):
    world = _world(tmp_path)
    checkout = _checkout(tmp_path)

    error = _refused(claude, capsys, world.root, role, "--project", str(checkout))

    assert "takes no --project" in error


@pytest.mark.parametrize("role", ["architect", "reviewer", "integration", "coding"])
def test_09_a_missing_build(tmp_path, claude, capsys, role):
    world = _world(tmp_path)

    error = _refused(claude, capsys, world.root, role, "--build", "nothing")

    assert str(world.root / "data" / "nothing") in error


def test_10_coding_runs_at_the_root_or_in_a_build(tmp_path, claude):
    world = _world(tmp_path)
    _persona(world.project, _CODING, "the build's agent\n")

    assert _started(claude, world.root, "coding")["cwd"] == str(world.root)
    assert _started(claude, world.root, "coding", "--build", "b1")["cwd"] == str(world.project)


@pytest.mark.parametrize(
    ("argv", "guard"),
    [
        (["architect"], "off"),
        (["reviewer"], "off"),
        (["integration", "--build", "b1", "--ad-hoc"], None),
        (["coding"], None),
    ],
)
def test_11_the_shell_guard(tmp_path, claude, capsys, monkeypatch, argv, guard):
    world = _world(tmp_path)
    monkeypatch.setenv(SHELL_GUARD_VAR, "off")
    monkeypatch.setenv("SOME_OTHER_VARIABLE", "passes through")
    host = {name: value for name, value in os.environ.items() if name != SHELL_GUARD_VAR}

    env = _started(claude, world.root, *argv)["env"]

    assert env.get(SHELL_GUARD_VAR) == guard
    assert {name: env.get(name) for name in host} == host
    state = "shell guard off" if guard else "shell guard on"
    assert state in capsys.readouterr().err


def test_the_session_exits_with_claudes_code(tmp_path, claude, monkeypatch):
    world = _world(tmp_path)
    monkeypatch.setenv("STUB_CLAUDE_EXIT", "7")

    assert _main(world.root, "architect") == 7
    assert len(claude.runs()) == 1


# --- 12-16: the stages ----------------------------------------------------------------------------


def test_12_a_plan_review_of_a_missing_build(tmp_path, claude, capsys):
    world = _world(tmp_path)

    error = _refused(claude, capsys, world.root, "reviewer", "--plan", "nothing")

    assert str(world.root / "data" / "nothing") in error


def test_12_a_plan_review_of_a_build_with_no_plan(tmp_path, claude, capsys):
    world = _world(tmp_path)

    assert "no plan" in _refused(claude, capsys, world.root, "reviewer", "--plan", "b1")


@pytest.mark.parametrize(
    ("role", "fragment"),
    [
        ("architect", "the 'reviewer' role"),
        ("integration", "requires --build"),  # its directory is refused before its stage
        ("coding", "the 'reviewer' role"),
    ],
)
def test_12_a_plan_review_is_the_reviewers(tmp_path, claude, capsys, role, fragment):
    world = _world(tmp_path)
    world.plan()

    assert fragment in _refused(claude, capsys, world.root, role, "--plan", "b1")
    with pytest.raises(ValueError, match="the 'reviewer' role"):
        roles.session_stage_prompt(world.root, role, plan="b1")


def test_12_a_plan_review_of_a_finished_build(tmp_path, claude, capsys):
    world = _world(tmp_path)
    world.plan(milestones=2)
    world.state(2)

    error = _refused(claude, capsys, world.root, "reviewer", "--plan", "b1")

    assert "deltactl session reviewer --build b1" in error


def test_12_a_plan_review_of_a_build_started_and_short(tmp_path, claude, capsys):
    world = _world(tmp_path)
    world.plan(milestones=2)
    world.state(1)

    error = _refused(claude, capsys, world.root, "reviewer", "--plan", "b1")

    assert "deltactl session reviewer --build b1" in error


def test_12_a_plan_review_starts_on_a_plan_and_never_names_a_taken_report(tmp_path, claude):
    world = _world(tmp_path)
    world.plan()
    reports = world.root / ".ai" / "reports"

    run = _started(claude, world.root, "reviewer", "--plan", "b1")
    assert run["argv"][-1] == (
        "Mode 1 plan review of b1 (data/b1): its synthesized milestones, before the build. Write "
        f"the report to {reports / 'AR_MODE1_PREREVIEW_b1.md'}."
    )

    world.put(reports / "AR_MODE1_PREREVIEW_b1.md")
    world.put(reports / "AR_MODE1_PREREVIEW_b1_r2.md")
    run = _started(claude, world.root, "reviewer", "--plan", "b1")
    assert run["argv"][-1].endswith(f"to {reports / 'AR_MODE1_PREREVIEW_b1_r3.md'}.")


def test_13_the_architect_starts_only_on_its_own_step(tmp_path, claude, capsys):
    world = _world(tmp_path, satellite=True)
    world.plan("Alpha")
    _reviewed_and_dispositioned(world)
    assert world.next().owner == "Operator"

    error = _refused(claude, capsys, world.root, "architect", "--build", "b1")
    assert _refusal_lines(world, "Project Architect") in error

    world.state(0, operator_review={"milestone": 1, "summary": "look"})
    run = _started(claude, world.root, "architect", "--build", "b1")
    assert run["argv"][-1] == roles.step_prompt(world.cycle())


def test_14_a_bare_reviewer_with_a_review_due(tmp_path, claude, capsys):
    world = _world(tmp_path)
    world.built()
    world.report()
    world.givens()
    session.save_session({"project": "b1", "thread": None, "directive": None})

    error = _refused(claude, capsys, world.root, "reviewer")
    assert "deltactl session reviewer --build b1" in error and "--ad-hoc" in error

    run = _started(claude, world.root, "reviewer", "--ad-hoc")
    assert run["argv"] == _persona_argv(_text("reviewer"))

    world.review("AR_MODE2_BUILDREVIEW")
    run = _started(claude, world.root, "reviewer")
    assert run["argv"] == _persona_argv(_text("reviewer"))


def test_15_plan_with_build_exits_at_parse(tmp_path, claude):
    world = _world(tmp_path)

    with pytest.raises(SystemExit) as exit_info:
        _main(world.root, "reviewer", "--plan", "b1", "--build", "b1")

    assert exit_info.value.code == 2
    assert claude.runs() == []


@pytest.mark.parametrize(
    "argv",
    [
        ["reviewer", "--plan", "b1", "--ad-hoc"],
        ["reviewer", "--build", "b1", "--ad-hoc"],
        ["architect", "--build", "b1", "--ad-hoc"],
    ],
)
def test_15_ad_hoc_starts_no_stage(tmp_path, claude, capsys, argv):
    world = _world(tmp_path)
    world.plan()

    assert "--ad-hoc starts no stage" in _refused(claude, capsys, world.root, *argv)


@pytest.mark.parametrize("role", ["integration", "coding"])
def test_15_ad_hoc_in_a_build_starts_bare(tmp_path, claude, role):
    world = _world(tmp_path)
    _persona(world.project, _CODING, _text("coding"))

    run = _started(claude, world.root, role, "--build", "b1", "--ad-hoc")

    assert run["cwd"] == str(world.project)
    assert run["argv"] == _persona_argv(_text(role))


def test_16_integration_waits_for_the_gates_stage(tmp_path, claude, capsys):
    world = _world(tmp_path)
    world.plan()

    error = _refused(claude, capsys, world.root, "integration", "--build", "b1")
    expected = _refusal_lines(world, "Integration Engineer")
    assert f"{expected}For other integration work, pass --ad-hoc.\n" in error

    run = _started(claude, world.root, "integration", "--build", "b1", "--ad-hoc")
    assert run["argv"] == _persona_argv(_text("integration"))

    world.state(1)
    run = _started(claude, world.root, "integration", "--build", "b1")
    assert run["argv"][-1] == _step(
        "b1", "gates", "the §7.2 gate span (preflight, every directive's gate, cleanup)"
    )


# --- 17: a satellite build ------------------------------------------------------------------------


def test_17a_the_project_architect_on_a_satellite_build(tmp_path, claude, capsys):
    world = _world(tmp_path, satellite=True)
    world.plan("Alpha")
    _reviewed_and_dispositioned(world)
    assert world.next().owner == "Operator"

    error = _refused(claude, capsys, world.root, "architect", "--build", "b1")
    assert _refusal_lines(world, "Project Architect") in error

    world.state(1)
    run = _started(claude, world.root, "architect", "--build", "b1")
    assert run["cwd"] == str(world.sat)
    assert run["argv"] == [
        *_persona_argv(_text("project architect")),
        roles.step_prompt(world.cycle()),
    ]


def test_17b_integration_on_a_satellite_build(tmp_path, claude, capsys):
    world = _on_gates(_world(tmp_path, satellite=True), "Alpha")

    error = _refused(claude, capsys, world.root, "integration", "--build", "b1")

    assert "deltactl session architect --build b1" in error


def test_17c_a_satellite_builds_review_needs_its_givens(tmp_path, claude, capsys):
    world = _on_gates(_world(tmp_path, satellite=True), "Alpha", "Beta")
    world.golden("Alpha")
    brief = world.reports / "REVIEW_BRIEF_b1.md"

    error = _refused(claude, capsys, world.root, "reviewer", "--build", "b1")
    assert error == (
        "error: the Mode 2 review of b1 lacks its givens:\n"
        f"  {brief} (the Project Architect's review brief)\n"
        "  anchors for Alpha (deltactl eval anchors --directive Alpha --build b1 "
        f"--directives-dir {world.sat}/.ai/_directives)\n"
    )

    world.brief()
    world.anchors("Alpha")
    world.report("Alpha")
    world.report("Beta")
    world.commit(world.sat)
    assert world.next().command == "deltactl session reviewer --build b1"
    first = world.review("AR_MODE2_BUILDREVIEW")

    run = _started(claude, world.root, "reviewer", "--build", "b1")

    assert first.exists()
    assert run["cwd"] == str(world.root)
    assert _text("reviewer") in run["argv"]
    reports = f"{world.sat}/.ai/reports"
    assert run["argv"][-1] == (
        f"Mode 2 build review of b1 ({world.root}/data/b1), a build of the satellite {world.sat}. "
        f"Read the brief {brief} first. The directives are in {world.sat}/.ai/_directives, the "
        f"anchor records in {reports}/anchors/b1, and the gate reports are "
        f"{reports}/GATE_<directive>_b1.md. Write the report to "
        f"{reports}/AR_MODE2_BUILDREVIEW_b1_r2.md."
    )


def test_17d_a_satellite_builds_plan_review(tmp_path, claude, capsys):
    world = _world(tmp_path, satellite=True)
    world.plan("Alpha")
    brief = world.reports / "REVIEW_BRIEF_b1.md"

    assert str(brief) in _refused(claude, capsys, world.root, "reviewer", "--plan", "b1")

    world.brief()
    world.commit(world.sat)
    world.review()
    for name in ("AR_MODE1_PREREVIEW_b1.md", "AR_MODE1_PREREVIEW_b1_r2.md"):
        world.put(world.root / ".ai" / "reports" / name)

    run = _started(claude, world.root, "reviewer", "--plan", "b1")

    assert run["cwd"] == str(world.root)
    assert _text("reviewer") in run["argv"]
    assert run["argv"][-1] == (
        f"Mode 1 plan review of b1 ({world.root}/data/b1), a build of the satellite {world.sat}: "
        f"its synthesized milestones, before the build. Read the brief {brief} first. The "
        f"directives are in {world.sat}/.ai/_directives. Write the report to "
        f"{world.sat}/.ai/reports/AR_MODE1_PREREVIEW_b1_r2.md."
    )


def test_17e_a_satellite_build_with_no_plan(tmp_path, claude, capsys):
    world = _world(tmp_path, satellite=True)

    assert "no plan" in _refused(claude, capsys, world.root, "reviewer", "--plan", "b1")


def test_17e_a_satellite_build_that_has_started(tmp_path, claude, capsys):
    world = _on_gates(_world(tmp_path, satellite=True), "Alpha")

    error = _refused(claude, capsys, world.root, "reviewer", "--plan", "b1")

    assert "deltactl session reviewer --build b1" in error


def test_17f_the_architect_records_a_hand_run_step(tmp_path, claude, capsys):
    world = _on_gates(_world(tmp_path, satellite=True), "Alpha")
    hand = ("h1", "`make it (the Operator, by hand)`", "", "OPERATOR")
    report = world.report("Alpha", rows=[hand])

    run = _started(claude, world.root, "architect", "--build", "b1")
    assert run["argv"][-1] == _step(
        "b1",
        "gates",
        f"record the Operator's results in {report} (step(s) h1): ask the Operator for each, and "
        "keep the row of one not done OPERATOR, with why in its evidence",
    )

    world.report("Alpha", rows=[hand, ("s1", "`run s1`", "", "OPERATOR")])
    error = _refused(claude, capsys, world.root, "architect", "--build", "b1")
    assert "is not the Project Architect's" in error and "Next — Operator:" in error


# --- 18: the architect between builds -------------------------------------------------------------


def test_18a_a_bare_architect_is_the_framework_architect(tmp_path, claude):
    world = _world(tmp_path, satellite=True)

    run = _started(claude, world.root, "architect")

    assert run["cwd"] == str(world.root)
    assert run["argv"] == _persona_argv(_text("architect"))


def test_18b_a_satellite_by_its_absolute_path(tmp_path, claude):
    world = _world(tmp_path, satellite=True)

    run = _started(claude, world.root, "architect", "--project", str(world.sat))

    assert run["cwd"] == str(world.sat)
    assert run["argv"] == _persona_argv(_text("project architect"))


def test_18c_a_satellite_by_its_home_path(tmp_path, claude, monkeypatch):
    world = _world(tmp_path, satellite=True)
    monkeypatch.setenv("HOME", str(tmp_path))

    run = _started(claude, world.root, "architect", "--project", "~/sat")

    assert run["cwd"] == str(world.sat)
    assert run["argv"] == _persona_argv(_text("project architect"))


def test_18d_a_builds_path_has_no_project_architect(tmp_path, claude, capsys):
    world = _world(tmp_path)

    error = _refused(claude, capsys, world.root, "architect", "--project", str(world.project))

    assert "PROJECT_ARCHITECT.md" in error


def test_18d_a_builds_name_as_a_project(tmp_path, claude, capsys):
    world = _world(tmp_path)

    error = _refused(claude, capsys, world.root, "architect", "--project", "b1")

    assert "did you mean --build b1?" in error


def test_18e_project_with_build(tmp_path, claude, capsys):
    world = _world(tmp_path, satellite=True)

    error = _refused(
        claude, capsys, world.root, "architect", "--project", str(world.sat), "--build", "b1"
    )

    assert "not both" in error


def test_18f_console_is_not_a_role(tmp_path, claude, capsys):
    world = _world(tmp_path)

    error = _refused(claude, capsys, world.root, "console")

    assert "'console' is not a built-in role" in error
    assert "architect, coding, integration, reviewer" in error


# --- 19: the build review's givens ----------------------------------------------------------------


def test_19a_a_review_with_no_givens(tmp_path, claude, capsys):
    world = _world(tmp_path)
    world.golden("SD_01_x")
    world.golden("SD_02_y")

    error = _refused(claude, capsys, world.root, "reviewer", "--build", "b1")

    assert "PRECONDITIONS_b1.md" in error
    for stem in ("SD_01_x", "SD_02_y"):
        assert f"deltactl eval anchors --directive {stem} --build b1" in error


def test_19b_a_review_with_a_record_absent(tmp_path, claude, capsys):
    world = _world(tmp_path)
    world.golden("SD_01_x")
    world.put(world.root / ".ai" / "reports" / "PRECONDITIONS_b1.md")
    world.commit(world.root)

    error = _refused(claude, capsys, world.root, "reviewer", "--build", "b1")

    assert "anchors for SD_01_x" in error


def test_19c_a_review_with_its_givens(tmp_path, claude):
    world = _world(tmp_path)
    world.givens()

    run = _started(claude, world.root, "reviewer", "--build", "b1")

    reports = world.root / ".ai" / "reports"
    assert run["cwd"] == str(world.root)
    assert run["argv"] == [
        *_persona_argv(_text("reviewer")),
        f"Mode 2 build review of b1 (data/b1): the preconditions are "
        f"{reports}/PRECONDITIONS_b1.md, the anchor records are in {reports}/anchors/b1. Write "
        f"the report to {reports}/AR_MODE2_BUILDREVIEW_b1.md.",
    ]


def test_19d_build_on_an_open_role(tmp_path, claude, capsys):
    world = _world(tmp_path)

    assert "never --build" in _refused(claude, capsys, world.root, "gardener", "--build", "b1")


def test_19e_a_review_of_a_build_with_no_directory(tmp_path, claude, capsys):
    world = _world(tmp_path)

    error = _refused(claude, capsys, world.root, "reviewer", "--build", "nothing")

    assert str(world.root / "data" / "nothing") in error


# --- 20: the architect's banner -------------------------------------------------------------------


def _banner(capsys):
    lines = capsys.readouterr().err.splitlines()
    return [line for line in lines if not line.startswith("session ")]


def test_20_a_bare_architect_names_itself_and_hints(tmp_path, claude, capsys, monkeypatch):
    world = _world(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))

    _started(claude, world.root, "architect")

    assert _banner(capsys) == ["Framework Architect (framework) — ~/root", _HINT_LINE]


@pytest.mark.parametrize("flag", ["--project", "--build"])
def test_20_a_project_architect_names_its_satellite(tmp_path, claude, capsys, monkeypatch, flag):
    world = _on_gates(_world(tmp_path, satellite=True), "Alpha")
    monkeypatch.setenv("HOME", str(tmp_path))
    value = str(world.sat) if flag == "--project" else "b1"

    _started(claude, world.root, "architect", flag, value)

    assert _banner(capsys) == ["Project Architect (satellite) — ~/sat"]


def test_20_a_root_outside_home_is_written_as_it_is(tmp_path, claude, capsys, monkeypatch):
    world = _world(tmp_path)
    world.plan()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    _started(claude, world.root, "architect", "--build", "b1")

    assert _banner(capsys) == [f"Framework Architect (framework) — {world.root}"]


def test_20_another_role_names_no_architect(tmp_path, claude, capsys):
    world = _world(tmp_path)

    _started(claude, world.root, "reviewer", "--ad-hoc")

    assert _banner(capsys) == []


def test_20_a_refused_architect_prints_no_banner(tmp_path, claude, capsys):
    world = _world(tmp_path)

    error = _refused(claude, capsys, world.root, "architect", "--build", "b1")

    assert "(framework)" not in error and "(satellite)" not in error


# --- 21-22: the step prompt, and refusals ---------------------------------------------------------


def test_21a_the_framework_architects_step(tmp_path, claude):
    world = _world(tmp_path)
    world.plan()
    step = world.next()
    assert step.owner == "Framework Architect"

    run = _started(claude, world.root, "architect", "--build", "b1")

    assert run["argv"][-1] == f"Build b1 (data/b1), stage 'plan review'. Your step: {step.action}."


def test_21b_a_satellite_builds_gates_step(tmp_path, claude):
    world = _on_gates(_world(tmp_path, satellite=True), "Alpha")

    run = _started(claude, world.root, "architect", "--build", "b1")

    assert run["argv"][-1] == _step(
        "b1",
        "gates",
        "the §7.2 gate span on the host (preflight, each directive's gate scripts through "
        "`deltactl gate run`, cleanup), one report per directive at "
        f"{world.sat}/.ai/reports/GATE_<directive>_b1.md",
    )


def test_21c_a_factory_builds_gates_step(tmp_path, claude):
    world = _on_gates(_world(tmp_path))

    run = _started(claude, world.root, "integration", "--build", "b1")

    assert run["argv"][-1] == _step(
        "b1", "gates", "the §7.2 gate span (preflight, every directive's gate, cleanup)"
    )


def test_22_the_stub_records_a_run_and_a_refusal_adds_none(tmp_path, claude, capsys):
    world = _world(tmp_path)
    _started(claude, world.root, "architect")

    _refused(claude, capsys, world.root, "console")

    assert len(claude.runs()) == 1


# --- 23-26: the open roles ------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["a..b", "a/b", "my-role", "a.b", "Gardener", "1st"])
def test_23_a_name_outside_the_form(tmp_path, claude, capsys, monkeypatch, name):
    world = _world(tmp_path)
    checkout = _checkout(tmp_path)

    def no_path(*args, **kwargs):
        raise AssertionError("a persona path was built")

    monkeypatch.setattr(roles, "persona_path", no_path)
    monkeypatch.setattr(cycle_command, "persona_path", no_path)

    error = _refused(claude, capsys, world.root, name, "--project", str(checkout))

    assert "is not a role name" in error and "[a-z][a-z0-9_]*" in error


@pytest.mark.parametrize("role", ["reviewer", "integration", "coding"])
def test_24_a_builtin_never_takes_a_checkouts_persona(tmp_path, claude, capsys, role):
    world = _world(tmp_path)
    checkout = _checkout(tmp_path, f"PROJECT_{role.upper()}.md")

    assert roles.session_satellite(world.root, role, project=str(checkout)) is None
    _refused(claude, capsys, world.root, role, "--project", str(checkout))

    own = {
        "reviewer": ["--ad-hoc"],
        "integration": ["--build", "b1", "--ad-hoc"],
        "coding": [],
    }[role]
    run = _started(claude, world.root, role, *own)
    assert run["argv"] == _persona_argv(_text(role))


def test_25_the_persona_path_in_a_checkout(tmp_path):
    personas = tmp_path / "checkout" / "blueprints" / "personas"
    checkout = tmp_path / "checkout"

    assert roles.persona_path(tmp_path, "gardener", satellite=checkout) == (
        personas / "PROJECT_GARDENER.md"
    )
    assert roles.persona_path(tmp_path, "architect", satellite=checkout) == (
        personas / "PROJECT_ARCHITECT.md"
    )


@pytest.mark.parametrize("given", ["absolute", "~/checkout"])
def test_25_an_open_role_runs_in_its_checkout(tmp_path, claude, capsys, monkeypatch, given):
    world = _world(tmp_path)
    checkout = _checkout(tmp_path, "PROJECT_GARDENER.md")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv(SHELL_GUARD_VAR, "off")
    host = {name: value for name, value in os.environ.items() if name != SHELL_GUARD_VAR}
    project = str(checkout) if given == "absolute" else given

    run = _started(claude, world.root, "gardener", "--project", project)

    assert run["cwd"] == str(checkout)
    assert run["argv"] == _persona_argv("# PROJECT_GARDENER.md of the checkout\n")
    assert SHELL_GUARD_VAR not in run["env"]
    assert {name: run["env"].get(name) for name in host} == host
    error = capsys.readouterr().err
    assert "shell guard on" in error
    assert "Architect" not in error


@pytest.mark.parametrize(
    ("extra", "fragment"),
    [(["--build", "b1"], "never --build"), (["--plan", "b1"], "the 'reviewer' role")],
)
def test_25_an_open_role_starts_no_stage(tmp_path, claude, capsys, extra, fragment):
    world = _world(tmp_path)
    checkout = _checkout(tmp_path, "PROJECT_GARDENER.md")

    error = _refused(claude, capsys, world.root, "gardener", "--project", str(checkout), *extra)

    assert fragment in error


def test_25_an_open_role_with_ad_hoc_starts_bare(tmp_path, claude):
    world = _world(tmp_path)
    checkout = _checkout(tmp_path, "PROJECT_GARDENER.md")

    run = _started(claude, world.root, "gardener", "--project", str(checkout), "--ad-hoc")

    assert run["argv"] == _persona_argv("# PROJECT_GARDENER.md of the checkout\n")


def test_26_a_missing_persona_names_what_the_checkout_offers(tmp_path, claude, capsys):
    world = _world(tmp_path)
    checkout = _checkout(
        tmp_path, "PROJECT_WRITER.md", "PROJECT_BAKER.md", "PROJECT_Odd.md", "PROJECT_A-B.md"
    )

    error = _refused(claude, capsys, world.root, "gardener", "--project", str(checkout))

    assert str(checkout / "blueprints" / "personas" / "PROJECT_GARDENER.md") in error
    assert error.endswith("Roles this checkout offers: baker, writer.\n")
    assert "Did you mean" not in error


def test_26_a_checkout_with_no_personas_offers_none(tmp_path, claude, capsys):
    world = _world(tmp_path)
    checkout = _checkout(tmp_path)

    error = _refused(claude, capsys, world.root, "gardener", "--project", str(checkout))

    assert error.endswith("Roles this checkout offers: none.\n")


@pytest.mark.parametrize("project", [None, "b1", "no-such-directory", "checkout"])
def test_26_a_name_near_a_builtin_is_hinted(tmp_path, claude, capsys, project):
    world = _world(tmp_path)
    if project == "checkout":
        project = str(_checkout(tmp_path))
    argv = [] if project is None else ["--project", project]

    error = _refused(claude, capsys, world.root, "integation", *argv)

    assert "Did you mean the built-in role 'integration'?" in error
    if project == "b1":
        assert error.index("did you mean --build b1?") < error.index("Did you mean the built-in")


def test_26_a_builtin_is_never_hinted_at_itself(tmp_path, claude, capsys):
    world = _world(tmp_path)
    checkout = _checkout(tmp_path)

    error = _refused(claude, capsys, world.root, "architect", "--project", str(checkout))

    assert error.endswith("Roles this checkout offers: none.\n")
    assert "Did you mean" not in error


# --- 27-34 ----------------------------------------------------------------------------------------


def test_27_the_role_constants():
    assert roles.SESSION_PERSONAS == _FILES
    assert roles.PROJECT_PERSONA == "PROJECT_ARCHITECT.md"
    assert roles.TARGET_ROLES == {"integration"}
    assert roles.PARENT_ROLES == {"architect", "reviewer"}


def test_28_no_plan_yet_names_the_command(tmp_path, claude, capsys):
    world = _world(tmp_path)

    error = _refused(claude, capsys, world.root, "reviewer", "--plan", "b1")

    assert "no plan yet (deltactl plan --directive <directive> ... --build b1)" in error


def test_29a_a_bad_name_comes_before_the_build_hint(tmp_path, claude, capsys):
    world = _world(tmp_path)

    error = _refused(claude, capsys, world.root, "Bad", "--project", "b1")

    assert "is not a role name" in error
    assert "did you mean --build" not in error


def test_29b_the_build_hint_comes_before_never_build(tmp_path, claude, capsys):
    world = _world(tmp_path)

    error = _refused(claude, capsys, world.root, "gardener", "--build", "b1", "--project", "b1")

    assert "did you mean --build b1?" in error
    assert "never --build" not in error


def test_29c_the_build_hint_comes_before_takes_no_project(tmp_path, claude, capsys):
    world = _world(tmp_path)

    error = _refused(claude, capsys, world.root, "reviewer", "--project", "b1")

    assert "did you mean --build b1?" in error
    assert "takes no --project" not in error


def _coding_world(tmp_path):
    world = _world(tmp_path, satellite=True)
    own = _persona(world.project, _CODING, "the satellite build's own agent\n")
    return world, own


def test_30a_coding_in_a_build_runs_the_builds_persona(tmp_path, claude, capsys):
    world, own = _coding_world(tmp_path)

    run = _started(claude, world.root, "coding", "--build", "b1")

    assert run["cwd"] == str(world.project)
    assert run["argv"] == _persona_argv("the satellite build's own agent\n")
    assert f"session coding: persona {own};" in capsys.readouterr().err


def test_30b_a_build_without_its_coding_persona(tmp_path, claude, capsys):
    world, own = _coding_world(tmp_path)
    own.unlink()

    error = _refused(claude, capsys, world.root, "coding", "--build", "b1")

    assert f"the build's coding persona {own} does not exist" in error


def test_30c_bare_coding_runs_the_roots_persona(tmp_path, claude, capsys):
    world, _ = _coding_world(tmp_path)

    run = _started(claude, world.root, "coding")

    assert run["argv"] == _persona_argv(_text("coding"))
    named = world.root / "blueprints" / "personas" / _CODING
    assert f"session coding: persona {named};" in capsys.readouterr().err


def _reviewable(tmp_path):
    world = _world(tmp_path, satellite=True)
    world.plan("Alpha")
    world.givens("Alpha")
    return world


def _reach(world):
    return ["--add-dir", str(world.sat), "--allowedTools", f"Edit(/{world.sat}/.ai/reports/**)"]


@pytest.mark.parametrize(
    ("argv", "tail", "prompt_of", "prefix"),
    [
        (["--build", "b1"], [], roles.satellite_review_prompt, "AR_MODE2_BUILDREVIEW"),
        (
            ["--plan", "b1", "--model", "m-1"],
            ["--model", "m-1"],
            roles.satellite_plan_review_prompt,
            "AR_MODE1_PREREVIEW",
        ),
    ],
)
def test_31a_a_satellite_review_reaches_the_satellite(
    tmp_path, claude, capsys, argv, tail, prompt_of, prefix
):
    world = _reviewable(tmp_path)

    run = _started(claude, world.root, "reviewer", *argv)

    prompt = prompt_of(world.root, world.sat, "b1", world.reports / f"{prefix}_b1.md")
    assert run["argv"] == [*_reach(world), *_persona_argv(_text("reviewer")), *tail, prompt]
    assert run["cwd"] == str(world.root)
    error = capsys.readouterr().err
    assert error.endswith(f"; added {world.sat} (writes its .ai/reports/)\n")


@pytest.mark.parametrize("case", ["ad-hoc", "architect", "coding"])
def test_31b_no_other_session_gets_the_reach(tmp_path, claude, capsys, case):
    world = _reviewable(tmp_path)
    argv = {
        "ad-hoc": ["reviewer", "--ad-hoc"],
        "architect": ["architect", "--project", str(world.sat)],
        "coding": ["coding"],
    }[case]

    run = _started(claude, world.root, *argv)

    assert run["argv"][0] == "--append-system-prompt"
    assert "added" not in capsys.readouterr().err


def test_31c_a_factory_plan_review_adds_nothing(tmp_path, claude, capsys):
    world = _world(tmp_path)
    world.plan()

    run = _started(claude, world.root, "reviewer", "--plan", "b1")

    assert run["argv"][0] == "--append-system-prompt"
    assert "--add-dir" not in run["argv"]
    assert "added" not in capsys.readouterr().err


def test_32_a_build_review_never_names_a_taken_report(tmp_path, claude):
    world = _world(tmp_path)
    world.givens()
    reports = world.root / ".ai" / "reports"

    run = _started(claude, world.root, "reviewer", "--build", "b1")
    assert run["argv"][-1].endswith(f"to {reports}/AR_MODE2_BUILDREVIEW_b1.md.")

    world.review("AR_MODE2_BUILDREVIEW")
    run = _started(claude, world.root, "reviewer", "--build", "b1")
    assert run["argv"][-1].endswith(f"to {reports}/AR_MODE2_BUILDREVIEW_b1_r2.md.")


def test_33a_edited_preconditions(tmp_path, claude, capsys):
    world = _world(tmp_path)
    world.givens()
    preconditions = world.put(world.root / ".ai" / "reports" / "PRECONDITIONS_b1.md", "edited\n")

    error = _refused(claude, capsys, world.root, "reviewer", "--build", "b1")

    assert error == (
        f"error: the Mode 2 review of b1 lacks its givens:\n  {preconditions} (not committed)\n"
    )


def test_33b_an_edited_satellite_anchors_record(tmp_path, claude, capsys):
    world = _reviewable(tmp_path)
    record = world.put(world.reports / "anchors" / "b1" / "Alpha.json", "[]\n")

    error = _refused(claude, capsys, world.root, "reviewer", "--build", "b1")

    assert error == (
        f"error: the Mode 2 review of b1 lacks its givens:\n  {record} (not committed)\n"
    )


def test_33c_an_uncommitted_brief(tmp_path, claude, capsys):
    world = _world(tmp_path, satellite=True)
    world.plan("Alpha")
    brief = world.brief()

    error = _refused(claude, capsys, world.root, "reviewer", "--plan", "b1")
    assert f"the Mode 1 review of b1 reads its brief as committed: commit {brief}" in error

    world.commit(world.sat)
    _started(claude, world.root, "reviewer", "--plan", "b1")


def test_34_a_failed_gate_hands_the_fix_to_the_architect(tmp_path, claude, capsys):
    world = _world(tmp_path)
    world.built()
    report = world.report(result="FAIL")
    world.commit(world.project, "gate")

    error = _refused(claude, capsys, world.root, "integration", "--build", "b1")
    assert f"Framework Architect: fix the defect recorded in {report}" in error

    run = _started(claude, world.root, "architect", "--build", "b1")
    prompt = run["argv"][-1]
    assert prompt.startswith("Build b1 (data/b1), stage 'gates'. Your step: fix the defect")
    assert str(report) in prompt

    commit_file(world.project, "modules/a.py", "fixed\n")
    error = _refused(claude, capsys, world.root, "architect", "--build", "b1")
    assert "Integration Engineer: resume the §7.2 gate span after the fix" in error


# --- The open roles' refusals, 1-4 ----------------------------------------------------------------


def test_open_1_the_name_comes_first(tmp_path):
    with pytest.raises(ValueError) as error:
        roles._open_role_checkout("Bad", build="b1", project=None)

    assert str(error.value) == (
        "'Bad' is not a role name: a role is [a-z][a-z0-9_]* (lower case, a letter first)."
    )


def test_open_2_build_is_refused_next(tmp_path):
    with pytest.raises(ValueError) as error:
        roles._open_role_checkout("gardener", build="b1", project=None)

    assert str(error.value) == (
        "the role 'gardener' is a checkout's own role: it takes --project <checkout>, never --build"
    )


def test_open_3_no_project(tmp_path):
    with pytest.raises(ValueError) as error:
        roles._open_role_checkout("gardener", build=None, project=None)

    assert str(error.value) == (
        "'gardener' is not a built-in role (architect, coding, integration, reviewer); a "
        "checkout's own role needs --project <checkout>."
    )


def test_open_4_a_project_that_is_no_directory(tmp_path):
    missing = tmp_path / "nowhere"

    with pytest.raises(FileNotFoundError) as error:
        roles._open_role_checkout("gardener", build=None, project=str(missing))

    assert str(error.value) == f"no checkout at {missing} for the role 'gardener'."


def test_the_checkout_of_an_open_role_is_resolved(tmp_path):
    checkout = init_repo(tmp_path / "checkout", commit=False)

    found = roles._open_role_checkout("gardener", build=None, project="../checkout")

    assert found == checkout


def test_the_cycles_helpers_are_imported_and_never_redefined():
    for name in ("preconditions_path", "missing_review_givens", "missing_satellite_givens"):
        assert getattr(roles, name) is getattr(cycle, name), name
