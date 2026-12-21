"""§4.2 (1)-(11), 12-30 and the open roles: `deltactl session <role>`.

Every session runs a `claude` stub first on PATH that records its argv, cwd and environment, so a
refusal that started a session would leave a record.
"""

import json
import os
import sys
from pathlib import Path

import pytest

from delta_console import workflows
from delta_console.cli import main
from delta_console.roles import (
    OPEN_ROLE_FORM,
    PARENT_ROLES,
    PROJECT_PERSONA,
    SESSION_PERSONAS,
    TARGET_ROLES,
    available_roles,
    is_open_role,
    offered_roles,
    persona_path,
    refuse_project,
    session_argv,
    session_banner,
    session_cwd,
    session_env,
    session_satellite,
    session_stage_prompt,
)
from tests.test_cycle import BUILD, STEM, World

GUARD = "DELTA_SHELL_GUARD"
ROOT_TEXTS = {
    "FRAMEWORK_ARCHITECT.md": "root framework architect\nsecond line\n",
    "ADVERSARIAL_REVIEWER.md": "root adversarial reviewer\n",
    "INTEGRATION_ENGINEER.md": "root integration engineer\n",
    "CLAUDE_CODING_AGENT.md": "root coding agent\n",
}
PA_TEXT = "the satellite's project architect\n"
HINT = (
    "For a satellite's Project Architect: --project <satellite checkout>, "
    "or --build <satellite build>"
)
NEAR_INTEGRATION = "Did you mean the built-in role 'integration'?"
GATE_ACTION = "the §7.2 gate span (preflight, every directive's gate, cleanup)"
WARNINGS_ACTION = (
    "disposition the detector warnings before the plan review: .ai/reports/PLAN_WARNINGS_bld-7.md, "
    "or a `plan:` hand-edit commit in data/bld-7"
)


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def persona(root: Path, name: str, text: str) -> Path:
    return write(root / "blueprints" / "personas" / name, text)


class Claude:
    """The recording stub."""

    def __init__(self, tmp_path: Path, monkeypatch) -> None:
        self.record = tmp_path / "claude-runs.jsonl"
        script = write(
            tmp_path / "stub-bin" / "claude",
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            f"with open({str(self.record)!r}, 'a') as out:\n"
            "    run = {'argv': sys.argv[1:], 'cwd': os.getcwd(), 'env': dict(os.environ)}\n"
            "    out.write(json.dumps(run) + '\\n')\n"
            "sys.exit(int(os.environ.get('CLAUDE_STUB_EXIT', '0')))\n",
        )
        script.chmod(0o755)
        monkeypatch.setenv("PATH", f"{script.parent}{os.pathsep}{os.environ['PATH']}")

    def runs(self) -> list[dict]:
        if not self.record.exists():
            return []
        return [json.loads(line) for line in self.record.read_text().splitlines()]


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(workflows, "NEXT_REPORT", None)
    monkeypatch.delenv(GUARD, raising=False)


@pytest.fixture(autouse=True)
def claude(monkeypatch, tmp_path):
    return Claude(tmp_path, monkeypatch)


def make_world(tmp_path, monkeypatch, *, satellite=False) -> World:
    world = World(tmp_path, monkeypatch, satellite=satellite)
    for name, text in ROOT_TEXTS.items():
        persona(world.root, name, text)
    if world.sat is not None:
        persona(world.sat, "PROJECT_ARCHITECT.md", PA_TEXT)
    return world


@pytest.fixture
def factory(tmp_path, monkeypatch):
    return make_world(tmp_path, monkeypatch)


@pytest.fixture
def satellite(tmp_path, monkeypatch):
    return make_world(tmp_path, monkeypatch, satellite=True)


@pytest.fixture
def checkout(tmp_path):
    """A checkout holding one role of its own."""
    path = (tmp_path / "checkout").resolve()
    persona(path, "PROJECT_SCRIBE.md", "the scribe's persona\n")
    return path


@pytest.fixture
def started(claude, capsys):
    """Run `session ...`, expecting exactly one `claude` run; return it and stderr."""

    def run(world, *args):
        before = len(claude.runs())
        capsys.readouterr()
        code = main(world.argv("session", *args))
        err = capsys.readouterr().err
        assert code == 0, err
        runs = claude.runs()
        assert len(runs) == before + 1
        return runs[-1], err

    return run


