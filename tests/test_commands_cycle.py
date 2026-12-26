"""`next`: its registration, dispatch, session fallback and the hook it installs in Core."""

import argparse
import asyncio
import json
import os
import stat
import sys
from pathlib import Path

import pytest

from delta_console import cli, cycle, workflows
from delta_console.cli import main, parse_arguments
from delta_console.commands import cycle as commands_cycle
from delta_console import roles
from tests.gitrepo import commit_file, init_repo


@pytest.fixture(autouse=True)
def _cwd_and_hook(monkeypatch, tmp_path_factory):
    """A session of its own, and the hook restored to what it was."""
    monkeypatch.chdir(tmp_path_factory.mktemp("cwd"))
    monkeypatch.setattr(workflows, "NEXT_REPORT", None)


def save_session(data: dict) -> None:
    (Path.cwd() / ".delta").mkdir(exist_ok=True)
    (Path.cwd() / ".delta" / "session.json").write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def root(tmp_path):
    root = tmp_path / "root"
    init_repo(root / "data" / "b1")
    return root


def test_parse_arguments_binds_the_handler_and_sets_the_hook():
    assert workflows.NEXT_REPORT is None
    args = parse_arguments(["next"])
    assert args._handler is commands_cycle._cmd_next
    assert workflows.NEXT_REPORT is cycle.next_report


def test_next_takes_build_and_no_second_framework_root_flag(root):
    args = parse_arguments(["next", "--build", "b1", "--framework-root", str(root)])
    assert args.build == "b1"
    assert args.framework_root == str(root)


