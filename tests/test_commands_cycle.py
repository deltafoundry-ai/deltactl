"""The `next`, `session` and `harvest` command module: DeltaConsoleCycle §4.4 cases 1 to 3."""

import pytest

from delta_console import cli, cycle, workflows
from delta_console.cli import CommandRegistry, build_parser, main, parse_arguments
from delta_console.commands.cycle import _cmd_harvest, _cmd_next, register


@pytest.fixture(autouse=True)
def _no_hook(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(workflows, "NEXT_REPORT", None)


def test_next_routes_to_its_handler_and_sets_the_hook():
    args = parse_arguments(["next"])

    assert args._handler is _cmd_next
    assert workflows.NEXT_REPORT is cycle.next_report
    assert (args.build, args.copy, args.command_only) == (None, False, False)


def test_command_is_read_into_command_only():
    args = parse_arguments(["next", "--build", "b1", "--command"])

    assert (args.build, args.command_only, args.copy) == ("b1", True, False)


# --- `session`: §4.4 case 2 -----------------------------------------------------------------------


@pytest.fixture
def recorded(monkeypatch):
    """`_cmd_session` replaced by a recorder of the arguments that reach it."""
    calls = []

    def record(args):
        calls.append(args)
        return 0

    monkeypatch.setattr("delta_console.commands.cycle._cmd_session", record)
    return calls


@pytest.fixture
def root(tmp_path, monkeypatch):
    path = tmp_path / "root"
    (path / "data" / "b1").mkdir(parents=True)
    (path / "data" / "sat").mkdir()
    monkeypatch.chdir(path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return path


def _session(root, *argv):
    return main(["session", *argv, "--framework-root", str(root)])


def test_session_project_reaches_the_handler_as_written(root, recorded):
    assert _session(root, "architect", "--project", "~/sat") == 0

    assert [args.project for args in recorded] == ["~/sat"]


def test_session_build_path_reaches_the_handler_as_the_builds_name(root, recorded):
    assert _session(root, "integration", "--build", "data/b1") == 0

    assert [args.build for args in recorded] == ["b1"]


def test_session_build_outside_data_is_refused(root, recorded, capsys):
    assert _session(root, "integration", "--build", "~/sat") == 2

    assert f"directly under {root}/data" in capsys.readouterr().err
    assert recorded == []


def test_session_declares_its_arguments():
    args = parse_arguments(["session", "gardener"])

    assert (args.role, args.project, args.plan, args.build, args.ad_hoc, args.model) == (
        "gardener",
        None,
        None,
        None,
        False,
        None,
    )


# --- `harvest` and the three commands together: §4.4 case 3 and Core §4.1 -------------------------


def test_register_adds_three_top_level_commands_and_no_group():
    parser, registry = build_parser()
    assert isinstance(registry, CommandRegistry)

    register(registry)

    assert registry.names() == ["harvest", "next", "session"]
    for name in registry.names():
        with pytest.raises(ValueError, match="registered twice"):
            registry.group(name)
    for argv in (["next"], ["session", "coding"], ["harvest"]):
        assert parser.parse_args([*argv, "--framework-root", "/x"]).framework_root == "/x"


def test_harvest_dispatches_this_modules_handler():
    assert parse_arguments(["harvest"])._handler is _cmd_harvest


@pytest.mark.parametrize("name", ["_cmd_next", "_cmd_session", "_cmd_harvest"])
def test_the_cli_module_holds_no_cycle_handler(name):
    assert not hasattr(cli, name)


# name -> the argv that reaches the leaf, up to where its build is given
LEAVES = {
    "next": ["next", "--build"],
    "harvest": ["harvest", "--build"],
    "session": ["session", "integration", "--build"],
}


def _replace_handler(monkeypatch, name):
    calls = []
    monkeypatch.setattr(
        f"delta_console.commands.cycle._cmd_{name}", lambda args: calls.append(args) or 0
    )
    return calls


@pytest.mark.parametrize("name", LEAVES)
def test_a_cwd_relative_build_reaches_each_handler_as_its_name(root, monkeypatch, name):
    calls = _replace_handler(monkeypatch, name)

    assert main([*LEAVES[name], "data/b1", "--framework-root", str(root)]) == 0

    assert [args.build for args in calls] == ["b1"]


# `-p` was never a flag of `next`: the retired `--project` alone is Core's case there.
@pytest.mark.parametrize(
    ("name", "flag"), [("next", "--project"), ("harvest", "--project"), ("harvest", "-p")]
)
def test_the_retired_project_flag_names_the_build_flag(root, monkeypatch, capsys, name, flag):
    calls = _replace_handler(monkeypatch, name)

    assert main([name, flag, "b1", "--framework-root", str(root)]) == 2

    assert "did you mean --build b1?" in capsys.readouterr().err
    assert calls == []


@pytest.mark.parametrize("name", LEAVES)
@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        ("/root-before", None, "/root-before"),
        ("/root-before", "/root-after", "/root-after"),
        (None, "/root-after", "/root-after"),
        (None, None, None),
    ],
)
def test_the_subcommand_flag_on_each_command(monkeypatch, name, before, after, expected):
    calls = _replace_handler(monkeypatch, name)
    head = [] if before is None else ["--framework-root", before]
    tail = [] if after is None else ["--framework-root", after]

    assert main([*head, *LEAVES[name], "b1", *tail]) == 0

    assert [args.framework_root for args in calls] == [expected]