@pytest.fixture
def refused(claude, capsys):
    """Run `session ...`, expecting exit 2, no `claude` run and no banner; return stderr."""

    def run(world, *args):
        before = claude.runs()
        capsys.readouterr()
        code = main(world.argv("session", *args))
        err = capsys.readouterr().err
        assert code == 2, err
        assert claude.runs() == before
        assert "Architect (framework)" not in err and "Architect (satellite)" not in err
        return err

    return run


def system_prompt(name: str) -> list[str]:
    return ["--append-system-prompt", ROOT_TEXTS[name]]


def step(build: str, stage: str, action: str) -> str:
    return f"Build {build} (data/{build}), stage '{stage}'. Your step: {action}."


# ---- (1)-(11) -----------------------------------------------------------------------------------


def test_1_argv_without_a_model(factory):
    assert session_argv(factory.root, "architect") == [
        "claude",
        *system_prompt("FRAMEWORK_ARCHITECT.md"),
    ]


def test_1_argv_with_a_model_reaches_claude(factory, started):
    run, _ = started(factory, "architect", "--model", "model-x")
    assert run["argv"] == [*system_prompt("FRAMEWORK_ARCHITECT.md"), "--model", "model-x"]


def test_2_a_missing_persona_raises(factory):
    (factory.root / "blueprints" / "personas" / "FRAMEWORK_ARCHITECT.md").unlink()
    with pytest.raises(FileNotFoundError):
        session_argv(factory.root, "architect")


def test_3_a_role_the_tree_does_not_ship_names_it_and_those_it_does(factory, refused):
    path = factory.root / "blueprints" / "personas" / "ADVERSARIAL_REVIEWER.md"
    path.unlink()
    err = refused(factory, "reviewer")
    assert f"role 'reviewer' persona {path} does not exist" in err
    assert "Roles available here: architect, coding, integration\n" in err
    assert available_roles(factory.root) == ["architect", "coding", "integration"]


@pytest.mark.parametrize("role", ["architect", "reviewer", "coding"])
def test_4_the_run_uses_the_framework_root(factory, started, role):
    run, _ = started(factory, role)
    assert run["cwd"] == str(factory.root)


def test_the_sessions_exit_code_is_returned(factory, claude, monkeypatch):
    monkeypatch.setenv("CLAUDE_STUB_EXIT", "7")
    assert main(factory.argv("session", "architect")) == 7
    assert len(claude.runs()) == 1


def test_5_a_role_not_built_in_without_a_checkout(factory, refused):
    err = refused(factory, "scribe")
    assert "'scribe' is not a built-in role (architect, coding, integration, reviewer)" in err
    assert "--project <checkout>" in err


def test_7_a_target_role_runs_in_the_build_with_the_roots_persona(factory, started):
    factory.built()
    persona(factory.project, "INTEGRATION_ENGINEER.md", "the build's own copy\n")
    run, _ = started(factory, "integration", "--build", BUILD, "--ad-hoc")
    assert run["cwd"] == str(factory.project)
    assert run["argv"] == system_prompt("INTEGRATION_ENGINEER.md")


def test_9_a_target_role_without_build(factory, refused):
    assert "--build <build>" in refused(factory, "integration")


@pytest.mark.parametrize("role", ["reviewer", "integration", "coding"])
def test_9_a_builds_name_as_project(factory, refused, role):
    factory.scaffold()
    err = refused(factory, role, "--project", BUILD)
    assert f"did you mean --build {BUILD}?" in err


@pytest.mark.parametrize("role", ["reviewer", "integration", "coding"])
def test_9_a_checkout_as_project(factory, checkout, refused, role):
    assert f"the {role!r} role takes no --project" in refused(factory, role, "--project", str(checkout))


@pytest.mark.parametrize("role", ["integration", "coding"])
def test_9_a_missing_build(factory, refused, role):
    assert "no build directory data/nope" in refused(factory, role, "--build", "nope")


def test_10_coding_runs_at_the_root(factory, started):
    run, _ = started(factory, "coding")
    assert run["cwd"] == str(factory.root)


def test_10_coding_runs_in_a_build(factory, started):
    factory.scaffold()
    persona(factory.project, "CLAUDE_CODING_AGENT.md", "build coder\n")
    run, _ = started(factory, "coding", "--build", BUILD)
    assert run["cwd"] == str(factory.project)


