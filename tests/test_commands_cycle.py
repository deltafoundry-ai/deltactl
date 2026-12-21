"""§4.4: the registration of `next`, `session` and `harvest`, and the reporter Core is given."""

import inspect

import pytest

from delta_console import cli, roles, session, workflows
from delta_console.cli import build_parser, main, parse_arguments
from delta_console.commands.cycle import _cmd_harvest, _cmd_next, _cmd_session, register
from delta_console.cycle import next_report


def test_1_next_dispatches_to_cmd_next_and_sets_the_reporter(monkeypatch):
    monkeypatch.setattr(workflows, "NEXT_REPORT", None)
    args = parse_arguments(["next"])
    assert args._handler is _cmd_next
    assert workflows.NEXT_REPORT is next_report


def test_next_takes_build_and_the_framework_root(monkeypatch):
    monkeypatch.setattr(workflows, "NEXT_REPORT", None)
    parser, registry = build_parser()
    register(registry)
    args = parser.parse_args(["next", "--build", "b1", "--framework-root", "/r-x"])
    assert (args.build, args.framework_root) == ("b1", "/r-x")


# ---- session: registration, §4.4 2 and where the role helpers live --------------------------------

ROLE_HELPERS = (
    "is_open_role",
    "project_persona",
    "offered_roles",
    "_near_builtin",
    "_open_role_checkout",
    "persona_path",
    "available_roles",
    "refuse_project",
    "session_satellite",
    "session_cwd",
    "session_env",
    "session_argv",
    "session_banner",
    "_report_path",
    "review_brief",
    "plan_review_prompt",
    "satellite_plan_review_prompt",
    "review_prompt",
    "satellite_review_prompt",
    "step_prompt",
    "session_stage_prompt",
)
ROLE_CONSTANTS = (
    "SESSION_PERSONAS",
    "PROJECT_PERSONA",
    "TARGET_ROLES",
    "PARENT_ROLES",
    "OPEN_ROLE_FORM",
)


def test_session_is_registered_beside_next(monkeypatch):
    monkeypatch.setattr(workflows, "NEXT_REPORT", None)
    args = parse_arguments(["session", "any-string"])
    assert args._handler is _cmd_session
    assert (args.role, args.project, args.plan, args.build, args.ad_hoc, args.model) == (
        "any-string",
        None,
        None,
        None,
        False,
        None,
    )
    assert workflows.NEXT_REPORT is next_report


@pytest.fixture
def recorder(monkeypatch, tmp_path):
    """`_cmd_session` replaced, from a framework root that is the cwd."""
    root = (tmp_path / "fw").resolve()
    (root / "data" / "b1").mkdir(parents=True)
    monkeypatch.chdir(root)
    monkeypatch.setattr(workflows, "NEXT_REPORT", None)
    calls = []

    def record(args):
        calls.append(args)
        return 0

    monkeypatch.setattr("delta_console.commands.cycle._cmd_session", record)
    return root, calls


def test_4_4_2_project_reaches_the_handler_as_written(recorder):
    root, calls = recorder
    argv = ["--framework-root", str(root), "session", "architect", "--project", "~/sat"]
    assert main(argv) == 0
    assert [args.project for args in calls] == ["~/sat"]


def test_4_4_2_a_build_path_under_data_becomes_its_name(recorder):
    root, calls = recorder
    argv = ["--framework-root", str(root), "session", "integration", "--build", "data/b1"]
    assert main(argv) == 0
    assert [args.build for args in calls] == ["b1"]


def test_4_4_2_a_build_path_elsewhere_is_refused(recorder, capsys):
    root, calls = recorder
    argv = ["--framework-root", str(root), "session", "integration", "--build", "~/sat"]
    assert main(argv) == 2
    assert "directly under <root>/data" in capsys.readouterr().err
    assert calls == []


@pytest.mark.parametrize("name", ROLE_HELPERS)
def test_each_role_helper_is_defined_in_roles(name):
    assert getattr(roles, name).__module__ == "delta_console.roles"
    for module in (cli, session, inspect.getmodule(register)):
        found = getattr(module, name, None)
        assert found is None or found.__module__ == "delta_console.roles"


@pytest.mark.parametrize("name", ROLE_CONSTANTS)
def test_no_role_constant_outside_roles(name):
    assert hasattr(roles, name)
    for module in (cli, session, inspect.getmodule(register)):
        assert not hasattr(module, name)


def test_the_handler_is_the_command_modules():
    assert _cmd_session.__module__ == "delta_console.commands.cycle"


# ---- harvest: §4.4 3 and Core §4.1 over Cycle's three commands ------------------------------------


@pytest.fixture
def registry_of_cycle(monkeypatch):
    """A fresh registry holding what this module registers, and nothing else."""
    monkeypatch.setattr(workflows, "NEXT_REPORT", None)
    parser, registry = build_parser()
    register(registry)
    return parser, registry


def test_4_4_3_register_adds_exactly_three_commands_and_no_group(registry_of_cycle):
    parser, registry = registry_of_cycle
    assert registry.names() == ["harvest", "next", "session"]
    for words in (["harvest"], ["next"], ["session", "architect"]):
        args = parser.parse_args([*words, "--framework-root", "/r-x"])
        assert args.framework_root == "/r-x"
        with pytest.raises(ValueError, match="registered twice"):
            registry.group(words[0])