def test_next_prints_the_cycle_and_exits_0(root, capsys):
    assert main(["--framework-root", str(root), "next", "--build", "b1"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out == cycle.render(cycle.build_cycle(root, "b1"))
    assert out[0] == "=== deltactl next — b1"


def test_next_defaults_to_the_sessions_project(root, capsys):
    save_session({"project": "b1", "thread": None, "directive": None})
    assert main(["--framework-root", str(root), "next"]) == 0
    assert capsys.readouterr().out.startswith("=== deltactl next — b1")


def test_next_with_no_build_and_an_empty_session_exits_2(root, capsys):
    assert main(["--framework-root", str(root), "next"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "error: no build — pass --build or run `deltactl plan` first" in captured.err


def test_the_build_flag_beats_the_session(root, capsys):
    save_session({"project": "other", "thread": None, "directive": None})
    assert main(["--framework-root", str(root), "next", "--build", "b1"]) == 0
    assert "=== deltactl next — b1" in capsys.readouterr().out


@pytest.mark.parametrize("name", ["ghost", "afile"])
def test_next_on_a_non_directory_exits_2_naming_the_builds(root, capsys, name):
    (root / "data" / "afile").write_text("x")
    assert main(["--framework-root", str(root), "next", "--build", name]) == 2
    captured = capsys.readouterr()
    assert "===" not in captured.out
    assert f"data/{name}" in captured.err
    assert "Builds here: b1." in captured.err
    assert f"deltactl init {name}" in captured.err


def test_next_writes_nothing_through_the_command(root, capsys):
    before = sorted((str(p), p.stat().st_size, p.stat().st_mtime_ns) for p in root.rglob("*") if p.is_file())
    assert main(["--framework-root", str(root), "next", "--build", "b1"]) == 0
    after = sorted((str(p), p.stat().st_size, p.stat().st_mtime_ns) for p in root.rglob("*") if p.is_file())
    assert after == before


def test_dispatch_resolves_the_root_before_the_build(monkeypatch, capsys):
    monkeypatch.delenv("DELTA_FRAMEWORK_ROOT", raising=False)
    with pytest.raises(SystemExit) as caught:
        main(["next"])
    assert caught.value.code == 2
    assert "no framework root" in capsys.readouterr().err


def test_cli_module_does_not_name_the_cycle_command_module():
    source = Path(cli.__file__).read_text(encoding="utf-8")
    assert "commands.cycle" not in source


# --- the hook, as Core's `run` and `plan` use it ---------------------------------------------------


def _stub_boundaries(monkeypatch, rc: int):
    async def run_script(root, key, args, on_line):
        if key == "plan":
            (Path(root) / "data" / args[3] / "planned.txt").write_text("planned")
        return rc

    monkeypatch.setattr(workflows, "preflight", lambda root, key: Path(root) / "script.py")
    monkeypatch.setattr(workflows, "preflight_flag", lambda root, key: "--build")
    monkeypatch.setattr(workflows, "run_script", run_script)


@pytest.mark.parametrize("rc, printed", [(0, True), (2, True), (1, False)])
def test_run_prints_the_cycle_after_exit_0_and_2_not_1(monkeypatch, root, capsys, rc, printed):
    parse_arguments(["next"])
    _stub_boundaries(monkeypatch, rc)
    assert asyncio.run(workflows.cmd_run("b1", "t1", root)) == rc
    assert ("=== deltactl next — b1" in capsys.readouterr().out) is printed


def test_plan_ends_with_the_cycle_instead_of_the_fixed_next(monkeypatch, root, capsys):
    parse_arguments(["next"])
    _stub_boundaries(monkeypatch, 0)
    (root / "d.md").write_text("d")
    assert asyncio.run(workflows.cmd_plan(["d.md"], "b1", root)) == 0
    out = capsys.readouterr().out
    assert "Next: deltactl run" not in out
    assert out.splitlines()[-2].startswith("Next — ")
    assert f"=== deltactl next — b1" in out


# =============================================================================================
# `session <role>`: registration, the refusal ladder, argv, environment, echo and banner
# =============================================================================================

GUARD = "DELTA_SHELL_GUARD"
BUILD = "b"
HAND_ROW = ("2", "`deltactl reap --yes (the Operator, by hand); deltactl reap`", "", "OPERATOR")
PENDING_ROW = ("1", "`cmd`", "", "OPERATOR")


@pytest.fixture(autouse=True)
def stub_claude(monkeypatch, tmp_path):
    """A recording `claude` first on PATH: no test reaches a live one."""
    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    log = tmp_path / "claude-runs.jsonl"
    script = fakebin / "claude"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        f"with open({str(log)!r}, 'a') as handle:\n"
        "    handle.write(json.dumps({'argv': sys.argv[1:], 'cwd': os.getcwd(), "
        "'env': dict(os.environ)}) + '\\n')\n"
        f"code = {str(tmp_path / 'claude-exit')!r}\n"
        "sys.exit(int(open(code).read()) if os.path.exists(code) else 0)\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{fakebin}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.delenv(GUARD, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    return log


def claude_runs(tmp_path) -> list[dict]:
    log = tmp_path / "claude-runs.jsonl"
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text().splitlines()]


def put(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


PERSONAS = {
    "FRAMEWORK_ARCHITECT.md": "framework architect persona\n",
    "ADVERSARIAL_REVIEWER.md": "adversarial reviewer persona\n",
    "INTEGRATION_ENGINEER.md": "integration engineer persona\n",
    "CLAUDE_CODING_AGENT.md": "root coding agent persona\n",
}


def make_fw(tmp_path: Path) -> Path:
    fw = init_repo(tmp_path / "fw")
    (fw / "data").mkdir()
    for name, text in PERSONAS.items():
        put(fw / "blueprints" / "personas" / name, text)
    return fw


def make_build(fw: Path, name: str = BUILD, *, milestones: int = 1, stems=("SD_01_x",)) -> Path:
    project = init_repo(fw / "data" / name)
    for n in range(1, milestones + 1):
        put(project / ".ai" / "milestones" / f"MILESTONE_{n}.md")
    for stem in stems:
        put(project / ".ai" / "milestones" / f"MILESTONE_PLAN_{stem}.md")
    return project


def set_state(project: Path, last: int) -> None:
    put(project / ".ai" / "foreman_state.json", json.dumps({"last_processed_milestone": last}))


def gate_text(rows=()) -> str:
    lines = ["**Overall Result:** PASS", "", "| Step | Command | Reason | Result |", "| --- | --- | --- | --- |"]
    lines += [f"| {a} | {b} | {c} | {d} |" for a, b, c, d in rows]
    return "\n".join(lines) + "\n"


def make_sat(tmp_path: Path, fw: Path, name: str = BUILD, *, stems=("Alpha",), milestones: int = 1):
    """A satellite build: a build under `fw` recording the checkout `sat`, which holds a PA persona."""
    project = make_build(fw, name, milestones=milestones, stems=stems)
    sat = init_repo(tmp_path / "sat")
    put(project / ".ai" / "source_root", str(sat))
    put(sat / "blueprints" / "personas" / "PROJECT_ARCHITECT.md", "project architect persona\n")
    return project, sat


def session(fw: Path, *args: str) -> int:
    return main(["--framework-root", str(fw), "session", *args])


def refused(fw: Path, tmp_path: Path, capsys, *args: str) -> str:
    """The error text of a session that exits 2 and starts no `claude`; no banner or echo."""
    capsys.readouterr()
    before = claude_runs(tmp_path)
    assert session(fw, *args) == 2
    err = capsys.readouterr().err
    assert claude_runs(tmp_path) == before
    assert err.startswith("error: ")
    assert "session " not in err.split("error: ", 1)[0]
    assert "Architect (" not in err
    return err


def only_run(tmp_path: Path) -> dict:
    runs = claude_runs(tmp_path)
    assert len(runs) == 1
    return runs[0]


def same_dir(a, b) -> bool:
    return Path(a).resolve() == Path(b).resolve()


def factory_architect_step(fw: Path) -> Path:
    """Plan done, Mode-1 review written, not started: the Framework Architect's step."""
    project = make_build(fw)
    put(fw / ".ai" / "reports" / f"AR_MODE1_PREREVIEW_{BUILD}.md")
    return project


def factory_gates_step(fw: Path) -> Path:
    project = factory_architect_step(fw)
    set_state(project, 1)
    return project


def sat_pa_step(tmp_path: Path, fw: Path):
    """A satellite build whose next step is the Project Architect's gate span."""
    project, sat = make_sat(tmp_path, fw)
    set_state(project, 1)
    return project, sat


# --- registration (§4.4) -------------------------------------------------------------------------


def test_session_registers_with_its_flags_and_no_role_choices():
    args = parse_arguments(["session", "console", "--project", "~/sat", "--model", "m", "--ad-hoc"])
    assert args._handler is commands_cycle._cmd_session
    assert (args.role, args.project, args.model, args.ad_hoc) == ("console", "~/sat", "m", True)
    assert (args.plan, args.build) == (None, None)


def test_next_is_still_registered_beside_session():
    assert parse_arguments(["next"])._handler is commands_cycle._cmd_next
    assert workflows.NEXT_REPORT is cycle.next_report


def test_plan_and_build_are_mutually_exclusive_at_parse(capsys):
    with pytest.raises(SystemExit) as caught:
        parse_arguments(["session", "reviewer", "--plan", "a", "--build", "b"])
    assert caught.value.code == 2
    assert "not allowed with" in capsys.readouterr().err


def test_dispatch_project_arrives_as_written_and_build_is_normalised(tmp_path, monkeypatch):
    fw = make_fw(tmp_path)
    make_build(fw)
    seen = []
    monkeypatch.setattr(commands_cycle, "_cmd_session", lambda args: seen.append(args) or 0)
    # The handler is bound at registration, so the recorder replaces the command's own module attribute.
    assert main(["--framework-root", str(fw), "session", "architect", "--project", "~/sat"]) == 0
    assert seen[-1].project == "~/sat"
    monkeypatch.chdir(fw)
    assert main(["--framework-root", str(fw), "session", "integration", "--build", f"data/{BUILD}"]) == 0
    assert seen[-1].build == BUILD


def test_a_build_path_outside_data_is_refused_at_dispatch(tmp_path, capsys):
    fw = make_fw(tmp_path)
    err = refused(fw, tmp_path, capsys, "integration", "--build", "~/sat")
    assert "directly under" in err and str(fw / "data") in err


# --- §4.2 (1)-(5): argv, persona, cwd, unknown roles ----------------------------------------------


def test_argv_without_and_with_model(tmp_path, capsys):
    fw = make_fw(tmp_path)
    assert session(fw, "reviewer", "--ad-hoc") == 0
    assert claude_runs(tmp_path)[-1]["argv"] == ["--append-system-prompt", PERSONAS["ADVERSARIAL_REVIEWER.md"]]
    assert session(fw, "reviewer", "--ad-hoc", "--model", "claude-x") == 0
    assert claude_runs(tmp_path)[-1]["argv"] == [
        "--append-system-prompt",
        PERSONAS["ADVERSARIAL_REVIEWER.md"],
        "--model",
        "claude-x",
    ]


def test_the_exit_code_is_claudes(tmp_path):
    fw = make_fw(tmp_path)
    put(tmp_path / "claude-exit", "7")
    assert session(fw, "reviewer", "--ad-hoc") == 7


def test_a_tree_missing_the_persona_names_role_file_and_roles_here(tmp_path, capsys):
    fw = make_fw(tmp_path)
    (fw / "blueprints" / "personas" / "INTEGRATION_ENGINEER.md").unlink()
    make_build(fw)
    err = refused(fw, tmp_path, capsys, "integration", "--build", BUILD, "--ad-hoc")
    assert "'integration'" in err and "INTEGRATION_ENGINEER.md" in err
    assert "Roles available here: architect, coding, reviewer" in err


def test_the_session_runs_at_the_framework_root(tmp_path):
    fw = make_fw(tmp_path)
    assert session(fw, "architect") == 0
    assert same_dir(only_run(tmp_path)["cwd"], fw)


def test_an_unknown_role_without_project_names_the_builtin_roles_and_project(tmp_path, capsys):
    fw = make_fw(tmp_path)
    assert parse_arguments(["session", "console"]).role == "console"
    err = refused(fw, tmp_path, capsys, "console")
    assert "'console' is not a built-in role" in err
    assert "architect, coding, integration, reviewer" in err and "--project" in err


# --- §4.2 (7), (9), (10), (24): where a role runs and what it is refused ---------------------------


def test_a_target_role_runs_in_the_build_with_the_roots_persona(tmp_path):
    fw = make_fw(tmp_path)
    project = make_build(fw)
    put(project / "blueprints" / "personas" / "INTEGRATION_ENGINEER.md", "the build's own copy\n")
    assert session(fw, "integration", "--build", BUILD, "--ad-hoc") == 0
    run = only_run(tmp_path)
    assert same_dir(run["cwd"], project)
    assert run["argv"] == ["--append-system-prompt", PERSONAS["INTEGRATION_ENGINEER.md"]]


def test_a_target_role_without_build_is_refused(tmp_path, capsys):
    fw = make_fw(tmp_path)
    assert "--build <build>" in refused(fw, tmp_path, capsys, "integration")


def test_a_missing_build_is_refused(tmp_path, capsys):
    fw = make_fw(tmp_path)
    err = refused(fw, tmp_path, capsys, "integration", "--build", "ghost")
    assert "data/ghost" in err


@pytest.mark.parametrize("role", ["reviewer", "integration", "coding"])
def test_a_build_name_as_project_is_refused_with_the_hint(tmp_path, capsys, role):
    fw = make_fw(tmp_path)
    make_build(fw)
    err = refused(fw, tmp_path, capsys, role, "--project", BUILD)
    assert f"did you mean --build {BUILD}?" in err
    assert "takes no --project" not in err


@pytest.mark.parametrize("role", ["reviewer", "integration", "coding"])
def test_a_checkout_as_project_is_refused_and_its_persona_never_read(tmp_path, capsys, role):
    fw = make_fw(tmp_path)
    checkout = tmp_path / "checkout"
    put(checkout / "blueprints" / "personas" / f"PROJECT_{role.upper()}.md", "the checkout's text\n")
    assert roles.session_satellite(fw, role, project=str(checkout)) is None
    err = refused(fw, tmp_path, capsys, role, "--project", str(checkout))
    assert f"the {role!r} role takes no --project" in err


@pytest.mark.parametrize("role", ["reviewer", "coding"])
def test_a_role_in_its_own_place_runs_the_roots_persona_never_the_checkouts(tmp_path, role):
    fw = make_fw(tmp_path)
    checkout = tmp_path / "checkout"
    put(checkout / "blueprints" / "personas" / f"PROJECT_{role.upper()}.md", "the checkout's text\n")
    assert session(fw, role, *(["--ad-hoc"] if role == "reviewer" else [])) == 0
    text = {"reviewer": PERSONAS["ADVERSARIAL_REVIEWER.md"], "coding": PERSONAS["CLAUDE_CODING_AGENT.md"]}[role]
    assert only_run(tmp_path)["argv"][:2] == ["--append-system-prompt", text]


def test_coding_runs_in_the_build_or_at_the_root(tmp_path):
    fw = make_fw(tmp_path)
    project = make_build(fw)
    put(project / "blueprints" / "personas" / "CLAUDE_CODING_AGENT.md", "the build's coding text\n")
    assert session(fw, "coding") == 0
    assert session(fw, "coding", "--build", BUILD) == 0
    first, second = claude_runs(tmp_path)
    assert same_dir(first["cwd"], fw) and same_dir(second["cwd"], project)


# --- §4.2 (11), 25: the environment and the echo ---------------------------------------------------


@pytest.mark.parametrize(
    "role, flags, guard",
    [("architect", [], "off"), ("reviewer", ["--ad-hoc"], "off"), ("integration", ["--build", BUILD, "--ad-hoc"], None), ("coding", [], None)],
)
def test_the_shell_guard_in_each_roles_environment(tmp_path, monkeypatch, capsys, role, flags, guard):
    fw = make_fw(tmp_path)
    make_build(fw)
    monkeypatch.setenv(GUARD, "off")
    monkeypatch.setenv("SOME_OTHER_VAR", "kept")
    assert session(fw, role, *flags) == 0
    env = only_run(tmp_path)["env"]
    assert env.get(GUARD) == guard
    assert env["SOME_OTHER_VAR"] == "kept"
    echo = [line for line in capsys.readouterr().err.splitlines() if line.startswith("session ")]
    assert echo[-1].split("; ")[2] == ("shell guard off" if guard else "shell guard on")


def test_the_echo_names_role_persona_and_cwd(tmp_path, capsys):
    fw = make_fw(tmp_path)
    assert session(fw, "reviewer", "--ad-hoc") == 0
    persona = fw / "blueprints" / "personas" / "ADVERSARIAL_REVIEWER.md"
    assert f"session reviewer: persona {persona}; cwd {fw.resolve()}; shell guard off" in capsys.readouterr().err.splitlines()


# --- §4.2 12, 28: reviewer --plan ----------------------------------------------------------------


def test_plan_review_is_refused_on_a_missing_build(tmp_path, capsys):
    fw = make_fw(tmp_path)
    assert "data/ghost" in refused(fw, tmp_path, capsys, "reviewer", "--plan", "ghost")


def test_plan_review_with_no_plan_names_the_plan_command(tmp_path, capsys):
    fw = make_fw(tmp_path)
    init_repo(fw / "data" / BUILD)
    err = refused(fw, tmp_path, capsys, "reviewer", "--plan", BUILD)
    assert f"no plan yet (deltactl plan --directive <directive> ... --build {BUILD})" in err


@pytest.mark.parametrize("role", ["architect", "coding"])
def test_plan_is_the_reviewers_only(tmp_path, capsys, role):
    fw = make_fw(tmp_path)
    make_build(fw)
    assert "the 'reviewer' role" in refused(fw, tmp_path, capsys, role, "--plan", BUILD)


@pytest.mark.parametrize("done, total", [(1, 1), (1, 2)])
def test_plan_review_once_started_names_build(tmp_path, capsys, done, total):
    fw = make_fw(tmp_path)
    set_state(make_build(fw, milestones=total), done)
    err = refused(fw, tmp_path, capsys, "reviewer", "--plan", BUILD)
    assert f"deltactl session reviewer --build {BUILD}" in err


def test_plan_review_starts_with_the_prompt_naming_the_report(tmp_path):
    fw = make_fw(tmp_path)
    make_build(fw)
    assert session(fw, "reviewer", "--plan", BUILD) == 0
    run = only_run(tmp_path)
    report = fw / ".ai" / "reports" / f"AR_MODE1_PREREVIEW_{BUILD}.md"
    assert run["argv"] == [
        "--append-system-prompt",
        PERSONAS["ADVERSARIAL_REVIEWER.md"],
        roles.plan_review_prompt(BUILD, report),
    ]
    assert run["argv"][-1].endswith(f"AR_MODE1_PREREVIEW_{BUILD}.md.")


def test_plan_review_names_the_next_free_report(tmp_path):
    fw = make_fw(tmp_path)
    make_build(fw)
    reports = fw / ".ai" / "reports"
    put(reports / f"AR_MODE1_PREREVIEW_{BUILD}.md")
    put(reports / f"AR_MODE1_PREREVIEW_{BUILD}_r2.md")
    assert session(fw, "reviewer", "--plan", BUILD) == 0
    assert only_run(tmp_path)["argv"][-1].endswith(f"AR_MODE1_PREREVIEW_{BUILD}_r3.md.")


# --- §4.2 13, 21 (a): architect --build on a factory build ---------------------------------------


def test_architect_build_on_another_owners_step_names_owner_action_command(tmp_path, capsys):
    fw = make_fw(tmp_path)
    set_state(make_build(fw), 0)
    err = refused(fw, tmp_path, capsys, "architect", "--build", BUILD)
    step = cycle.build_cycle(fw, BUILD).next
    assert step.owner == cycle.OPERATOR
    assert f"the next step on {BUILD} is not the Framework Architect's:" in err
    assert f"  Next — {step.owner}: {step.action}" in err
    assert step.command in err


def test_architect_build_on_its_own_step_starts_with_the_step_prompt(tmp_path):
    fw = make_fw(tmp_path)
    factory_architect_step(fw)
    step = cycle.build_cycle(fw, BUILD).next
    assert (step.owner, step.stage) == (cycle.ARCHITECT, "plan review")
    assert session(fw, "architect", "--build", BUILD) == 0
    run = only_run(tmp_path)
    assert run["argv"][-1] == f"Build {BUILD} (data/{BUILD}), stage 'plan review'. Your step: {step.action}."
    assert same_dir(run["cwd"], fw)


# --- §4.2 14: a bare reviewer with a review due ----------------------------------------------------


def due_review(fw: Path) -> None:
    make_build(fw)
    put(fw / ".ai" / "reports" / f"PLAN_WARNINGS_{BUILD}.md")  # dispositioned, no review: the reviewer's
    assert cycle.build_cycle(fw, BUILD).next.owner == cycle.REVIEWER
    (Path.cwd() / ".delta").mkdir(exist_ok=True)
    put(Path.cwd() / ".delta" / "session.json", json.dumps({"project": BUILD}))


def test_a_bare_reviewer_is_refused_while_its_session_build_has_a_review_due(tmp_path, capsys):
    fw = make_fw(tmp_path)
    due_review(fw)
    err = refused(fw, tmp_path, capsys, "reviewer")
    assert f"deltactl session reviewer --plan {BUILD}" in err and "--ad-hoc" in err


def test_ad_hoc_starts_a_bare_reviewer_with_no_stage_prompt(tmp_path):
    fw = make_fw(tmp_path)
    due_review(fw)
    assert session(fw, "reviewer", "--ad-hoc") == 0
    assert only_run(tmp_path)["argv"] == ["--append-system-prompt", PERSONAS["ADVERSARIAL_REVIEWER.md"]]


def test_a_bare_reviewer_starts_when_no_review_is_due(tmp_path):
    fw = make_fw(tmp_path)
    factory_gates_step(fw)
    put(Path.cwd() / ".delta" / "session.json", json.dumps({"project": BUILD}))
    assert cycle.build_cycle(fw, BUILD).next.owner != cycle.REVIEWER
    assert session(fw, "reviewer") == 0
    assert only_run(tmp_path)["argv"] == ["--append-system-prompt", PERSONAS["ADVERSARIAL_REVIEWER.md"]]


# --- §4.2 15: --ad-hoc ---------------------------------------------------------------------------


def test_ad_hoc_with_plan_is_refused(tmp_path, capsys):
    fw = make_fw(tmp_path)
    make_build(fw)
    assert "--ad-hoc starts no stage" in refused(fw, tmp_path, capsys, "reviewer", "--plan", BUILD, "--ad-hoc")


@pytest.mark.parametrize("role", ["reviewer", "architect"])
def test_ad_hoc_with_build_is_refused_for_reviewer_and_architect(tmp_path, capsys, role):
    fw = make_fw(tmp_path)
    make_build(fw)
    assert "--ad-hoc starts no stage" in refused(fw, tmp_path, capsys, role, "--build", BUILD, "--ad-hoc")


@pytest.mark.parametrize("role", ["integration", "coding"])
def test_ad_hoc_with_build_runs_bare_in_the_build(tmp_path, role):
    fw = make_fw(tmp_path)
    project = make_build(fw)
    put(project / "blueprints" / "personas" / "CLAUDE_CODING_AGENT.md", "the build's coding text\n")
    assert session(fw, role, "--build", BUILD, "--ad-hoc") == 0
    run = only_run(tmp_path)
    text = "the build's coding text\n" if role == "coding" else PERSONAS["INTEGRATION_ENGINEER.md"]
    assert run["argv"] == ["--append-system-prompt", text]
    assert same_dir(run["cwd"], project)


# --- §4.2 16, 21 (c): integration --build ----------------------------------------------------------


def test_integration_before_the_gates_stage_is_refused_with_ad_hoc_hint(tmp_path, capsys):
    fw = make_fw(tmp_path)
    factory_architect_step(fw)
    step = cycle.build_cycle(fw, BUILD).next
    err = refused(fw, tmp_path, capsys, "integration", "--build", BUILD)
    assert f"the next step on {BUILD} is not the Integration Engineer's:" in err
    assert f"  Next — {step.owner}: {step.action}" in err and step.command in err
    assert err.rstrip().endswith("For other integration work, pass --ad-hoc.")


def test_integration_on_the_gates_step_starts_with_the_step_prompt(tmp_path):
    fw = make_fw(tmp_path)
    project = factory_gates_step(fw)
    step = cycle.build_cycle(fw, BUILD).next
    assert (step.owner, step.stage) == (cycle.INTEGRATION, "gates")
    assert session(fw, "integration", "--build", BUILD) == 0
    run = only_run(tmp_path)
    assert run["argv"][-1] == f"Build {BUILD} (data/{BUILD}), stage 'gates'. Your step: {step.action}."
    assert same_dir(run["cwd"], project)


# --- §4.2 17: satellite builds ---------------------------------------------------------------------


def test_satellite_architect_on_another_owners_step_is_refused_naming_the_pa(tmp_path, capsys):
    fw = make_fw(tmp_path)
    project, sat = make_sat(tmp_path, fw)
    set_state(project, 0)
    step = cycle.build_cycle(fw, BUILD).next
    assert step.owner == cycle.OPERATOR
    err = refused(fw, tmp_path, capsys, "architect", "--build", BUILD)
    assert f"the next step on {BUILD} is not the Project Architect's:" in err
    assert f"  Next — {step.owner}: {step.action}" in err and step.command in err


def test_satellite_architect_on_its_own_step_starts_in_the_satellite(tmp_path):
    fw = make_fw(tmp_path)
    _, sat = sat_pa_step(tmp_path, fw)
    step = cycle.build_cycle(fw, BUILD).next
    assert (step.owner, step.stage) == (cycle.PROJECT_ARCHITECT, "gates")
    assert session(fw, "architect", "--build", BUILD) == 0
    run = only_run(tmp_path)
    assert run["argv"] == [
        "--append-system-prompt",
        "project architect persona\n",
        f"Build {BUILD} (data/{BUILD}), stage 'gates'. Your step: {step.action}.",
    ]
    assert same_dir(run["cwd"], sat)


def test_satellite_integration_is_refused_naming_the_architect_session(tmp_path, capsys):
    fw = make_fw(tmp_path)
    sat_pa_step(tmp_path, fw)
    err = refused(fw, tmp_path, capsys, "integration", "--build", BUILD)
    assert f"deltactl session architect --build {BUILD}" in err


def sat_review_world(tmp_path: Path, fw: Path, *, brief=True, record=True):
    project, sat = make_sat(tmp_path, fw)
    put(sat / ".ai" / "_directives" / "Alpha.golden.md")
    if brief:
        put(sat / ".ai" / "reports" / f"REVIEW_BRIEF_{BUILD}.md")
    if record:
        put(sat / ".ai" / "reports" / "anchors" / BUILD / "Alpha.json", "{}")
    return project, sat


def test_satellite_build_review_lists_each_missing_given(tmp_path, capsys):
    fw = make_fw(tmp_path)
    _, sat = sat_review_world(tmp_path, fw, brief=False, record=False)
    put(sat / ".ai" / "_directives" / "NoGolden.md")
    err = refused(fw, tmp_path, capsys, "reviewer", "--build", BUILD)
    assert f"{sat}/.ai/reports/REVIEW_BRIEF_{BUILD}.md (the Project Architect's review brief)" in err
    assert (
        f"anchors for Alpha (deltactl eval anchors --directive Alpha --build {BUILD} "
        f"--directives-dir {sat}/.ai/_directives)"
    ) in err
    assert "NoGolden" not in err


def test_satellite_build_review_starts_at_the_root_reaching_the_satellite(tmp_path, capsys):
    fw = make_fw(tmp_path)
    _, sat = sat_review_world(tmp_path, fw)
    first = sat / ".ai" / "reports" / f"AR_MODE2_BUILDREVIEW_{BUILD}.md"
    put(first)
    assert session(fw, "reviewer", "--build", BUILD, "--model", "m") == 0
    run = only_run(tmp_path)
    report = sat / ".ai" / "reports" / f"AR_MODE2_BUILDREVIEW_{BUILD}_r2.md"
    assert run["argv"] == [
        "--add-dir",
        str(sat),
        "--allowedTools",
        f"Edit(/{sat.resolve()}/.ai/reports/**)",
        "--append-system-prompt",
        PERSONAS["ADVERSARIAL_REVIEWER.md"],
        "--model",
        "m",
        roles.satellite_review_prompt(fw, sat, BUILD, report),
    ]
    assert same_dir(run["cwd"], fw)
    assert capsys.readouterr().err.splitlines()[-1].endswith(f"; added {sat} (writes its .ai/reports/)")


def test_satellite_plan_review_without_the_brief_names_its_path(tmp_path, capsys):
    fw = make_fw(tmp_path)
    _, sat = make_sat(tmp_path, fw)
    err = refused(fw, tmp_path, capsys, "reviewer", "--plan", BUILD)
    assert f"{sat}/.ai/reports/REVIEW_BRIEF_{BUILD}.md" in err


def test_satellite_plan_review_starts_naming_the_satellites_next_report(tmp_path, capsys):
    fw = make_fw(tmp_path)
    _, sat = make_sat(tmp_path, fw)
    reports = sat / ".ai" / "reports"
    put(reports / f"REVIEW_BRIEF_{BUILD}.md")
    put(reports / f"AR_MODE1_PREREVIEW_{BUILD}.md")
    put(fw / ".ai" / "reports" / f"AR_MODE1_PREREVIEW_{BUILD}.md")
    put(fw / ".ai" / "reports" / f"AR_MODE1_PREREVIEW_{BUILD}_r2.md")
    assert session(fw, "reviewer", "--plan", BUILD, "--model", "m") == 0
    run = only_run(tmp_path)
    report = reports / f"AR_MODE1_PREREVIEW_{BUILD}_r2.md"
    assert run["argv"] == [
        "--add-dir",
        str(sat),
        "--allowedTools",
        f"Edit(/{sat.resolve()}/.ai/reports/**)",
        "--append-system-prompt",
        PERSONAS["ADVERSARIAL_REVIEWER.md"],
        "--model",
        "m",
        roles.satellite_plan_review_prompt(fw, sat, BUILD, report),
    ]
    assert same_dir(run["cwd"], fw)


def test_satellite_plan_review_with_no_plan_or_once_started_is_refused(tmp_path, capsys):
    fw = make_fw(tmp_path)
    project, sat = make_sat(tmp_path, fw)
    for path in (project / ".ai" / "milestones").iterdir():
        path.unlink()
    assert "no plan" in refused(fw, tmp_path, capsys, "reviewer", "--plan", BUILD)
    put(project / ".ai" / "milestones" / "MILESTONE_1.md")
    put(project / ".ai" / "milestones" / "MILESTONE_PLAN_Alpha.md")
    set_state(project, 1)
    assert f"deltactl session reviewer --build {BUILD}" in refused(fw, tmp_path, capsys, "reviewer", "--plan", BUILD)


def sat_gates_with(project: Path, sat: Path, *rows) -> None:
    set_state(project, 1)
    put(sat / ".ai" / "reports" / f"GATE_Alpha_{BUILD}.md", gate_text(rows))


def test_a_hand_run_row_alone_starts_the_architect_with_the_recording_action(tmp_path, monkeypatch):
    fw = make_fw(tmp_path)
    project, sat = make_sat(tmp_path, fw)
    monkeypatch.setattr(cycle, "operator_run_ended", lambda build_dir, stem: None)
    sat_gates_with(project, sat, HAND_ROW)
    report = sat / ".ai" / "reports" / f"GATE_Alpha_{BUILD}.md"
    assert cycle.build_cycle(fw, BUILD).next.owner == cycle.OPERATOR
    assert session(fw, "architect", "--build", BUILD) == 0
    assert only_run(tmp_path)["argv"][-1] == (
        f"Build {BUILD} (data/{BUILD}), stage 'gates'. Your step: record the Operator's results "
        f"in {report} (step(s) 2): ask the Operator for each, and keep the row of one not done "
        "OPERATOR, with why in its evidence."
    )


def test_a_scripted_pending_row_beside_a_hand_run_row_is_refused_naming_the_operator(tmp_path, monkeypatch, capsys):
    fw = make_fw(tmp_path)
    project, sat = make_sat(tmp_path, fw)
    monkeypatch.setattr(cycle, "operator_run_ended", lambda build_dir, stem: None)
    sat_gates_with(project, sat, PENDING_ROW, HAND_ROW)
    err = refused(fw, tmp_path, capsys, "architect", "--build", BUILD)
    assert "Next — Operator:" in err


# --- §4.2 18: the architect between builds ------------------------------------------------------


def test_a_bare_architect_runs_the_framework_persona_at_the_root(tmp_path):
    fw = make_fw(tmp_path)
    assert session(fw, "architect") == 0
    run = only_run(tmp_path)
    assert run["argv"] == ["--append-system-prompt", PERSONAS["FRAMEWORK_ARCHITECT.md"]]
    assert same_dir(run["cwd"], fw)


def test_architect_project_as_an_absolute_path_and_under_home(tmp_path):
    fw = make_fw(tmp_path)
    sat = tmp_path / "home" / "sat"
    put(sat / "blueprints" / "personas" / "PROJECT_ARCHITECT.md", "pa text\n")
    assert session(fw, "architect", "--project", str(sat)) == 0
    assert session(fw, "architect", "--project", "~/sat") == 0
    for run in claude_runs(tmp_path):
        assert run["argv"] == ["--append-system-prompt", "pa text\n"]
        assert same_dir(run["cwd"], sat)


def test_architect_project_naming_a_build_path_is_refused_naming_the_persona(tmp_path, capsys):
    fw = make_fw(tmp_path)
    project = make_build(fw)
    err = refused(fw, tmp_path, capsys, "architect", "--project", str(project))
    assert "PROJECT_ARCHITECT.md" in err


def test_architect_project_naming_a_build_is_refused_with_the_hint(tmp_path, capsys):
    fw = make_fw(tmp_path)
    make_build(fw)
    assert f"did you mean --build {BUILD}?" in refused(fw, tmp_path, capsys, "architect", "--project", BUILD)


def test_architect_with_project_and_build_is_refused_naming_not_both(tmp_path, capsys):
    fw = make_fw(tmp_path)
    make_build(fw)
    assert "not both" in refused(fw, tmp_path, capsys, "architect", "--project", str(tmp_path), "--build", BUILD)


def test_console_is_not_a_role(tmp_path, capsys):
    fw = make_fw(tmp_path)
    err = refused(fw, tmp_path, capsys, "console")
    assert "'console' is not a built-in role" in err and "architect, coding, integration, reviewer" in err


# --- §4.2 19: reviewer --build on a factory build ------------------------------------------------


def factory_review_world(fw: Path, *, precondition=True, record=True) -> Path:
    project = make_build(fw)
    put(fw / ".ai" / "_directives" / "SD_01_x.golden.md")
    if precondition:
        put(roles.preconditions_path(fw, BUILD))
    if record:
        put(fw / ".ai" / "reports" / "anchors" / BUILD / "SD_01_x.json", "{}")
    return project


def test_a_build_review_without_givens_names_the_precondition_and_the_anchors_command(tmp_path, capsys):
    fw = make_fw(tmp_path)
    factory_review_world(fw, precondition=False, record=False)
    err = refused(fw, tmp_path, capsys, "reviewer", "--build", BUILD)
    assert f"PRECONDITIONS_{BUILD}.md" in err
    assert f"deltactl eval anchors --directive SD_01_x --build {BUILD}" in err


def test_a_build_review_with_a_missing_record_is_still_refused(tmp_path, capsys):
    fw = make_fw(tmp_path)
    factory_review_world(fw, record=False)
    err = refused(fw, tmp_path, capsys, "reviewer", "--build", BUILD)
    assert "deltactl eval anchors --directive SD_01_x" in err and "PRECONDITIONS" not in err


def test_a_build_review_with_its_givens_starts_at_the_root(tmp_path):
    fw = make_fw(tmp_path)
    factory_review_world(fw)
    assert session(fw, "reviewer", "--build", BUILD) == 0
    run = only_run(tmp_path)
    report = fw / ".ai" / "reports" / f"AR_MODE2_BUILDREVIEW_{BUILD}.md"
    assert run["argv"] == [
        "--append-system-prompt",
        PERSONAS["ADVERSARIAL_REVIEWER.md"],
        roles.review_prompt(fw, BUILD, report),
    ]
    assert str(roles.preconditions_path(fw, BUILD)) in run["argv"][-1]
    assert same_dir(run["cwd"], fw)


def test_a_build_review_names_the_next_free_report(tmp_path):
    fw = make_fw(tmp_path)
    factory_review_world(fw)
    put(fw / ".ai" / "reports" / f"AR_MODE2_BUILDREVIEW_{BUILD}.md")
    assert session(fw, "reviewer", "--build", BUILD) == 0
    assert only_run(tmp_path)["argv"][-1].endswith(f"AR_MODE2_BUILDREVIEW_{BUILD}_r2.md.")


def test_build_on_an_open_role_and_on_a_missing_directory_are_refused(tmp_path, capsys):
    fw = make_fw(tmp_path)
    make_build(fw)
    assert "never --build" in refused(fw, tmp_path, capsys, "console", "--build", BUILD)
    assert "data/ghost" in refused(fw, tmp_path, capsys, "reviewer", "--build", "ghost")


# --- §4.2 20: the architect banner -----------------------------------------------------------------

HINT = "For a satellite's Project Architect: --project <satellite checkout>, or --build <satellite build>"


def banner_lines(capsys) -> list[str]:
    return [line for line in capsys.readouterr().err.splitlines() if "Architect (" in line or line.startswith("For a ")]


def test_bare_architect_banner_with_hint(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    fw = make_fw(home)
    assert session(fw, "architect") == 0
    assert banner_lines(capsys) == [f"Framework Architect (framework) — ~/{fw.relative_to(home)}", HINT]


def test_satellite_banners_have_no_hint(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    fw = make_fw(tmp_path)
    project, _ = make_sat(home, fw)
    set_state(project, 1)
    sat = home / "sat"
    assert session(fw, "architect", "--project", str(sat)) == 0
    assert banner_lines(capsys) == ["Project Architect (satellite) — ~/sat"]
    assert session(fw, "architect", "--build", BUILD) == 0
    assert banner_lines(capsys) == ["Project Architect (satellite) — ~/sat"]


def test_a_factory_build_banner_writes_a_root_outside_home_as_it_is(tmp_path, capsys):
    fw = make_fw(tmp_path)
    factory_architect_step(fw)
    assert session(fw, "architect", "--build", BUILD) == 0
    assert banner_lines(capsys) == [f"Framework Architect (framework) — {fw.resolve()}"]


def test_another_role_prints_no_banner_and_a_refused_architect_prints_none(tmp_path, capsys):
    fw = make_fw(tmp_path)
    assert session(fw, "reviewer", "--ad-hoc") == 0
    assert banner_lines(capsys) == []
    set_state(make_build(fw), 0)
    refused(fw, tmp_path, capsys, "architect", "--build", BUILD)  # asserts no banner on stderr


# --- §4.2 23, 25, 26, 29: open roles ----------------------------------------------------------------


@pytest.mark.parametrize("name", ["a..b", "a/b", "a-b", "a.b", "Bad", "1abc"])
def test_a_role_name_outside_the_form_is_refused(tmp_path, capsys, name):
    fw = make_fw(tmp_path)
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    err = refused(fw, tmp_path, capsys, name, "--project", str(checkout))
    assert "is not a role name" in err and "[a-z][a-z0-9_]*" in err


def open_checkout(tmp_path: Path, name: str = "checkout", role: str = "console") -> Path:
    checkout = tmp_path / "home" / name
    put(checkout / "blueprints" / "personas" / f"PROJECT_{role.upper()}.md", "console role text\n")
    return checkout


@pytest.mark.parametrize("project", ["abs", "tilde"])
def test_an_open_role_runs_in_the_checkout_with_its_persona(tmp_path, monkeypatch, capsys, project):
    fw = make_fw(tmp_path)
    checkout = open_checkout(tmp_path)
    monkeypatch.setenv(GUARD, "off")
    monkeypatch.setenv("SOME_OTHER_VAR", "kept")
    assert session(fw, "console", "--project", str(checkout) if project == "abs" else "~/checkout") == 0
    run = only_run(tmp_path)
    assert run["argv"] == ["--append-system-prompt", "console role text\n"]
    assert same_dir(run["cwd"], checkout)
    assert GUARD not in run["env"] and run["env"]["SOME_OTHER_VAR"] == "kept"
    err = capsys.readouterr().err
    assert "shell guard on" in err and "Architect (" not in err


def test_an_open_role_refuses_build_and_plan_and_starts_with_ad_hoc(tmp_path, capsys):
    fw = make_fw(tmp_path)
    make_build(fw)
    checkout = open_checkout(tmp_path)
    assert "never --build" in refused(fw, tmp_path, capsys, "console", "--project", str(checkout), "--build", BUILD)
    assert "the 'reviewer' role" in refused(fw, tmp_path, capsys, "console", "--project", str(checkout), "--plan", BUILD)
    assert session(fw, "console", "--project", str(checkout), "--ad-hoc") == 0
    assert only_run(tmp_path)["argv"] == ["--append-system-prompt", "console role text\n"]


def test_a_missing_open_role_persona_lists_the_roles_the_checkout_offers(tmp_path, capsys):
    fw = make_fw(tmp_path)
    checkout = open_checkout(tmp_path, role="docs")
    put(checkout / "blueprints" / "personas" / "PROJECT_Bad-Name.md")
    err = refused(fw, tmp_path, capsys, "console", "--project", str(checkout))
    assert str(checkout / "blueprints" / "personas" / "PROJECT_CONSOLE.md") in err
    assert "Roles this checkout offers: docs." in err
    assert "Did you mean" not in err and "bad" not in err.lower().split("offers:")[1]


def test_a_checkout_with_no_personas_offers_none_and_a_builtin_never_hints_itself(tmp_path, capsys):
    fw = make_fw(tmp_path)
    empty = tmp_path / "empty"
    empty.mkdir()
    err = refused(fw, tmp_path, capsys, "architect", "--project", str(empty))
    assert err.rstrip().endswith("Roles this checkout offers: none.")
    assert "Did you mean" not in err


def test_a_name_near_a_builtin_role_is_hinted_in_each_refusal(tmp_path, capsys):
    fw = make_fw(tmp_path)
    make_build(fw)
    hint = "Did you mean the built-in role 'integration'?"
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    assert hint in refused(fw, tmp_path, capsys, "integation")
    err = refused(fw, tmp_path, capsys, "integation", "--project", BUILD)
    assert err.index(f"did you mean --build {BUILD}?") < err.index(hint)
    assert hint in refused(fw, tmp_path, capsys, "integation", "--project", str(tmp_path / "nowhere"))
    assert hint in refused(fw, tmp_path, capsys, "integation", "--project", str(checkout))


def test_refusal_order_role_form_then_project_names_a_build(tmp_path, capsys):
    fw = make_fw(tmp_path)
    make_build(fw)
    err = refused(fw, tmp_path, capsys, "Bad", "--project", BUILD)
    assert "is not a role name" in err and "did you mean --build" not in err
    err = refused(fw, tmp_path, capsys, "console", "--build", BUILD, "--project", BUILD)
    assert f"did you mean --build {BUILD}?" in err and "never --build" not in err
    err = refused(fw, tmp_path, capsys, "reviewer", "--project", BUILD)
    assert f"did you mean --build {BUILD}?" in err and "takes no --project" not in err


# --- §4.2 30, 31: coding --build and the reviewer's reach -------------------------------------------


def test_coding_build_runs_the_builds_persona_and_echoes_its_path(tmp_path, capsys):
    fw = make_fw(tmp_path)
    project, _ = make_sat(tmp_path, fw)
    persona = put(project / "blueprints" / "personas" / "CLAUDE_CODING_AGENT.md", "the build's text\n")
    assert session(fw, "coding", "--build", BUILD) == 0
    run = only_run(tmp_path)
    assert run["argv"] == ["--append-system-prompt", "the build's text\n"]
    assert same_dir(run["cwd"], project)
    assert f"session coding: persona {persona};" in capsys.readouterr().err


def test_coding_build_without_the_builds_persona_is_refused(tmp_path, capsys):
    fw = make_fw(tmp_path)
    project, _ = make_sat(tmp_path, fw)
    err = refused(fw, tmp_path, capsys, "coding", "--build", BUILD)
    path = project / "blueprints" / "personas" / "CLAUDE_CODING_AGENT.md"
    assert f"the build's coding persona {path} does not exist" in err


def test_bare_coding_runs_the_roots_persona(tmp_path, capsys):
    fw = make_fw(tmp_path)
    assert session(fw, "coding") == 0
    assert only_run(tmp_path)["argv"] == ["--append-system-prompt", PERSONAS["CLAUDE_CODING_AGENT.md"]]
    assert f"persona {fw / 'blueprints' / 'personas' / 'CLAUDE_CODING_AGENT.md'};" in capsys.readouterr().err


def test_other_sessions_beside_a_satellite_reach_nothing(tmp_path, capsys):
    fw = make_fw(tmp_path)
    _, sat = make_sat(tmp_path, fw)
    for args in (["reviewer", "--ad-hoc"], ["architect", "--project", str(sat)], ["coding"]):
        assert session(fw, *args) == 0
    for run in claude_runs(tmp_path):
        assert run["argv"][0] == "--append-system-prompt"
    assert "added" not in capsys.readouterr().err


def test_a_factory_plan_review_adds_nothing(tmp_path, capsys):
    fw = make_fw(tmp_path)
    make_build(fw)
    assert session(fw, "reviewer", "--plan", BUILD) == 0
    assert only_run(tmp_path)["argv"][0] == "--append-system-prompt"
    assert "added" not in capsys.readouterr().err


# =============================================================================================
# `harvest`, and Core §4.1's cases run over Cycle's three commands
# =============================================================================================


def _leaf_parsers():
    from delta_console.cli import build_parser

    parser, registry = build_parser()
    commands_cycle.register(registry)
    action = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    return registry, action.choices


def test_register_adds_next_session_and_harvest_each_with_the_framework_root_and_no_group():
    registry, choices = _leaf_parsers()
    assert registry.names() == ["harvest", "next", "session"]
    assert sorted(choices) == ["harvest", "next", "session"]
    for name, leaf in choices.items():
        assert any("--framework-root" in a.option_strings for a in leaf._actions), name
        with pytest.raises(ValueError):  # a command, so never a group
            registry.group(name)


def test_harvest_dispatches_this_modules_handler_and_cli_holds_no_cmd_attribute():
    assert parse_arguments(["harvest", "--build", "b1"])._handler is commands_cycle._cmd_harvest
    for name in ("_cmd_next", "_cmd_session", "_cmd_harvest"):
        assert not hasattr(cli, name)
        assert callable(getattr(commands_cycle, name))


def _handler_recorder(monkeypatch, name):
    seen = []
    monkeypatch.setattr(commands_cycle, name, lambda args: seen.append(args) or 0)
    return seen


@pytest.mark.parametrize("path", [["session", "architect"], ["next"], ["harvest"]], ids=lambda p: p[0])
def test_the_subcommand_flag_reaches_every_cycle_command(monkeypatch, path):
    def root(argv):
        return parse_arguments(argv).framework_root

    assert root(["--framework-root", "/before", *path]) == "/before"
    assert root(["--framework-root", "/before", *path, "--framework-root", "/after"]) == "/after"
    assert root([*path, "--framework-root", "/after"]) == "/after"
    assert root([*path]) is None


@pytest.mark.parametrize(
    "handler, argv",
    [
        ("_cmd_next", ["next"]),
        ("_cmd_harvest", ["harvest"]),
        ("_cmd_session", ["session", "integration"]),
    ],
)
@pytest.mark.parametrize("given", ["data/b1", "data/b1/"])
def test_a_cwd_relative_build_reaches_the_handler_as_its_name(monkeypatch, root, handler, argv, given):
    seen = _handler_recorder(monkeypatch, handler)
    monkeypatch.chdir(root)
    assert main(["--framework-root", str(root), *argv, "--build", given]) == 0
    assert [a.build for a in seen] == ["b1"]


@pytest.mark.parametrize(
    "command, flag",
    [("next", "--project"), ("harvest", "--project"), ("harvest", "-p")],
)
def test_the_retired_project_flag_is_refused_with_the_hint_and_no_handler_runs(
    monkeypatch, root, capsys, command, flag
):
    seen = _handler_recorder(monkeypatch, f"_cmd_{command}")
    assert main(["--framework-root", str(root), command, flag, "b1"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("error: ")
    assert "did you mean --build b1?" in err
    assert seen == []


@pytest.mark.parametrize("command", ["next", "harvest"])
def test_the_hidden_project_flags_are_out_of_the_help(capsys, command):
    with pytest.raises(SystemExit):
        parse_arguments([command, "--help"])
    out = capsys.readouterr().out
    assert "--project" not in out and "-p " not in out