@pytest.mark.parametrize(
    "role, guard", [("architect", "off"), ("reviewer", "off"), ("integration", None), ("coding", None)]
)
def test_11_the_shell_guard_and_the_environment(factory, started, monkeypatch, role, guard):
    factory.scaffold()
    persona(factory.project, "CLAUDE_CODING_AGENT.md", "build coder\n")
    monkeypatch.setenv(GUARD, "off")
    monkeypatch.setenv("CLAUDE_CODE_MARKER", "kept-value")
    args = [role] if role != "integration" else [role, "--build", BUILD, "--ad-hoc"]
    run, err = started(factory, *args)
    assert run["env"].get(GUARD) == guard
    expected = {name: value for name, value in os.environ.items() if name != GUARD}
    assert {name: run["env"].get(name) for name in expected} == expected
    assert f"shell guard {'off' if guard else 'on'}" in err
    assert session_env(role) == {**expected, **({GUARD: guard} if guard else {})}


# ---- 12: reviewer --plan --------------------------------------------------------------------------


def test_12_plan_review_of_a_missing_build(factory, refused):
    assert "no build directory data/nope" in refused(factory, "reviewer", "--plan", "nope")


def test_12_plan_review_of_a_build_with_no_plan(factory, refused):
    factory.scaffold()
    assert "no plan yet" in refused(factory, "reviewer", "--plan", BUILD)


@pytest.mark.parametrize("role", ["architect", "integration", "coding"])
def test_12_plan_review_for_another_role(factory, refused, role):
    factory.scaffold().plan()
    args = [role, "--plan", BUILD]
    if role == "integration":
        # A target role has no directory without --build, so the pipeline stops before the plan.
        with pytest.raises(ValueError, match="the 'reviewer' role"):
            session_stage_prompt(factory.root, role, plan=BUILD)
        assert "--build <build>" in refused(factory, *args)
    else:
        assert "the 'reviewer' role" in refused(factory, *args)


def test_12_plan_review_of_a_finished_build(factory, refused):
    factory.finished()
    assert f"deltactl session reviewer --build {BUILD}" in refused(factory, "reviewer", "--plan", BUILD)


def test_12_plan_review_of_a_build_started_but_short(factory, refused):
    factory.scaffold().plan().state(1)
    assert f"deltactl session reviewer --build {BUILD}" in refused(factory, "reviewer", "--plan", BUILD)


def test_12_plan_review_starts_on_a_plan(factory, started):
    factory.scaffold().plan()
    run, _ = started(factory, "reviewer", "--plan", BUILD)
    report = factory.reports / f"AR_MODE1_PREREVIEW_{BUILD}.md"
    assert run["cwd"] == str(factory.root)
    assert run["argv"] == [
        *system_prompt("ADVERSARIAL_REVIEWER.md"),
        f"Mode 1 plan review of {BUILD} (data/{BUILD}): its synthesized milestones, before the "
        f"build. Write the report to {report}.",
    ]


def test_12_plan_review_names_the_first_free_report(factory, started):
    factory.scaffold().plan()
    write(factory.reports / f"AR_MODE1_PREREVIEW_{BUILD}.md", "first\n")
    write(factory.reports / f"AR_MODE1_PREREVIEW_{BUILD}_r2.md", "second\n")
    run, _ = started(factory, "reviewer", "--plan", BUILD)
    third = factory.reports / f"AR_MODE1_PREREVIEW_{BUILD}_r3.md"
    assert run["argv"][-1].endswith(f"Write the report to {third}.")


# ---- 13-16 ----------------------------------------------------------------------------------------


def test_13_architect_build_refused_on_another_owners_step(factory, refused):
    factory.scaffold()
    err = refused(factory, "architect", "--build", BUILD)
    assert (
        f"the next step on {BUILD} is not the Framework Architect's:\n"
        "  Next — Operator: plan the build's directives\n"
        f"    deltactl plan --directive <directive> ... --build {BUILD}\n"
    ) in err
    assert "--ad-hoc" not in err


def test_13_architect_build_starts_on_the_architects_step(factory, started):
    factory.scaffold().plan()
    run, _ = started(factory, "architect", "--build", BUILD)
    assert run["argv"][-1] == step(BUILD, "plan review", WARNINGS_ACTION)


def _session_build(tmp_path):
    write(tmp_path / ".delta" / "session.json", json.dumps({"project": BUILD}))


def test_14_bare_reviewer_refused_while_a_review_is_due(factory, tmp_path, refused):
    factory.scaffold().plan().warnings()
    _session_build(tmp_path)
    err = refused(factory, "reviewer")
    assert f"deltactl session reviewer --plan {BUILD}" in err and "--ad-hoc" in err


