"""Role sessions (`delta_console/roles.py`): constants, persona paths, cwd, environment, prompts."""

import json
import os
from pathlib import Path

import pytest

from delta_console import cli, cycle, roles, session
from delta_console.commands import cycle as commands_cycle
from delta_console.framework import SHELL_GUARD_VAR
from delta_console.roles import (
    OPEN_ROLE_FORM,
    PARENT_ROLES,
    PROJECT_PERSONA,
    SESSION_PERSONAS,
    TARGET_ROLES,
)
from tests.gitrepo import init_repo

BUILD = "b"


def put(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def fw(tmp_path):
    root = init_repo(tmp_path / "fw")
    for role, name in SESSION_PERSONAS.items():
        put(root / "blueprints" / "personas" / name, f"{role} text\n")
    (root / "data").mkdir()
    return root


def make_build(fw: Path, name: str = BUILD, *, milestones: int = 1) -> Path:
    project = init_repo(fw / "data" / name)
    for n in range(1, milestones + 1):
        put(project / ".ai" / "milestones" / f"MILESTONE_{n}.md")
    put(project / ".ai" / "milestones" / "MILESTONE_PLAN_Alpha.md")
    return project


def make_sat(tmp_path: Path, project: Path) -> Path:
    sat = init_repo(tmp_path / "sat")
    put(project / ".ai" / "source_root", str(sat))
    return sat


# --- the constants and where the helpers live (§4.2 27, acceptance 1) ------------------------------


def test_the_constants_by_value():
    assert SESSION_PERSONAS == {
        "architect": "FRAMEWORK_ARCHITECT.md",
        "reviewer": "ADVERSARIAL_REVIEWER.md",
        "integration": "INTEGRATION_ENGINEER.md",
        "coding": "CLAUDE_CODING_AGENT.md",
    }
    assert PROJECT_PERSONA == "PROJECT_ARCHITECT.md"
    assert TARGET_ROLES == frozenset({"integration"})
    assert PARENT_ROLES == frozenset({"architect", "reviewer"})
    assert OPEN_ROLE_FORM.pattern == "[a-z][a-z0-9_]*"
    assert SHELL_GUARD_VAR == "DELTA_SHELL_GUARD"
    assert roles.SHELL_GUARD_VAR is SHELL_GUARD_VAR


@pytest.mark.parametrize(
    "name",
    [
        "persona_path", "available_roles", "offered_roles", "project_persona", "session_cwd",
        "session_env", "is_open_role", "refuse_project", "session_satellite", "session_banner",
        "reviewed_satellite", "review_brief", "step_prompt", "plan_review_prompt",
        "satellite_plan_review_prompt", "review_prompt", "satellite_review_prompt",
        "session_stage_prompt", "session_argv", "_near_builtin", "_open_role_checkout", "_report_path",
    ],
)
def test_each_role_helper_is_defined_in_roles_and_nowhere_else(name):
    assert getattr(roles, name).__module__ == "delta_console.roles"
    for module in (cli, session, commands_cycle):
        assert getattr(module, name, None) is None or getattr(module, name).__module__ == "delta_console.roles"


def test_the_cycle_helpers_are_imported_not_redefined():
    assert roles.preconditions_path is cycle.preconditions_path
    assert roles.missing_review_givens is cycle.missing_review_givens
    assert roles.missing_satellite_givens is cycle.missing_satellite_givens
    assert commands_cycle._cmd_session.__module__ == "delta_console.commands.cycle"


# --- persona paths --------------------------------------------------------------------------------


def test_persona_path_of_each_built_in_role_is_the_roots(fw):
    for role, name in SESSION_PERSONAS.items():
        assert roles.persona_path(fw, role) == fw / "blueprints" / "personas" / name


def test_persona_path_of_a_satellite_and_of_an_open_role(tmp_path, fw):
    checkout = tmp_path / "checkout"
    put(checkout / "blueprints" / "personas" / "PROJECT_ARCHITECT.md")
    put(checkout / "blueprints" / "personas" / "PROJECT_CONSOLE.md")
    assert roles.persona_path(fw, "architect", satellite=checkout).name == "PROJECT_ARCHITECT.md"
    assert roles.persona_path(fw, "console", satellite=checkout).name == "PROJECT_CONSOLE.md"
    assert roles.project_persona("console") == "PROJECT_CONSOLE.md"


def test_a_missing_satellite_persona_names_path_and_offered_roles(tmp_path, fw):
    checkout = tmp_path / "checkout"
    put(checkout / "blueprints" / "personas" / "PROJECT_DOCS.md")
    put(checkout / "blueprints" / "personas" / "PROJECT_Up.md")
    put(checkout / "blueprints" / "personas" / "PROJECT_a-b.md")
    with pytest.raises(FileNotFoundError) as caught:
        roles.persona_path(fw, "console", satellite=checkout)
    text = str(caught.value)
    assert f"the satellite's persona {checkout}/blueprints/personas/PROJECT_CONSOLE.md does not exist" in text
    assert text.endswith("Roles this checkout offers: docs.")
    assert roles.offered_roles(checkout) == ["docs"]
    assert roles.offered_roles(tmp_path / "none") == []


def test_coding_with_a_build_takes_the_builds_persona_or_raises(fw):
    project = make_build(fw)
    with pytest.raises(FileNotFoundError, match="the build's coding persona .* does not exist"):
        roles.persona_path(fw, "coding", build=BUILD)
    put(project / "blueprints" / "personas" / "CLAUDE_CODING_AGENT.md", "build text\n")
    assert roles.persona_path(fw, "coding", build=BUILD) == project / "blueprints" / "personas" / "CLAUDE_CODING_AGENT.md"
    assert roles.persona_path(fw, "coding") == fw / "blueprints" / "personas" / "CLAUDE_CODING_AGENT.md"


def test_available_roles_lists_the_personas_on_disk_sorted(fw):
    (fw / "blueprints" / "personas" / "ADVERSARIAL_REVIEWER.md").unlink()
    assert roles.available_roles(fw) == ["architect", "coding", "integration"]


def test_a_missing_persona_raises_naming_the_role_file_and_the_roles_here(fw):
    (fw / "blueprints" / "personas" / "INTEGRATION_ENGINEER.md").unlink()
    with pytest.raises(FileNotFoundError) as caught:
        roles.session_argv(fw, "integration")
    text = str(caught.value)
    assert "'integration'" in text and "INTEGRATION_ENGINEER.md" in text
    assert text.endswith("Roles available here: architect, coding, reviewer")


def test_roles_available_here_says_none_when_the_tree_ships_none(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(FileNotFoundError, match="Roles available here: none"):
        roles.session_argv(empty, "architect")


# --- argv -----------------------------------------------------------------------------------------


def test_session_argv_without_and_with_model_and_reach(tmp_path, fw):
    text = "reviewer text\n"
    assert roles.session_argv(fw, "reviewer") == ["claude", "--append-system-prompt", text]
    assert roles.session_argv(fw, "reviewer", model="m") == ["claude", "--append-system-prompt", text, "--model", "m"]
    sat = tmp_path / "sat"
    sat.mkdir()
    assert roles.session_argv(fw, "reviewer", model="m", reviewed=sat) == [
        "claude",
        "--add-dir",
        str(sat),
        "--allowedTools",
        f"Edit(/{sat.resolve()}/.ai/reports/**)",
        "--append-system-prompt",
        text,
        "--model",
        "m",
    ]


# --- cwd, environment, project refusal -------------------------------------------------------------


def test_session_cwd_for_each_kind_of_role(tmp_path, fw):
    make_build(fw)
    sat = tmp_path / "sat"
    assert roles.session_cwd(fw, "architect") == fw
    assert roles.session_cwd(fw, "reviewer") == fw
    assert roles.session_cwd(fw, "coding") == fw
    assert roles.session_cwd(fw, "coding", build=BUILD) == fw / "data" / BUILD
    assert roles.session_cwd(fw, "integration", build=BUILD) == fw / "data" / BUILD
    assert roles.session_cwd(fw, "architect", satellite=sat) == sat
    assert roles.session_cwd(fw, "console", satellite=sat) == sat


def test_session_cwd_refusals(fw):
    with pytest.raises(ValueError, match="--build <build>"):
        roles.session_cwd(fw, "integration")
    with pytest.raises(FileNotFoundError):
        roles.session_cwd(fw, "integration", build="ghost")
    with pytest.raises(FileNotFoundError):
        roles.session_cwd(fw, "coding", build="ghost")


@pytest.mark.parametrize("role, expected", [("architect", "off"), ("reviewer", "off"), ("integration", None), ("coding", None), ("console", None)])
def test_session_env_guard_by_role(monkeypatch, role, expected):
    monkeypatch.setenv(SHELL_GUARD_VAR, "on")
    monkeypatch.setenv("KEEP_ME", "1")
    env = roles.session_env(role)
    assert env.get(SHELL_GUARD_VAR) == expected
    assert env["KEEP_ME"] == "1"
    assert os.environ[SHELL_GUARD_VAR] == "on"  # a copy: the caller's environment is untouched


def test_refuse_project():
    roles.refuse_project("architect", "x")
    roles.refuse_project("console", "x")
    roles.refuse_project("reviewer", None)
    for role in ("reviewer", "integration", "coding"):
        with pytest.raises(ValueError, match=f"the {role!r} role takes no --project"):
            roles.refuse_project(role, "x")


# --- session_satellite ----------------------------------------------------------------------------


def test_session_satellite_by_role(tmp_path, fw):
    project = make_build(fw)
    sat = make_sat(tmp_path, project)
    make_build(fw, "plain")
    assert roles.session_satellite(fw, "architect") is None
    assert roles.session_satellite(fw, "architect", build="plain") is None
    assert roles.session_satellite(fw, "architect", build=BUILD) == sat
    assert roles.session_satellite(fw, "architect", project=str(sat)) == sat.resolve()
    assert roles.session_satellite(fw, "reviewer", build=BUILD) is None
    with pytest.raises(ValueError, match="not both"):
        roles.session_satellite(fw, "architect", build=BUILD, project=str(sat))
    with pytest.raises(FileNotFoundError):
        roles.session_satellite(fw, "architect", build="ghost")


def test_session_satellite_expands_a_home_path(tmp_path, monkeypatch, fw):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home" / "sat").mkdir(parents=True)
    assert roles.session_satellite(fw, "architect", project="~/sat") == (tmp_path / "home" / "sat").resolve()


def test_open_role_checkout_ladder_in_order(tmp_path, fw):
    make_build(fw)
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    with pytest.raises(ValueError, match="is not a role name"):
        roles._open_role_checkout("Bad", build=BUILD, project=None)
    with pytest.raises(ValueError, match="never --build"):
        roles._open_role_checkout("console", build=BUILD, project=None)
    with pytest.raises(ValueError, match=r"'console' is not a built-in role \(architect, coding, integration, reviewer\); a checkout's own role needs --project <checkout>\.$"):
        roles._open_role_checkout("console", build=None, project=None)
    with pytest.raises(FileNotFoundError, match=r"no checkout at .*nowhere for the role 'console'\.$"):
        roles._open_role_checkout("console", build=None, project=str(tmp_path / "nowhere"))
    assert roles._open_role_checkout("console", build=None, project=str(checkout)) == checkout.resolve()


def test_the_build_name_hint_comes_after_the_form_and_before_the_rest(fw):
    make_build(fw)
    with pytest.raises(ValueError, match="is not a role name"):
        roles.session_satellite(fw, "Bad", project=BUILD)
    with pytest.raises(ValueError) as caught:
        roles.session_satellite(fw, "integation", build=BUILD, project=BUILD)
    assert f"did you mean --build {BUILD}?" in str(caught.value)
    assert str(caught.value).endswith("Did you mean the built-in role 'integration'?")
    assert "never --build" not in str(caught.value)


def test_a_project_that_is_a_local_directory_is_not_taken_for_a_build(tmp_path, monkeypatch, fw):
    make_build(fw)
    monkeypatch.chdir(tmp_path)
    (tmp_path / BUILD).mkdir()
    assert roles.session_satellite(fw, "architect", project=BUILD) == (tmp_path / BUILD).resolve()


@pytest.mark.parametrize("name, hinted", [("integation", "integration"), ("revewer", "reviewer"), ("coding", None), ("architect", None), ("console", None)])
def test_near_builtin(name, hinted):
    expected = f" Did you mean the built-in role {hinted!r}?" if hinted else ""
    assert roles._near_builtin(name) == expected


def test_is_open_role():
    assert [roles.is_open_role(r) for r in ("architect", "coding", "console")] == [False, False, True]


# --- banner and reach -----------------------------------------------------------------------------


def test_banner_home_forms(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    home = tmp_path / "home"
    home.mkdir()
    assert roles.session_banner("architect", home, None, flagged=True) == ["Framework Architect (framework) — ~"]
    assert roles.session_banner("architect", home / "a" / "b", home / "a", flagged=False) == [
        "Project Architect (satellite) — ~/a/b"
    ]
    outside = tmp_path / "elsewhere"
    lines = roles.session_banner("architect", outside, None, flagged=False)
    assert lines[0] == f"Framework Architect (framework) — {outside}"
    assert lines[1] == "For a satellite's Project Architect: --project <satellite checkout>, or --build <satellite build>"
    assert roles.session_banner("architect", outside, None, flagged=True) == lines[:1]
    for role in ("reviewer", "integration", "coding", "console"):
        assert roles.session_banner(role, outside, None, flagged=False) == []


def test_reviewed_satellite_only_for_a_satellite_reviewer(tmp_path, fw):
    project = make_build(fw)
    make_build(fw, "plain")
    sat = make_sat(tmp_path, project)
    assert roles.reviewed_satellite(fw, "reviewer", build=BUILD) == sat
    assert roles.reviewed_satellite(fw, "reviewer", plan=BUILD) == sat
    assert roles.reviewed_satellite(fw, "reviewer", build="plain") is None
    assert roles.reviewed_satellite(fw, "reviewer") is None
    assert roles.reviewed_satellite(fw, "architect", build=BUILD) is None
    assert roles.reviewed_satellite(fw, "coding", build=BUILD) is None


# --- reports and prompts ---------------------------------------------------------------------------


def test_report_path_takes_the_first_free_name(tmp_path):
    reports = tmp_path / ".ai" / "reports"
    first = reports / "P_b.md"
    assert roles._report_path(tmp_path, "P", "b") == first
    put(first)
    assert roles._report_path(tmp_path, "P", "b") == reports / "P_b_r2.md"
    put(reports / "P_b_r2.md")
    assert roles._report_path(tmp_path, "P", "b") == reports / "P_b_r3.md"
    first.unlink()
    assert roles._report_path(tmp_path, "P", "b") == first


def test_prompts_by_value(tmp_path):
    fw, sat, path = Path("/fw"), Path("/sat"), Path("/out/R.md")
    assert roles.plan_review_prompt("b", path) == (
        "Mode 1 plan review of b (data/b): its synthesized milestones, before the build. Write the report to /out/R.md."
    )
    assert roles.satellite_plan_review_prompt(fw, sat, "b", path) == (
        "Mode 1 plan review of b (/fw/data/b), a build of the satellite /sat: its synthesized milestones, "
        "before the build. Read the brief /sat/.ai/reports/REVIEW_BRIEF_b.md first. "
        "The directives are in /sat/.ai/_directives. Write the report to /out/R.md."
    )
    assert roles.review_prompt(fw, "b", path) == (
        "Mode 2 build review of b (data/b): the preconditions are /fw/.ai/reports/PRECONDITIONS_b.md, "
        "the anchor records are in /fw/.ai/reports/anchors/b. Write the report to /out/R.md."
    )
    assert roles.satellite_review_prompt(fw, sat, "b", path) == (
        "Mode 2 build review of b (/fw/data/b), a build of the satellite /sat. "
        "Read the brief /sat/.ai/reports/REVIEW_BRIEF_b.md first. The directives are in /sat/.ai/_directives, "
        "the anchor records in /sat/.ai/reports/anchors/b, and the gate reports are "
        "/sat/.ai/reports/GATE_<directive>_b.md. Write the report to /out/R.md."
    )
    step = cycle.NextStep(cycle.OPERATOR, "do it", None, stage="plan")
    assert roles.step_prompt(cycle.Cycle("b", (), step)) == "Build b (data/b), stage 'plan'. Your step: do it."


# --- session_stage_prompt, directly -----------------------------------------------------------------


def test_ad_hoc_rules(fw):
    make_build(fw)
    for role, kwargs in (("reviewer", {"plan": BUILD}), ("reviewer", {"build": BUILD}), ("architect", {"build": BUILD})):
        with pytest.raises(ValueError, match="--ad-hoc starts no stage"):
            roles.session_stage_prompt(fw, role, ad_hoc=True, **kwargs)
    for role, kwargs in (("integration", {"build": BUILD}), ("coding", {"build": BUILD}), ("console", {}), ("reviewer", {})):
        assert roles.session_stage_prompt(fw, role, ad_hoc=True, **kwargs) is None


@pytest.mark.parametrize("role", ["architect", "integration", "coding", "console"])
def test_plan_is_the_reviewers_only_even_for_an_open_role(fw, role):
    make_build(fw)
    with pytest.raises(ValueError, match="the 'reviewer' role takes --plan"):
        roles.session_stage_prompt(fw, role, plan=BUILD)


def test_an_open_role_and_coding_get_no_stage_prompt(fw):
    make_build(fw)
    assert roles.session_stage_prompt(fw, "console") is None
    assert roles.session_stage_prompt(fw, "coding", build=BUILD) is None
    assert roles.session_stage_prompt(fw, "architect") is None


def test_build_on_a_missing_directory_raises(fw):
    for role in ("reviewer", "architect", "integration", "coding"):
        with pytest.raises(FileNotFoundError):
            roles.session_stage_prompt(fw, role, build="ghost")


def test_a_satellite_integration_is_refused_before_the_cycle_is_read(tmp_path, fw):
    project = make_build(fw)
    make_sat(tmp_path, project)
    with pytest.raises(RuntimeError, match=f"deltactl session architect --build {BUILD}"):
        roles.session_stage_prompt(fw, "integration", build=BUILD)


def test_the_another_owner_refusal_is_the_header_and_the_cycles_last_two_lines(fw):
    project = make_build(fw)
    put(project / ".ai" / "foreman_state.json", json.dumps({"last_processed_milestone": 0}))
    lines = cycle.render(cycle.build_cycle(fw, BUILD))
    with pytest.raises(RuntimeError) as caught:
        roles.session_stage_prompt(fw, "architect", build=BUILD)
    assert str(caught.value) == (
        f"the next step on {BUILD} is not the Framework Architect's:\n  {lines[-2]}\n  {lines[-1]}"
    )


def test_a_bare_reviewer_ignores_a_session_naming_a_missing_build(tmp_path, monkeypatch, fw):
    monkeypatch.chdir(tmp_path)
    put(tmp_path / ".delta" / "session.json", json.dumps({"project": "ghost"}))
    assert roles.session_stage_prompt(fw, "reviewer") is None
