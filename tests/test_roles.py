"""Role sessions, `deltactl session <role>` (DeltaConsoleCycle §4.2 (1)–(11), 12–26).

Every fixture is a synthetic framework root, build, satellite and checkout under `tmp_path`, each
written by value. `claude` is a stub first on `PATH` that records each run (its argv, cwd and
environment) and starts nothing; any other non-git child fails the test at once.
"""

import asyncio
import inspect
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from delta_console import cli
from delta_console import roles
from delta_console import session
from delta_console.cli import main
from delta_console.commands import cycle as cycle_commands
from delta_console.framework import SHELL_GUARD_VAR
from delta_console.cycle import INTEGRATION, REVIEWER, build_cycle
from tests.gitrepo import git, init_repo

B = "b1"
SD = "SD_01_Alpha"
GUARD = "DELTA_SHELL_GUARD"
FACTORY_SPAN = "the §7.2 gate span (preflight, every directive's gate, cleanup)"
TEXT = {
    "architect": "framework architect persona text\n",
    "reviewer": "adversarial reviewer persona text\n",
    "integration": "integration engineer persona text\n",
    "coding": "coding agent persona text\n",
}
SAT_ARCHITECT = "the satellite's project architect persona\n"
WARNINGS_STEP = (
    "disposition deltactl plan's detector warnings (a plan: hand-edit commit, or a false positive "
    "recorded in {warnings}), then the plan review"
)
_REAL_RUN = subprocess.run


# --------------------------------------------------------------------------------------------
# Fixtures and helpers
# --------------------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def claude_log(tmp_path, monkeypatch):
    """A `claude` stub first on `PATH`, recording each run to a log; no real `claude` is reachable."""
    bin_dir = tmp_path / "stub-bin"
    bin_dir.mkdir()
    log = tmp_path / "claude-runs.jsonl"
    stub = bin_dir / "claude"
    stub.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        f"with open({str(log)!r}, 'a', encoding='utf-8') as fh:\n"
        "    fh.write(json.dumps({'argv': sys.argv[1:], 'cwd': os.getcwd(), "
        "'env': dict(os.environ)}) + '\\n')\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    return log


@pytest.fixture(autouse=True)
def no_live_boundary(monkeypatch, claude_log):
    """Only `git` and the `claude` stub may run: a `docker` or `poetry` child fails at once."""
    stub = str(claude_log.parent / "stub-bin" / "claude")

    def guarded_run(argv, *args, **kwargs):
        name = Path(str(argv[0])).name if argv else ""
        if name == "claude":
            env = kwargs.get("env") or os.environ
            import shutil

            found = shutil.which("claude", path=env.get("PATH"))
            if found != stub:
                raise AssertionError(f"a claude that is not the stub would run: {found}")
        elif name != "git":
            raise AssertionError(f"a non-git child reached: {argv!r}")
        return _REAL_RUN(argv, *args, **kwargs)

    async def refuse_spawn(*args, **kwargs):
        raise AssertionError(f"create_subprocess_exec reached: {args!r}")

    monkeypatch.setattr(subprocess, "run", guarded_run)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", refuse_spawn)