def test_14_ad_hoc_starts_the_reviewer_bare_while_a_review_is_due(factory, tmp_path, started):
    factory.scaffold().plan().warnings()
    _session_build(tmp_path)
    run, _ = started(factory, "reviewer", "--ad-hoc")
    assert run["argv"] == system_prompt("ADVERSARIAL_REVIEWER.md")


def test_14_bare_reviewer_starts_once_no_review_is_due(factory, tmp_path, started):
    factory.scaffold().plan().state(1)
    _session_build(tmp_path)
    run, _ = started(factory, "reviewer")
    assert run["argv"] == system_prompt("ADVERSARIAL_REVIEWER.md")


def test_15_plan_with_build_exits_at_parse(factory, claude):
    factory.scaffold().plan()
    with pytest.raises(SystemExit) as exit_info:
        main(factory.argv("session", "reviewer", "--plan", BUILD, "--build", BUILD))
    assert exit_info.value.code == 2
    assert claude.runs() == []


@pytest.mark.parametrize(
    "args",
    [
        ["reviewer", "--plan", BUILD, "--ad-hoc"],
        ["reviewer", "--build", BUILD, "--ad-hoc"],
        ["architect", "--build", BUILD, "--ad-hoc"],
    ],
)
def test_15_ad_hoc_starts_no_stage(factory, refused, args):
    factory.scaffold().plan()
    assert "--ad-hoc starts no stage" in refused(factory, *args)


def test_15_integration_build_ad_hoc_runs_bare_in_the_build(factory, started):
    factory.built()
    run, _ = started(factory, "integration", "--build", BUILD, "--ad-hoc")
    assert run["cwd"] == str(factory.project)
    assert run["argv"] == system_prompt("INTEGRATION_ENGINEER.md")


def test_15_coding_build_ad_hoc_runs_bare_in_the_build(factory, started):
    factory.scaffold()
    persona(factory.project, "CLAUDE_CODING_AGENT.md", "build coder\n")
    run, _ = started(factory, "coding", "--build", BUILD, "--ad-hoc")
    assert run["cwd"] == str(factory.project)
    assert run["argv"] == ["--append-system-prompt", "build coder\n"]


def test_16_integration_refused_before_the_gates_stage(factory, refused):
    factory.scaffold().plan().state(1)
    err = refused(factory, "integration", "--build", BUILD)
    assert (
        f"the next step on {BUILD} is not the Integration Engineer's:\n"
        "  Next — Operator: run the build's milestones\n"
        f"    deltactl run --build {BUILD}\n"
        "For other integration work, pass --ad-hoc.\n"
    ) in err


def test_16_ad_hoc_starts_integration_before_the_gates_stage(factory, started):
    factory.scaffold().plan().state(1)
    run, _ = started(factory, "integration", "--build", BUILD, "--ad-hoc")
    assert run["argv"] == system_prompt("INTEGRATION_ENGINEER.md")


def test_16_and_21c_integration_on_the_gates_step(factory, started):
    factory.built()
    run, _ = started(factory, "integration", "--build", BUILD)
    assert run["cwd"] == str(factory.project)
    assert run["argv"] == [
        *system_prompt("INTEGRATION_ENGINEER.md"),
        step(BUILD, "gates", GATE_ACTION),
    ]


# ---- 17: satellite builds -------------------------------------------------------------------------


def test_17a_architect_build_refused_on_another_owners_step(satellite, refused):
    satellite.scaffold()
    err = refused(satellite, "architect", "--build", BUILD)
    assert (
        f"the next step on {BUILD} is not the Project Architect's:\n"
        "  Next — Operator: plan the build's directives\n"
        f"    deltactl plan --directive <directive> ... --build {BUILD}\n"
    ) in err


def test_17a_and_21b_architect_build_starts_on_the_gates_step(satellite, started):
    satellite.built()
    run, _ = started(satellite, "architect", "--build", BUILD)
    action = (
        "the §7.2 gate span on the host (preflight, each directive's gate scripts through "
        "`deltactl gate run`, cleanup), one report per directive at "
        f"{satellite.sat}/.ai/reports/GATE_<directive>_{BUILD}.md"
    )
    assert run["cwd"] == str(satellite.sat)
    assert run["argv"] == ["--append-system-prompt", PA_TEXT, step(BUILD, "gates", action)]


def test_17b_integration_build_names_the_architect_session(satellite, refused):
    satellite.built()
    err = refused(satellite, "integration", "--build", BUILD)
    assert f"deltactl session architect --build {BUILD}" in err


def _without_brief(world) -> None:
    (world.sat / ".ai" / "reports" / f"REVIEW_BRIEF_{BUILD}.md").unlink()