def test_4_4_3_harvest_dispatches_this_modules_handler(monkeypatch):
    monkeypatch.setattr(workflows, "NEXT_REPORT", None)
    args = parse_arguments(["harvest"])
    assert args._handler is _cmd_harvest
    assert _cmd_harvest.__module__ == "delta_console.commands.cycle"
    assert (args.build, args.retrospective, args.out, args.backlog, args.no_backlog) == (
        None,
        None,
        None,
        None,
        False,
    )
    for name in ("_cmd_next", "_cmd_session", "_cmd_harvest"):
        assert not hasattr(cli, name)


@pytest.mark.parametrize("words", [["session", "architect"], ["next"], ["harvest"]])
def test_core_4_1_1_top_level_root_survives_and_the_subcommand_wins(monkeypatch, words):
    monkeypatch.setattr(workflows, "NEXT_REPORT", None)
    top = parse_arguments(["--framework-root", "/top-root-x", *words])
    assert top.framework_root == "/top-root-x"
    both = parse_arguments(
        ["--framework-root", "/top-root-x", *words, "--framework-root", "/sub-root-y"]
    )
    assert both.framework_root == "/sub-root-y"
    only_sub = parse_arguments([*words, "--framework-root", "/sub-root-y"])
    assert only_sub.framework_root == "/sub-root-y"


@pytest.fixture
def replaced(monkeypatch, tmp_path):
    """Each of the three handlers replaced, from a framework root that is the cwd."""
    root = (tmp_path / "fw").resolve()
    (root / "data" / "b1").mkdir(parents=True)
    monkeypatch.chdir(root)
    monkeypatch.setattr(workflows, "NEXT_REPORT", None)
    calls = []

    def record(args):
        calls.append(args)
        return 0

    for name in ("_cmd_next", "_cmd_session", "_cmd_harvest"):
        monkeypatch.setattr(f"delta_console.commands.cycle.{name}", record)
    return root, calls


@pytest.mark.parametrize("words", [["next"], ["harvest"], ["session", "integration"]])
def test_core_4_1_the_cwd_relative_build_reaches_the_handler_as_its_name(replaced, words):
    root, calls = replaced
    assert main(["--framework-root", str(root), *words, "--build", "data/b1"]) == 0
    assert [args.build for args in calls] == ["b1"]


@pytest.mark.parametrize("words", [["next", "--project"], ["harvest", "--project"], ["harvest", "-p"]])
def test_core_4_1_5_the_retired_project_option_is_refused(replaced, capsys, words):
    root, calls = replaced
    assert main(["--framework-root", str(root), *words, "b1"]) == 2
    assert "did you mean --build b1?" in capsys.readouterr().err
    assert calls == []


@pytest.mark.parametrize("command", ["next", "harvest"])
def test_core_4_1_5_the_retired_options_are_not_in_the_help(registry_of_cycle, capsys, command):
    parser, _ = registry_of_cycle
    with pytest.raises(SystemExit):
        parser.parse_args([command, "--help"])
    out = capsys.readouterr().out
    assert "--build" in out
    assert "--project" not in out and " -p " not in out


# ---- harvest: the arguments, through the real handler ---------------------------------------------


@pytest.fixture
def harvestable(monkeypatch, tmp_path):
    """A build whose harvest would write both files, so a refusal has something to hold back."""
    root = (tmp_path / "fw").resolve()
    (root / "data" / "b1" / ".ai").mkdir(parents=True)
    (root / "data" / "b1" / ".ai" / "RETROSPECTIVE.md").write_text(
        "## Milestone 1 - T\n### Future Improvements\n- one\n", encoding="utf-8"
    )
    monkeypatch.chdir(root)
    monkeypatch.setattr(workflows, "NEXT_REPORT", None)
    return root


def test_4_3_6_neither_flag_exits_2_naming_both(harvestable, capsys):
    root = harvestable
    assert main(["--framework-root", str(root), "harvest"]) == 2
    err = capsys.readouterr().err
    assert "--build" in err and "--retrospective" in err
    assert not (root / ".ai").exists()


@pytest.mark.parametrize("flag", ["--project", "-p"])
def test_4_3_6_a_retired_option_writes_nothing(harvestable, capsys, flag):
    root = harvestable
    argv = ["--framework-root", str(root), "harvest", "--build", "b1", flag, "b1"]
    assert main(argv) == 2
    assert "did you mean --build b1?" in capsys.readouterr().err
    assert not (root / ".ai").exists()


def test_a_missing_retrospective_is_a_file_not_found(harvestable, capsys):
    root = harvestable
    argv = ["--framework-root", str(root), "harvest", "--build", "gone-b9"]
    source = root / "data" / "gone-b9" / ".ai" / "RETROSPECTIVE.md"

    args = parse_arguments(argv)
    with pytest.raises(FileNotFoundError) as raised:
        args._handler(args)
    assert str(raised.value) == f"no retrospective at {source}"

    assert main(argv) == 2
    assert f"error: no retrospective at {source}" in capsys.readouterr().err
    assert not (root / ".ai").exists()