@pytest.fixture(autouse=True)
def git_identity(monkeypatch):
    for key in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(key, "roles test")
    for key in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(key, "roles@test.invalid")


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """`HOME` is the test's own directory: the root, satellite and checkouts live under it."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv(GUARD, raising=False)
    return tmp_path


@pytest.fixture(autouse=True)
def operator_cwd(tmp_path, monkeypatch):
    cwd = tmp_path / "operator-cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    return cwd


@pytest.fixture
def root(tmp_path):
    """A framework root shipping the four built-in personas, each its own text."""
    path = tmp_path / "fw"
    for role, text in TEXT.items():
        write(path / "blueprints" / "personas" / roles.SESSION_PERSONAS[role], text)
    (path / "data").mkdir()
    return path.resolve()


@pytest.fixture
def sat(tmp_path):
    """A satellite checkout shipping its `PROJECT_ARCHITECT.md`."""
    path = tmp_path / "sat"
    write(path / "blueprints" / "personas" / "PROJECT_ARCHITECT.md", SAT_ARCHITECT)
    return path.resolve()


@pytest.fixture
def checkout(tmp_path):
    """A checkout offering the open role `qa`."""
    path = tmp_path / "checkout"
    write(path / "blueprints" / "personas" / "PROJECT_QA.md", "the checkout's qa persona\n")
    return path.resolve()


def write(path: Path, text: str = "x\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def plan_files(project: Path, stems, milestones: int = 2) -> None:
    for n in range(1, milestones + 1):
        write(project / ".ai" / "milestones" / f"MILESTONE_{n}.md", f"# Milestone {n}\n")
    for stem in stems:
        write(project / ".ai" / "milestones" / f"MILESTONE_PLAN_{stem}.md", f"# {stem}\n")


def factory_build(root: Path, build: str = B, stems=(SD,), plan: bool = True) -> Path:
    project = root / "data" / build
    init_repo(project)
    write(project / "docker-compose.yml", "services: {}\n")
    if plan:
        plan_files(project, stems)
        git(project, "add", "-A")
        git(project, "commit", "-m", f"plan: {stems[0]}")
    return project


def satellite_build(root: Path, sat: Path, build: str = B, stems=("A",), plan: bool = True) -> Path:
    project = root / "data" / build
    init_repo(project)
    write(project / ".ai" / "source_root", f"{sat}\n")
    if plan:
        plan_files(project, stems)
    git(project, "add", "-A")
    git(project, "commit", "-m", f"plan: {stems[0]}")
    return project


def foreman(project: Path, last: int) -> None:
    write(project / ".ai" / "foreman_state.json", json.dumps({"last_processed_milestone": last}))


def reports(repo: Path) -> Path:
    return repo / ".ai" / "reports"


def session_cmd(root: Path, *argv: str) -> int:
    return main(["session", *argv, "--framework-root", str(root)])


def runs(log: Path) -> list[dict]:
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]


def only_run(log: Path) -> dict:
    recorded = runs(log)
    assert len(recorded) == 1, recorded
    return recorded[0]


def refused(root: Path, log: Path, capsys, *argv: str) -> str:
    """Run `session <argv>`: it exits 2, the `claude` stub never ran; its stderr."""
    assert session_cmd(root, *argv) == 2
    assert runs(log) == []
    return capsys.readouterr().err


# --------------------------------------------------------------------------------------------
# (1)–(11): the invocation, its cwd and its environment
# --------------------------------------------------------------------------------------------


def test_1_the_argv_without_model(root):
    assert roles.session_argv(root, "reviewer") == [
        "claude", "--append-system-prompt", TEXT["reviewer"]
    ]


def test_1_the_argv_with_model(root):
    assert roles.session_argv(root, "reviewer", model="opus") == [
        "claude", "--append-system-prompt", TEXT["reviewer"], "--model", "opus"
    ]


def test_2_a_missing_persona_raises(root):
    (root / "blueprints" / "personas" / "ADVERSARIAL_REVIEWER.md").unlink()
    with pytest.raises(FileNotFoundError):
        roles.session_argv(root, "reviewer")


def test_3_a_role_the_tree_does_not_ship_exits_2_naming_it(root, claude_log, capsys):
    (root / "blueprints" / "personas" / "CLAUDE_CODING_AGENT.md").unlink()
    err = refused(root, claude_log, capsys, "coding")
    assert "'coding'" in err
    assert "CLAUDE_CODING_AGENT.md" in err
    assert "Roles available here: architect, integration, reviewer" in err


def test_4_the_run_uses_the_framework_root_as_cwd(root, claude_log):
    assert session_cmd(root, "reviewer", "--ad-hoc") == 0
    run = only_run(claude_log)
    assert Path(run["cwd"]).resolve() == root
    assert run["argv"] == ["--append-system-prompt", TEXT["reviewer"]]


def test_5_a_role_not_built_in_parses_and_without_project_exits_2(root, claude_log, capsys):
    args = cli.parse_arguments(["session", "qa"])
    assert args.role == "qa"
    err = refused(root, claude_log, capsys, "qa")
    assert "architect, coding, integration, reviewer" in err
    assert "--project" in err


def test_7_a_target_role_runs_in_the_build_with_the_roots_persona(root, claude_log):
    project = factory_build(root)
    write(project / "blueprints" / "personas" / "INTEGRATION_ENGINEER.md", "the build's own copy\n")
    assert session_cmd(root, "integration", "--build", B, "--ad-hoc") == 0
    run = only_run(claude_log)
    assert Path(run["cwd"]).resolve() == project.resolve()
    assert run["argv"] == ["--append-system-prompt", TEXT["integration"]]


def test_9_a_target_role_without_build_is_refused(root, claude_log, capsys):
    factory_build(root)
    err = refused(root, claude_log, capsys, "integration", "--ad-hoc")
    assert "--build <build>" in err


@pytest.mark.parametrize("role", ["reviewer", "integration", "coding"])
def test_9_a_builds_name_as_project_is_refused_naming_build(role, root, claude_log, capsys):
    factory_build(root)
    err = refused(root, claude_log, capsys, role, "--project", B)
    assert f"did you mean --build {B}?" in err


@pytest.mark.parametrize("role", ["reviewer", "integration", "coding"])
def test_9_a_checkout_as_project_is_refused(role, root, checkout, claude_log, capsys):
    err = refused(root, claude_log, capsys, role, "--project", str(checkout))
    assert "takes no --project" in err


@pytest.mark.parametrize("role", ["integration", "coding"])
def test_9_a_missing_build_is_refused(role, root, claude_log, capsys):
    err = refused(root, claude_log, capsys, role, "--build", "nosuch")
    assert "data/nosuch" in err


def test_10_coding_runs_at_the_root(root, claude_log):
    assert session_cmd(root, "coding") == 0
    assert Path(only_run(claude_log)["cwd"]).resolve() == root


def test_10_coding_runs_in_the_build(root, claude_log):
    project = factory_build(root)
    assert session_cmd(root, "coding", "--build", B) == 0
    run = only_run(claude_log)
    assert Path(run["cwd"]).resolve() == project.resolve()
    assert run["argv"] == ["--append-system-prompt", TEXT["coding"]]


@pytest.mark.parametrize(
    "argv, guard",
    [
        (("architect",), "off"),
        (("reviewer", "--ad-hoc"), "off"),
        (("integration", "--build", B, "--ad-hoc"), None),
        (("coding", "--build", B), None),
    ],
)
def test_11_the_shell_guard_in_each_roles_environment(
    argv, guard, root, claude_log, monkeypatch, capsys
):
    factory_build(root)
    monkeypatch.setenv(GUARD, "off")
    monkeypatch.setenv("ROLES_PASS_THROUGH", "kept")
    assert session_cmd(root, *argv) == 0
    env = only_run(claude_log)["env"]
    assert env.get(GUARD) == guard
    assert env["ROLES_PASS_THROUGH"] == "kept"
    assert f"shell guard {'off' if guard else 'on'}" in capsys.readouterr().err


def test_11_session_env_drops_only_the_guard(monkeypatch):
    monkeypatch.setenv(GUARD, "off")
    monkeypatch.setenv("ROLES_PASS_THROUGH", "kept")
    for role in ("architect", "reviewer"):
        env = roles.session_env(role)
        assert env[GUARD] == "off" and env["ROLES_PASS_THROUGH"] == "kept"
    for role in ("integration", "coding", "qa"):
        env = roles.session_env(role)
        assert GUARD not in env and env["ROLES_PASS_THROUGH"] == "kept"


# --------------------------------------------------------------------------------------------
# 12: reviewer --plan
# --------------------------------------------------------------------------------------------


def test_12_plan_on_a_missing_build_is_refused(root, claude_log, capsys):
    err = refused(root, claude_log, capsys, "reviewer", "--plan", "nosuch")
    assert "data/nosuch" in err


def test_12_plan_on_a_build_with_no_plan_is_refused(root, claude_log, capsys):
    factory_build(root, plan=False)
    assert "no plan" in refused(root, claude_log, capsys, "reviewer", "--plan", B)


def test_12_plan_for_another_role_is_refused(root, claude_log, capsys):
    factory_build(root)
    assert "the 'reviewer' role" in refused(root, claude_log, capsys, "architect", "--plan", B)


def test_12_plan_on_a_finished_build_is_refused_naming_build(root, claude_log, capsys):
    foreman(factory_build(root), 2)
    err = refused(root, claude_log, capsys, "reviewer", "--plan", B)
    assert f"deltactl session reviewer --build {B}" in err


def test_12_plan_with_no_plan_yet_names_the_plan_command(root, claude_log, capsys):
    factory_build(root, plan=False)
    err = refused(root, claude_log, capsys, "reviewer", "--plan", B)
    assert f"no plan yet (deltactl plan --directive <directive> ... --build {B})" in err


def test_12_plan_on_a_build_started_but_short_is_refused_naming_build(root, claude_log, capsys):
    foreman(factory_build(root), 1)
    err = refused(root, claude_log, capsys, "reviewer", "--plan", B)
    assert f"deltactl session reviewer --build {B}" in err


def test_12_plan_starts_on_a_plan_naming_the_mode1_report(root, claude_log):
    factory_build(root)
    assert session_cmd(root, "reviewer", "--plan", B) == 0
    report = root / ".ai" / "reports" / f"AR_MODE1_PREREVIEW_{B}.md"
    assert only_run(claude_log)["argv"] == [
        "--append-system-prompt",
        TEXT["reviewer"],
        f"Mode 1 plan review of {B} (data/{B}): its synthesized milestones, before the build. "
        f"Write the report to {report}.",
    ]


def test_12_plan_names_r3_when_the_report_and_r2_exist(root, claude_log):
    factory_build(root)
    write(reports(root) / f"AR_MODE1_PREREVIEW_{B}.md")
    write(reports(root) / f"AR_MODE1_PREREVIEW_{B}_r2.md")
    assert session_cmd(root, "reviewer", "--plan", B) == 0
    prompt = only_run(claude_log)["argv"][-1]
    assert prompt.endswith(f"Write the report to {reports(root)}/AR_MODE1_PREREVIEW_{B}_r3.md.")


# --------------------------------------------------------------------------------------------
# 13 and 21: architect --build
# --------------------------------------------------------------------------------------------


def test_13_architect_build_is_refused_on_another_owners_step(root, claude_log, capsys):
    foreman(factory_build(root), 1)
    err = refused(root, claude_log, capsys, "architect", "--build", B)
    assert f"the next step on {B} is not the Framework Architect's:" in err
    assert "  Next — Operator: resume the build" in err
    assert f"deltactl run --build {B}" in err


def test_21a_architect_build_on_a_factory_builds_architect_step(root, claude_log):
    factory_build(root)
    assert session_cmd(root, "architect", "--build", B) == 0
    warnings = reports(root) / f"PLAN_WARNINGS_{B}.md"
    run = only_run(claude_log)
    assert run["argv"] == [
        "--append-system-prompt",
        TEXT["architect"],
        f"Build {B} (data/{B}), stage 'plan review'. Your step: "
        + WARNINGS_STEP.format(warnings=warnings)
        + ".",
    ]
    assert Path(run["cwd"]).resolve() == root


def test_21b_architect_build_on_a_satellite_builds_gates_step(root, sat, claude_log):
    project = satellite_build(root, sat)
    write(reports(sat) / f"REVIEW_BRIEF_{B}.md")
    foreman(project, 2)
    assert session_cmd(root, "architect", "--build", B) == 0
    action = (
        "the §7.2 gate span on the host (preflight, each directive's gate scripts through "
        "`deltactl gate run`, cleanup), one report per directive at "
        f"{sat}/.ai/reports/GATE_<directive>_{B}.md"
    )
    assert only_run(claude_log)["argv"][-1] == (
        f"Build {B} (data/{B}), stage 'gates'. Your step: {action}."
    )


def test_21c_integration_build_on_a_factory_builds_gates_step(root, claude_log):
    foreman(factory_build(root), 2)
    assert session_cmd(root, "integration", "--build", B) == 0
    assert only_run(claude_log)["argv"] == [
        "--append-system-prompt",
        TEXT["integration"],
        f"Build {B} (data/{B}), stage 'gates'. Your step: {FACTORY_SPAN}.",
    ]


# --------------------------------------------------------------------------------------------
# 14: a bare reviewer
# --------------------------------------------------------------------------------------------


def review_due(root: Path, operator_cwd: Path) -> None:
    factory_build(root)
    write(reports(root) / f"PLAN_WARNINGS_{B}.md")
    write(operator_cwd / ".delta" / "session.json", json.dumps({"project": B}))
    assert build_cycle(root, B).next.owner == REVIEWER


def test_14_a_bare_reviewer_is_refused_while_a_review_is_due(root, operator_cwd, claude_log, capsys):
    review_due(root, operator_cwd)
    err = refused(root, claude_log, capsys, "reviewer")
    assert f"deltactl session reviewer --plan {B}" in err
    assert "--ad-hoc" in err


def test_14_ad_hoc_starts_the_reviewer_with_no_stage_prompt(root, operator_cwd, claude_log):
    review_due(root, operator_cwd)
    assert session_cmd(root, "reviewer", "--ad-hoc") == 0
    assert only_run(claude_log)["argv"] == ["--append-system-prompt", TEXT["reviewer"]]


def test_14_a_bare_reviewer_starts_once_no_review_is_due(root, operator_cwd, claude_log):
    factory_build(root)
    write(operator_cwd / ".delta" / "session.json", json.dumps({"project": B}))
    assert build_cycle(root, B).next.owner != REVIEWER
    assert session_cmd(root, "reviewer") == 0
    assert only_run(claude_log)["argv"] == ["--append-system-prompt", TEXT["reviewer"]]


# --------------------------------------------------------------------------------------------
# 15: the flags' exclusions
# --------------------------------------------------------------------------------------------


def test_15_plan_with_build_exits_at_parse(root, claude_log):
    factory_build(root)
    with pytest.raises(SystemExit) as exc:
        session_cmd(root, "reviewer", "--plan", B, "--build", B)
    assert exc.value.code == 2
    assert runs(claude_log) == []


@pytest.mark.parametrize(
    "argv",
    [
        ("reviewer", "--plan", B, "--ad-hoc"),
        ("reviewer", "--build", B, "--ad-hoc"),
        ("architect", "--build", B, "--ad-hoc"),
    ],
)
def test_15_ad_hoc_with_a_stage_exits_2(argv, root, claude_log, capsys):
    factory_build(root)
    assert "--ad-hoc starts no stage" in refused(root, claude_log, capsys, *argv)


@pytest.mark.parametrize("role", ["integration", "coding"])
def test_15_build_ad_hoc_runs_bare_in_the_build(role, root, claude_log):
    project = factory_build(root)
    assert session_cmd(root, role, "--build", B, "--ad-hoc") == 0
    run = only_run(claude_log)
    assert Path(run["cwd"]).resolve() == project.resolve()
    assert run["argv"] == ["--append-system-prompt", TEXT[role]]


# --------------------------------------------------------------------------------------------
# 16: integration --build
# --------------------------------------------------------------------------------------------


def test_16_integration_build_is_refused_before_the_gates(root, claude_log, capsys):
    factory_build(root)
    err = refused(root, claude_log, capsys, "integration", "--build", B)
    assert f"the next step on {B} is not the Integration Engineer's:" in err
    assert "Next — Framework Architect: disposition deltactl plan's detector warnings" in err
    assert f"deltactl session architect --build {B}" in err
    assert "For other integration work, pass --ad-hoc." in err


def test_16_integration_build_ad_hoc_starts_with_no_stage_prompt(root, claude_log):
    factory_build(root)
    assert session_cmd(root, "integration", "--build", B, "--ad-hoc") == 0
    assert only_run(claude_log)["argv"] == ["--append-system-prompt", TEXT["integration"]]


def test_16_integration_build_on_the_gates_step_starts_with_the_step(root, claude_log):
    foreman(factory_build(root), 2)
    assert build_cycle(root, B).next.owner == INTEGRATION
    assert session_cmd(root, "integration", "--build", B) == 0
    prompt = only_run(claude_log)["argv"][-1]
    assert "stage 'gates'" in prompt and FACTORY_SPAN in prompt


# --------------------------------------------------------------------------------------------
# 17: a satellite build
# --------------------------------------------------------------------------------------------


def test_17a_architect_build_is_refused_on_another_owners_step(root, sat, claude_log, capsys):
    foreman(satellite_build(root, sat), 1)
    err = refused(root, claude_log, capsys, "architect", "--build", B)
    assert f"the next step on {B} is not the Project Architect's:" in err
    assert "  Next — Operator: resume the build" in err
    assert f"deltactl run --build {B}" in err


def test_17a_architect_build_starts_on_its_own_step_in_the_satellite(root, sat, claude_log):
    satellite_build(root, sat)
    assert session_cmd(root, "architect", "--build", B) == 0
    run = only_run(claude_log)
    assert Path(run["cwd"]).resolve() == sat
    assert run["argv"][:2] == ["--append-system-prompt", SAT_ARCHITECT]
    assert run["argv"][2].startswith(f"Build {B} (data/{B}), stage 'plan review'. Your step: ")
    assert len(run["argv"]) == 3


def test_17b_integration_build_is_refused_naming_the_architect(root, sat, claude_log, capsys):
    foreman(satellite_build(root, sat), 2)
    err = refused(root, claude_log, capsys, "integration", "--build", B)
    assert f"deltactl session architect --build {B}" in err


def sat_review_ready(root: Path, sat: Path) -> Path:
    """A satellite build at its last milestone, planned from `A` (a golden) and `Bx` (none)."""
    project = satellite_build(root, sat, stems=("A", "Bx"))
    foreman(project, 2)
    write(sat / ".ai" / "_directives" / "A.golden.md", "# golden\n")
    for stem in ("A", "Bx"):
        write(reports(sat) / f"GATE_{stem}_{B}.md", "**Overall Result:** PASS\n")
    return project


def test_17c_reviewer_build_is_refused_listing_both_givens(root, sat, claude_log, capsys):
    sat_review_ready(root, sat)
    err = refused(root, claude_log, capsys, "reviewer", "--build", B)
    assert (
        f"{sat}/.ai/reports/REVIEW_BRIEF_{B}.md (the Project Architect's review brief)" in err
    )
    assert (
        f"anchors for A (deltactl eval anchors --directive A --build {B} "
        f"--directives-dir {sat}/.ai/_directives)" in err
    )
    assert "anchors for Bx" not in err


def test_17c_reviewer_build_starts_with_both_givens(root, sat, claude_log):
    sat_review_ready(root, sat)
    write(reports(sat) / f"REVIEW_BRIEF_{B}.md")
    write(reports(sat) / "anchors" / B / "A.json", "{}\n")
    nxt = build_cycle(root, B).next
    assert (nxt.owner, nxt.command) == (REVIEWER, f"deltactl session reviewer --build {B}")
    write(reports(sat) / f"AR_MODE2_BUILDREVIEW_{B}.md")
    assert session_cmd(root, "reviewer", "--build", B) == 0
    run = only_run(claude_log)
    assert Path(run["cwd"]).resolve() == root
    assert run["argv"] == [
        "--append-system-prompt",
        TEXT["reviewer"],
        f"Mode 2 build review of {B} ({root}/data/{B}), a build of the satellite {sat}. Read the "
        f"brief {sat}/.ai/reports/REVIEW_BRIEF_{B}.md first. The directives are in "
        f"{sat}/.ai/_directives, the anchor records in {sat}/.ai/reports/anchors/{B}, and the gate "
        f"reports are {sat}/.ai/reports/GATE_<directive>_{B}.md. Write the report to "
        f"{sat}/.ai/reports/AR_MODE2_BUILDREVIEW_{B}_r2.md.",
    ]


def test_17d_reviewer_plan_is_refused_while_the_brief_is_absent(root, sat, claude_log, capsys):
    satellite_build(root, sat)
    err = refused(root, claude_log, capsys, "reviewer", "--plan", B)
    assert f"{sat}/.ai/reports/REVIEW_BRIEF_{B}.md" in err


def test_17d_reviewer_plan_starts_with_the_brief(root, sat, claude_log):
    satellite_build(root, sat)
    write(reports(sat) / f"REVIEW_BRIEF_{B}.md")
    write(reports(sat) / f"AR_MODE1_PREREVIEW_{B}.md")
    write(reports(root) / f"AR_MODE1_PREREVIEW_{B}.md")
    write(reports(root) / f"AR_MODE1_PREREVIEW_{B}_r2.md")
    assert session_cmd(root, "reviewer", "--plan", B) == 0
    run = only_run(claude_log)
    assert Path(run["cwd"]).resolve() == root
    assert run["argv"] == [
        "--append-system-prompt",
        TEXT["reviewer"],
        f"Mode 1 plan review of {B} ({root}/data/{B}), a build of the satellite {sat}: its "
        f"synthesized milestones, before the build. Read the brief "
        f"{sat}/.ai/reports/REVIEW_BRIEF_{B}.md first. The directives are in "
        f"{sat}/.ai/_directives. Write the report to {sat}/.ai/reports/AR_MODE1_PREREVIEW_{B}_r2.md.",
    ]


def test_17e_reviewer_plan_on_a_satellite_build_with_no_plan(root, sat, claude_log, capsys):
    satellite_build(root, sat, plan=False)
    assert "no plan" in refused(root, claude_log, capsys, "reviewer", "--plan", B)


def test_17e_reviewer_plan_on_a_started_satellite_build(root, sat, claude_log, capsys):
    foreman(satellite_build(root, sat), 1)
    write(reports(sat) / f"REVIEW_BRIEF_{B}.md")
    err = refused(root, claude_log, capsys, "reviewer", "--plan", B)
    assert f"deltactl session reviewer --build {B}" in err


# --------------------------------------------------------------------------------------------
# 18: the architect between builds
# --------------------------------------------------------------------------------------------


def test_18a_a_bare_architect_runs_the_roots_persona_at_the_root(root, claude_log):
    assert session_cmd(root, "architect") == 0
    run = only_run(claude_log)
    assert Path(run["cwd"]).resolve() == root
    assert run["argv"] == ["--append-system-prompt", TEXT["architect"]]


def test_18b_architect_project_as_an_absolute_path(root, sat, claude_log):
    assert session_cmd(root, "architect", "--project", str(sat)) == 0
    run = only_run(claude_log)
    assert Path(run["cwd"]).resolve() == sat
    assert run["argv"] == ["--append-system-prompt", SAT_ARCHITECT]


def test_18c_architect_project_under_home(root, sat, claude_log, home):
    assert sat.parent == home.resolve()
    assert session_cmd(root, "architect", "--project", "~/sat") == 0
    run = only_run(claude_log)
    assert Path(run["cwd"]).resolve() == sat
    assert run["argv"] == ["--append-system-prompt", SAT_ARCHITECT]


def test_18d_project_naming_a_builds_path_is_refused(root, claude_log, capsys):
    project = factory_build(root)
    err = refused(root, claude_log, capsys, "architect", "--project", str(project))
    assert "PROJECT_ARCHITECT.md" in err


def test_18d_project_naming_a_build_is_refused_naming_build(root, claude_log, capsys):
    factory_build(root)
    err = refused(root, claude_log, capsys, "architect", "--project", B)
    assert f"did you mean --build {B}?" in err


def test_18e_project_with_build_is_refused(root, sat, claude_log, capsys):
    satellite_build(root, sat)
    err = refused(root, claude_log, capsys, "architect", "--project", str(sat), "--build", B)
    assert "not both" in err


def test_18f_console_is_not_a_role(root, claude_log, capsys):
    err = refused(root, claude_log, capsys, "console")
    assert "'console' is not a built-in role" in err
    assert "architect, coding, integration, reviewer" in err


# --------------------------------------------------------------------------------------------
# 19: reviewer --build's givens
# --------------------------------------------------------------------------------------------


def factory_review(root: Path) -> Path:
    write(root / ".ai" / "_directives" / f"{SD}.golden.md", "# golden\n")
    return factory_build(root)


def test_19a_reviewer_build_with_no_givens(root, claude_log, capsys):
    factory_review(root)
    err = refused(root, claude_log, capsys, "reviewer", "--build", B)
    assert f"PRECONDITIONS_{B}.md" in err
    assert f"deltactl eval anchors --directive {SD} --build {B}" in err


def test_19b_reviewer_build_with_a_record_absent(root, claude_log, capsys):
    factory_review(root)
    write(reports(root) / f"PRECONDITIONS_{B}.md")
    err = refused(root, claude_log, capsys, "reviewer", "--build", B)
    assert f"deltactl eval anchors --directive {SD} --build {B}" in err
    assert f"PRECONDITIONS_{B}.md" not in err


def test_19c_reviewer_build_with_both_present_starts(root, claude_log):
    factory_review(root)
    write(reports(root) / f"PRECONDITIONS_{B}.md")
    write(reports(root) / "anchors" / B / f"{SD}.json", "{}\n")
    assert session_cmd(root, "reviewer", "--build", B) == 0
    run = only_run(claude_log)
    assert Path(run["cwd"]).resolve() == root
    assert run["argv"] == [
        "--append-system-prompt",
        TEXT["reviewer"],
        f"Mode 2 build review of {B} (data/{B}): the preconditions are "
        f"{root}/.ai/reports/PRECONDITIONS_{B}.md, the anchor records are in "
        f"{root}/.ai/reports/anchors/{B}. Write the report to "
        f"{root}/.ai/reports/AR_MODE2_BUILDREVIEW_{B}.md.",
    ]


def test_19d_build_on_an_open_role_exits_2(root, claude_log, capsys):
    factory_build(root)
    assert "never --build" in refused(root, claude_log, capsys, "qa", "--build", B)


def test_19e_build_on_a_build_with_no_directory_exits_2(root, claude_log, capsys):
    assert "data/nosuch" in refused(root, claude_log, capsys, "reviewer", "--build", "nosuch")


# --------------------------------------------------------------------------------------------
# 20: the architect's banner
# --------------------------------------------------------------------------------------------

HINT = "For a satellite's Project Architect: --project <satellite checkout>, or --build <satellite build>"


def stderr_lines(capsys) -> list[str]:
    return capsys.readouterr().err.splitlines()


def test_20_bare_architect_names_the_framework_architect_and_the_hint(root, claude_log, capsys):
    assert session_cmd(root, "architect") == 0
    lines = stderr_lines(capsys)
    assert lines[:2] == ["Framework Architect (framework) — ~/fw", HINT]


def test_20_architect_project_names_the_project_architect(root, sat, claude_log, capsys):
    assert session_cmd(root, "architect", "--project", str(sat)) == 0
    lines = stderr_lines(capsys)
    assert lines[0] == "Project Architect (satellite) — ~/sat"
    assert HINT not in lines


def test_20_architect_build_of_a_satellite_build(root, sat, claude_log, capsys):
    satellite_build(root, sat)
    assert session_cmd(root, "architect", "--build", B) == 0
    lines = stderr_lines(capsys)
    assert lines[0] == "Project Architect (satellite) — ~/sat"
    assert HINT not in lines


def test_20_architect_build_of_a_factory_build_outside_home(
    root, claude_log, capsys, monkeypatch, tmp_path
):
    elsewhere = tmp_path / "elsewhere-home"
    elsewhere.mkdir()
    monkeypatch.setenv("HOME", str(elsewhere))
    factory_build(root)
    assert session_cmd(root, "architect", "--build", B) == 0
    lines = stderr_lines(capsys)
    assert lines[0] == f"Framework Architect (framework) — {root}"
    assert HINT not in lines


def test_20_another_role_prints_no_architect_line(root, claude_log, capsys):
    assert session_cmd(root, "reviewer", "--ad-hoc") == 0
    err = capsys.readouterr().err
    assert "Architect (" not in err and HINT not in err


def test_20_a_refused_architect_build_prints_no_architect_line(root, claude_log, capsys):
    foreman(factory_build(root), 1)
    err = refused(root, claude_log, capsys, "architect", "--build", B)
    assert "Framework Architect (framework)" not in err
    assert HINT not in err


# --------------------------------------------------------------------------------------------
# 23–26: a checkout's own role
# --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["..", "q/a", "q-a", "q.a", "Qa", "1qa"])
def test_23_a_name_outside_the_form_builds_no_path(name, root, checkout, claude_log, capsys, monkeypatch):
    def no_path(*args, **kwargs):
        raise AssertionError("a persona path was built")

    monkeypatch.setattr(roles, "persona_path", no_path)
    err = refused(root, claude_log, capsys, name, "--project", str(checkout))
    assert "is not a role name" in err
    assert "[a-z][a-z0-9_]*" in err


@pytest.mark.parametrize("role", ["reviewer", "integration", "coding"])
def test_24_a_builtin_role_never_runs_a_checkouts_persona(role, root, tmp_path, claude_log, capsys):
    factory_build(root)
    other = tmp_path / "role-checkout"
    persona = write(other / "blueprints" / "personas" / roles.project_persona(role), "checkout's own\n")
    assert persona.name == f"PROJECT_{role.upper()}.md"
    assert roles.session_satellite(root, role, project=str(other)) is None
    refused(root, claude_log, capsys, role, "--project", str(other))
    own = {"reviewer": ("--ad-hoc",), "integration": ("--build", B, "--ad-hoc"), "coding": ()}
    assert session_cmd(root, role, *own[role]) == 0
    assert only_run(claude_log)["argv"] == ["--append-system-prompt", TEXT[role]]


def test_25_persona_path_of_an_open_role_and_the_architect(root, checkout):
    personas = checkout / "blueprints" / "personas"
    assert roles.persona_path(root, "qa", checkout) == personas / "PROJECT_QA.md"
    assert roles.persona_path(root, "architect", checkout) == personas / "PROJECT_ARCHITECT.md"


@pytest.mark.parametrize("form", ["absolute", "home"])
def test_25_an_open_role_runs_in_its_checkout(form, root, checkout, claude_log, capsys, monkeypatch):
    monkeypatch.setenv(GUARD, "off")
    monkeypatch.setenv("ROLES_PASS_THROUGH", "kept")
    project = str(checkout) if form == "absolute" else "~/checkout"
    assert session_cmd(root, "qa", "--project", project) == 0
    run = only_run(claude_log)
    assert Path(run["cwd"]).resolve() == checkout
    assert run["argv"] == ["--append-system-prompt", "the checkout's qa persona\n"]
    assert GUARD not in run["env"]
    assert run["env"]["ROLES_PASS_THROUGH"] == "kept"
    err = capsys.readouterr().err
    assert "shell guard on" in err
    assert "Architect" not in err


def test_25_an_open_role_with_build(root, checkout, claude_log, capsys):
    factory_build(root)
    err = refused(root, claude_log, capsys, "qa", "--project", str(checkout), "--build", B)
    assert "never --build" in err


def test_25_an_open_role_with_plan(root, checkout, claude_log, capsys):
    factory_build(root)
    err = refused(root, claude_log, capsys, "qa", "--project", str(checkout), "--plan", B)
    assert "the 'reviewer' role" in err


def test_25_an_open_role_with_ad_hoc(root, checkout, claude_log):
    assert session_cmd(root, "qa", "--project", str(checkout), "--ad-hoc") == 0
    assert only_run(claude_log)["argv"] == ["--append-system-prompt", "the checkout's qa persona\n"]


def test_26_a_missing_open_role_persona_names_the_offered_roles(root, tmp_path, claude_log, capsys):
    other = tmp_path / "offers"
    write(other / "blueprints" / "personas" / "PROJECT_DEV.md", "dev\n")
    write(other / "blueprints" / "personas" / "PROJECT_FOO-BAR.md", "outside the form\n")
    err = refused(root, claude_log, capsys, "qa", "--project", str(other))
    assert f"{other.resolve()}/blueprints/personas/PROJECT_QA.md" in err
    assert "Roles this checkout offers: dev." in err
    assert "Did you mean" not in err


def test_26_a_checkout_with_no_personas_offers_none(root, tmp_path, claude_log, capsys):
    other = tmp_path / "bare"
    other.mkdir()
    assert "Roles this checkout offers: none." in refused(
        root, claude_log, capsys, "qa", "--project", str(other)
    )


NEAR = "Did you mean the built-in role 'integration'?"


def test_26_near_builtin_with_no_project(root, claude_log, capsys):
    assert NEAR in refused(root, claude_log, capsys, "integation")


def test_26_near_builtin_with_a_project_naming_a_build(root, claude_log, capsys):
    factory_build(root)
    err = refused(root, claude_log, capsys, "integation", "--project", B)
    assert f"did you mean --build {B}?" in err
    assert err.index(f"did you mean --build {B}?") < err.index(NEAR)


def test_26_near_builtin_with_a_project_that_is_no_directory(root, tmp_path, claude_log, capsys):
    err = refused(root, claude_log, capsys, "integation", "--project", str(tmp_path / "nowhere"))
    assert "no checkout at" in err and NEAR in err


def test_26_near_builtin_with_a_checkout_not_offering_it(root, checkout, claude_log, capsys):
    err = refused(root, claude_log, capsys, "integation", "--project", str(checkout))
    assert "Roles this checkout offers: qa." in err and NEAR in err


def test_26_a_builtin_role_is_never_hinted_at_itself(root, tmp_path, claude_log, capsys):
    other = tmp_path / "bare"
    other.mkdir()
    err = refused(root, claude_log, capsys, "architect", "--project", str(other))
    assert err.rstrip("\n").endswith("Roles this checkout offers: none.")
    assert "Did you mean" not in err


def test_offered_roles_excludes_names_outside_the_form(tmp_path):
    personas = tmp_path / "c" / "blueprints" / "personas"
    for name in ("PROJECT_ZED.md", "PROJECT_DEV.md", "PROJECT_FOO-BAR.md", "PROJECT_Mixed.md"):
        write(personas / name)
    assert roles.offered_roles(tmp_path / "c") == ["dev", "zed"]


def test_report_path_takes_the_first_free_round(tmp_path):
    first = tmp_path / ".ai" / "reports" / f"AR_MODE2_BUILDREVIEW_{B}.md"
    assert roles._report_path(tmp_path, "AR_MODE2_BUILDREVIEW", B) == first
    write(first)
    assert roles._report_path(tmp_path, "AR_MODE2_BUILDREVIEW", B) == first.with_name(
        f"AR_MODE2_BUILDREVIEW_{B}_r2.md"
    )


# --------------------------------------------------------------------------------------------
# The defining module
# --------------------------------------------------------------------------------------------

ROLE_NAMES = [
    "SESSION_PERSONAS", "TARGET_ROLES", "PARENT_ROLES", "PROJECT_PERSONA", "OPEN_ROLE_FORM",
    "persona_path", "available_roles", "session_argv", "session_cwd", "session_env",
    "session_satellite", "session_banner", "session_stage_prompt", "step_prompt",
    "plan_review_prompt", "review_prompt", "review_brief", "satellite_plan_review_prompt",
    "satellite_review_prompt", "_report_path", "is_open_role", "_open_role_checkout",
    "_near_builtin", "offered_roles",
]


def test_the_role_constants_by_value():
    assert roles.SESSION_PERSONAS == {
        "architect": "FRAMEWORK_ARCHITECT.md",
        "reviewer": "ADVERSARIAL_REVIEWER.md",
        "integration": "INTEGRATION_ENGINEER.md",
        "coding": "CLAUDE_CODING_AGENT.md",
    }
    assert roles.PROJECT_PERSONA == "PROJECT_ARCHITECT.md"
    assert roles.TARGET_ROLES == {"integration"}
    assert roles.PARENT_ROLES == {"architect", "reviewer"}


def test_every_role_helper_is_defined_in_roles_and_nowhere_else():
    for name in ROLE_NAMES:
        value = getattr(roles, name)
        if inspect.isfunction(value):
            assert value.__module__ == "delta_console.roles", name
        for module in (cli, session, cycle_commands):
            assert not hasattr(module, name), (module.__name__, name)
    assert cycle_commands._cmd_session.__module__ == "delta_console.commands.cycle"


def test_the_shell_guard_constant_is_cores():
    assert roles.SHELL_GUARD_VAR is SHELL_GUARD_VAR