def test_17c_reviewer_build_lists_the_brief_and_the_record(satellite, refused):
    satellite.built((STEM, "SD_02_beta")).gate().gate("SD_02_beta")
    (satellite.sat / ".ai" / "_directives" / "SD_02_beta.golden.md").unlink()
    _without_brief(satellite)
    err = refused(satellite, "reviewer", "--build", BUILD)
    sat = satellite.sat
    assert (
        f"  {sat}/.ai/reports/REVIEW_BRIEF_{BUILD}.md (the Project Architect's review brief)\n" in err
    )
    assert (
        f"  anchors for {STEM} (deltactl eval anchors --directive {STEM} --build {BUILD} "
        f"--directives-dir {sat}/.ai/_directives)\n"
    ) in err
    assert "SD_02_beta" not in err


def test_17c_reviewer_build_starts_with_the_givens(satellite, started, capsys):
    satellite.built().gate().anchors()
    assert main(satellite.argv("next", "--build", BUILD)) == 0
    assert f"deltactl session reviewer --build {BUILD}" in capsys.readouterr().out
    reports = satellite.sat / ".ai" / "reports"
    write(reports / f"AR_MODE2_BUILDREVIEW_{BUILD}.md", "first\n")
    run, _ = started(satellite, "reviewer", "--build", BUILD)
    sat, root = satellite.sat, satellite.root
    assert run["cwd"] == str(root)
    assert run["argv"] == [
        *system_prompt("ADVERSARIAL_REVIEWER.md"),
        f"Mode 2 build review of {BUILD} ({root}/data/{BUILD}), a build of the satellite {sat}. "
        f"Read the brief {sat}/.ai/reports/REVIEW_BRIEF_{BUILD}.md first. The directives are in "
        f"{sat}/.ai/_directives, the anchor records in {sat}/.ai/reports/anchors/{BUILD}, and the "
        f"gate reports are {sat}/.ai/reports/GATE_<directive>_{BUILD}.md. Write the report to "
        f"{reports}/AR_MODE2_BUILDREVIEW_{BUILD}_r2.md.",
    ]


def test_17d_plan_review_refused_without_the_brief(satellite, refused):
    satellite.scaffold().plan()
    err = refused(satellite, "reviewer", "--plan", BUILD)
    brief = satellite.sat / ".ai" / "reports" / f"REVIEW_BRIEF_{BUILD}.md"
    assert f"the Mode 1 review of {BUILD} has no brief yet: {brief}" in err


def test_17d_plan_review_starts_with_the_brief(satellite, started):
    satellite.scaffold().plan().brief()
    write(satellite.sat / ".ai" / "reports" / f"AR_MODE1_PREREVIEW_{BUILD}.md", "first\n")
    # The framework root's reports play no part in the satellite's numbering.
    write(satellite.root / ".ai" / "reports" / f"AR_MODE1_PREREVIEW_{BUILD}_r2.md", "other\n")
    run, _ = started(satellite, "reviewer", "--plan", BUILD)
    sat, root = satellite.sat, satellite.root
    assert run["cwd"] == str(root)
    assert run["argv"] == [
        *system_prompt("ADVERSARIAL_REVIEWER.md"),
        f"Mode 1 plan review of {BUILD} ({root}/data/{BUILD}), a build of the satellite {sat}: its "
        f"synthesized milestones, before the build. Read the brief "
        f"{sat}/.ai/reports/REVIEW_BRIEF_{BUILD}.md first. The directives are in "
        f"{sat}/.ai/_directives. Write the report to "
        f"{sat}/.ai/reports/AR_MODE1_PREREVIEW_{BUILD}_r2.md.",
    ]


def test_17e_plan_review_with_no_plan(satellite, refused):
    satellite.scaffold().brief()
    assert "no plan" in refused(satellite, "reviewer", "--plan", BUILD)


def test_17e_plan_review_of_a_started_build(satellite, refused):
    satellite.scaffold().plan().brief().state(1)
    err = refused(satellite, "reviewer", "--plan", BUILD)
    assert f"deltactl session reviewer --build {BUILD}" in err


# ---- 18: the architect between builds -------------------------------------------------------------


def test_18a_bare_architect_is_the_frameworks(satellite, started):
    run, _ = started(satellite, "architect")
    assert run["cwd"] == str(satellite.root)
    assert run["argv"] == system_prompt("FRAMEWORK_ARCHITECT.md")


def test_18b_architect_project_absolute(satellite, started):
    run, _ = started(satellite, "architect", "--project", str(satellite.sat))
    assert run["cwd"] == str(satellite.sat)
    assert run["argv"] == ["--append-system-prompt", PA_TEXT]


def test_18c_architect_project_under_home(satellite, started, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path.resolve()))
    run, _ = started(satellite, "architect", "--project", "~/sat")
    assert run["cwd"] == str(satellite.sat)
    assert run["argv"] == ["--append-system-prompt", PA_TEXT]


def test_18d_project_naming_a_builds_path(factory, refused):
    factory.scaffold()
    assert "PROJECT_ARCHITECT.md" in refused(factory, "architect", "--project", str(factory.project))


def test_18d_project_naming_a_builds_name(factory, refused):
    factory.scaffold()
    assert f"did you mean --build {BUILD}?" in refused(factory, "architect", "--project", BUILD)


def test_18e_project_with_build(satellite, refused):
    satellite.scaffold().plan()
    err = refused(satellite, "architect", "--project", str(satellite.sat), "--build", BUILD)
    assert "not both" in err


def test_18f_console_is_not_a_role(factory, refused):
    err = refused(factory, "console")
    assert "'console' is not a built-in role (architect, coding, integration, reviewer)" in err


# ---- 19: --build ----------------------------------------------------------------------------------


def test_19a_review_with_no_givens(factory, refused):
    factory.built()
    write(factory.root / ".ai" / "_directives" / "SD_02_beta.golden.md", "x\n")
    err = refused(factory, "reviewer", "--build", BUILD)
    assert f"PRECONDITIONS_{BUILD}.md" in err
    for stem in (STEM, "SD_02_beta"):
        assert f"deltactl eval anchors --directive {stem} --build {BUILD}" in err


def test_19b_review_with_a_record_absent(factory, refused):
    factory.built().preconditions()
    err = refused(factory, "reviewer", "--build", BUILD)
    assert f"deltactl eval anchors --directive {STEM} --build {BUILD}" in err
    assert "PRECONDITIONS" not in err


def test_19c_review_with_the_givens(factory, started):
    factory.built().preconditions().anchors()
    run, _ = started(factory, "reviewer", "--build", BUILD)
    root = factory.root
    assert run["cwd"] == str(root)
    assert run["argv"] == [
        *system_prompt("ADVERSARIAL_REVIEWER.md"),
        f"Mode 2 build review of {BUILD} (data/{BUILD}): the preconditions are "
        f"{root}/.ai/reports/PRECONDITIONS_{BUILD}.md, the anchor records are in "
        f"{root}/.ai/reports/anchors/{BUILD}. Write the report to "
        f"{root}/.ai/reports/AR_MODE2_BUILDREVIEW_{BUILD}.md.",
    ]


def test_19d_build_on_an_open_role(factory, checkout, refused):
    factory.scaffold()
    assert "never --build" in refused(factory, "scribe", "--build", BUILD)


@pytest.mark.parametrize("role", ["architect", "reviewer", "integration", "coding"])
def test_19e_build_with_no_directory(factory, refused, role):
    assert "no build directory data/nope" in refused(factory, role, "--build", "nope")


# ---- 20-22: the banner ----------------------------------------------------------------------------


def test_20_bare_architect_under_home(factory, started, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path.resolve()))
    _, err = started(factory, "architect")
    assert err.splitlines()[:2] == ["Framework Architect (framework) — ~/fw", HINT]
    assert err.splitlines()[2].startswith("session architect: persona ")


def test_20_architect_project(satellite, started, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path.resolve()))
    _, err = started(satellite, "architect", "--project", str(satellite.sat))
    assert err.splitlines()[0] == "Project Architect (satellite) — ~/sat"
    assert HINT not in err


def test_20_architect_build_of_a_satellite(satellite, started, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path.resolve()))
    satellite.scaffold().plan()
    _, err = started(satellite, "architect", "--build", BUILD)
    assert err.splitlines()[0] == "Project Architect (satellite) — ~/sat"
    assert HINT not in err


def test_20_architect_build_of_a_factory_build_outside_home(factory, started, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path.resolve() / "home"))
    factory.scaffold().plan()
    _, err = started(factory, "architect", "--build", BUILD)
    assert err.splitlines()[0] == f"Framework Architect (framework) — {factory.root}"
    assert HINT not in err


def test_20_another_role_has_no_banner(factory, started):
    _, err = started(factory, "reviewer", "--ad-hoc")
    assert "Architect (" not in err and HINT not in err
    assert session_banner("reviewer", factory.root, None, flagged=False) == []


def test_20_the_home_itself_is_a_tilde(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    lines = session_banner("architect", tmp_path, None, flagged=True)
    assert lines == ["Framework Architect (framework) — ~"]


# ---- 23-26: open roles ----------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["a..b", "a/b", "my-role", "a.b", "Scribe", "1scribe"])
def test_23_a_name_outside_the_form(factory, checkout, refused, monkeypatch, name):
    def unreachable(*args, **kwargs):
        raise AssertionError("a persona path was built")

    for attribute in ("persona_path", "project_persona"):
        monkeypatch.setattr(f"delta_console.roles.{attribute}", unreachable)
    err = refused(factory, name, "--project", str(checkout))
    assert "is not a role name: a role is [a-z][a-z0-9_]* (lower case, a letter first)." in err


@pytest.mark.parametrize("role", ["reviewer", "integration", "coding"])
def test_24_a_built_in_role_never_runs_a_checkouts_persona(factory, checkout, started, refused, role):
    persona(checkout, f"PROJECT_{role.upper()}.md", "a hijacking persona\n")
    factory.scaffold()
    assert session_satellite(factory.root, role, project=str(checkout)) is None
    refused(factory, role, "--project", str(checkout))
    args = [role] if role != "integration" else [role, "--build", BUILD, "--ad-hoc"]
    run, _ = started(factory, *args)
    name = SESSION_PERSONAS[role]
    assert run["argv"] == system_prompt(name)


def test_25_the_checkouts_persona_paths(tmp_path, checkout):
    personas = checkout / "blueprints" / "personas"
    assert persona_path(tmp_path, "scribe", satellite=checkout) == personas / "PROJECT_SCRIBE.md"
    assert persona_path(tmp_path, "architect", satellite=checkout) == personas / "PROJECT_ARCHITECT.md"


@pytest.mark.parametrize("form", ["absolute", "tilde"])
def test_25_an_open_role_runs_in_the_checkout(factory, checkout, started, monkeypatch, tmp_path, form):
    monkeypatch.setenv("HOME", str(tmp_path.resolve()))
    monkeypatch.setenv(GUARD, "off")
    project = str(checkout) if form == "absolute" else "~/checkout"
    run, err = started(factory, "scribe", "--project", project)
    assert run["cwd"] == str(checkout)
    assert run["argv"] == ["--append-system-prompt", "the scribe's persona\n"]
    assert GUARD not in run["env"]
    expected = {name: value for name, value in os.environ.items() if name != GUARD}
    assert {name: run["env"].get(name) for name in expected} == expected
    assert "shell guard on" in err and "Architect (" not in err and HINT not in err


@pytest.mark.parametrize(
    "extra, message",
    [(["--build", BUILD], "never --build"), (["--plan", BUILD], "the 'reviewer' role")],
)
def test_25_an_open_role_takes_no_stage(factory, checkout, refused, extra, message):
    factory.scaffold().plan()
    assert message in refused(factory, "scribe", "--project", str(checkout), *extra)


def test_25_an_open_role_ad_hoc_has_no_stage_prompt(factory, checkout, started):
    run, _ = started(factory, "scribe", "--project", str(checkout), "--ad-hoc")
    assert run["argv"] == ["--append-system-prompt", "the scribe's persona\n"]


def test_26_a_missing_open_persona_names_the_offered_roles(factory, checkout, refused):
    persona(checkout, "PROJECT_AUDITOR.md", "x\n")
    persona(checkout, "PROJECT_Mixed.md", "x\n")
    persona(checkout, "PROJECT_MY-ROLE.md", "x\n")
    err = refused(factory, "painter", "--project", str(checkout))
    path = checkout / "blueprints" / "personas" / "PROJECT_PAINTER.md"
    assert f"the satellite's persona {path} does not exist." in err
    assert err.endswith("Roles this checkout offers: auditor, scribe.\n")
    assert offered_roles(checkout) == ["auditor", "scribe"]


def test_26_a_checkout_with_no_personas_offers_none(factory, tmp_path, refused):
    (tmp_path / "bare").mkdir()
    err = refused(factory, "painter", "--project", str(tmp_path / "bare"))
    assert err.endswith("Roles this checkout offers: none.\n")
    assert "Did you mean" not in err


def test_26_near_a_built_in_with_no_project(factory, refused):
    assert NEAR_INTEGRATION in refused(factory, "integation")


def test_26_near_a_built_in_with_a_builds_name(factory, refused):
    factory.scaffold()
    err = refused(factory, "integation", "--project", BUILD)
    assert f"did you mean --build {BUILD}? {NEAR_INTEGRATION}" in err


def test_26_near_a_built_in_with_no_directory(factory, tmp_path, refused):
    err = refused(factory, "integation", "--project", str(tmp_path / "absent"))
    assert f"no checkout at {tmp_path.resolve() / 'absent'} for the role 'integation'." in err
    assert NEAR_INTEGRATION in err


def test_26_near_a_built_in_with_a_checkout_that_lacks_it(factory, checkout, refused):
    err = refused(factory, "integation", "--project", str(checkout))
    assert "Roles this checkout offers: scribe." in err and NEAR_INTEGRATION in err


def test_26_a_built_in_role_is_never_hinted_at_itself(factory, tmp_path, refused):
    (tmp_path / "bare").mkdir()
    err = refused(factory, "architect", "--project", str(tmp_path / "bare"))
    assert err.endswith("Roles this checkout offers: none.\n")
    assert "Did you mean" not in err


# ---- 27-29 ----------------------------------------------------------------------------------------


def test_27_the_role_constants():
    assert SESSION_PERSONAS == {
        "architect": "FRAMEWORK_ARCHITECT.md",
        "reviewer": "ADVERSARIAL_REVIEWER.md",
        "integration": "INTEGRATION_ENGINEER.md",
        "coding": "CLAUDE_CODING_AGENT.md",
    }
    assert PROJECT_PERSONA == "PROJECT_ARCHITECT.md"
    assert TARGET_ROLES == {"integration"}
    assert PARENT_ROLES == {"architect", "reviewer"}
    assert OPEN_ROLE_FORM.pattern == "[a-z][a-z0-9_]*"
    assert [is_open_role(role) for role in ("coding", "console")] == [False, True]


def test_28_the_no_plan_refusal_by_value(factory, refused):
    factory.scaffold()
    err = refused(factory, "reviewer", "--plan", BUILD)
    assert f"no plan yet (deltactl plan --directive <directive> ... --build {BUILD})" in err


def test_29a_the_form_comes_before_the_builds_name(factory, refused):
    factory.scaffold()
    err = refused(factory, "Bad", "--project", BUILD)
    assert "is not a role name" in err and "did you mean --build" not in err


def test_29b_the_builds_name_comes_before_the_open_roles_build(factory, refused):
    factory.scaffold()
    err = refused(factory, "scribe", "--build", BUILD, "--project", BUILD)
    assert f"did you mean --build {BUILD}?" in err and "never --build" not in err


def test_29c_the_builds_name_comes_before_takes_no_project(factory, refused):
    factory.scaffold()
    err = refused(factory, "reviewer", "--project", BUILD)
    assert f"did you mean --build {BUILD}?" in err and "takes no --project" not in err
    with pytest.raises(ValueError, match="the 'reviewer' role takes no --project"):
        refuse_project("reviewer", BUILD)


def test_a_role_with_no_satellite_runs_where_its_kind_says(tmp_path):
    assert session_cwd(tmp_path, "reviewer", build="b9") == tmp_path
    assert session_cwd(tmp_path, "coding") == tmp_path


# ---- 30: coding --build -----------------------------------------------------------------------------


def test_30a_coding_build_runs_the_builds_persona(satellite, started):
    satellite.scaffold()
    path = persona(satellite.project, "CLAUDE_CODING_AGENT.md", "the build's coding agent\n")
    run, err = started(satellite, "coding", "--build", BUILD)
    assert run["cwd"] == str(satellite.project)
    assert run["argv"] == ["--append-system-prompt", "the build's coding agent\n"]
    assert f"session coding: persona {path};" in err


def test_30b_coding_build_without_the_builds_persona(satellite, refused):
    satellite.scaffold()
    path = satellite.project / "blueprints" / "personas" / "CLAUDE_CODING_AGENT.md"
    err = refused(satellite, "coding", "--build", BUILD)
    assert f"the build's coding persona {path} does not exist" in err


def test_30c_bare_coding_runs_the_roots_persona(satellite, started):
    satellite.scaffold()
    persona(satellite.project, "CLAUDE_CODING_AGENT.md", "the build's coding agent\n")
    run, err = started(satellite, "coding")
    assert run["argv"] == system_prompt("CLAUDE_CODING_AGENT.md")
    path = satellite.root / "blueprints" / "personas" / "CLAUDE_CODING_AGENT.md"
    assert f"session coding: persona {path};" in err
