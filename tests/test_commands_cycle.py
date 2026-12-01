"""DeltaConsoleCycle's command module `delta_console/commands/cycle.py` (§4.4 REQUIRED 1)."""

import argparse

import pytest

from delta_console import cli
from delta_console import cycle
from delta_console import workflows
from delta_console.cli import CommandRegistry, parse_arguments
from delta_console.commands import cycle as cycle_commands


@pytest.fixture(autouse=True)
def unset_hook(monkeypatch):
    monkeypatch.setattr(workflows, "NEXT_REPORT", None)


def test_next_parses_to_this_modules_handler_and_sets_the_hook():
    assert workflows.NEXT_REPORT is None
    args = parse_arguments(["next"])
    assert args._handler is cycle_commands._cmd_next
    assert workflows.NEXT_REPORT is cycle.next_report


def test_register_adds_next_with_build_and_framework_root():
    parser = argparse.ArgumentParser()
    registry = CommandRegistry(parser.add_subparsers(dest="command"))
    cycle_commands.register(registry)
    assert "next" in registry.names()
    args = parser.parse_args(["next", "--build", "b1", "--framework-root", "/r"])
    assert (args.build, args.framework_root) == ("b1", "/r")
    assert args._handler is cycle_commands._cmd_next
    assert workflows.NEXT_REPORT is cycle.next_report


def test_the_handler_is_not_defined_in_cli():
    assert not hasattr(cli, "_cmd_next")
    assert cycle_commands._cmd_next.__module__ == "delta_console.commands.cycle"


# --------------------------------------------------------------------------------------------
# §4.4 2: `session`'s flags reach `_cmd_session` through Core's resolver
# --------------------------------------------------------------------------------------------


@pytest.fixture
def recorded(monkeypatch):
    """`_cmd_session` replaced by a recorder of the namespace it is given; no session starts."""
    seen = []

    def recorder(args):
        seen.append(args)
        return 0

    monkeypatch.setattr(cycle_commands, "_cmd_session", recorder)
    return seen


@pytest.fixture
def fw_root(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "sat").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    root = tmp_path / "fw-root"
    (root / "data" / "b7").mkdir(parents=True)
    return root.resolve()


def test_session_registers_with_this_modules_handler():
    args = parse_arguments(["session", "qa"])
    assert args._handler is cycle_commands._cmd_session
    assert args.role == "qa"
    assert not hasattr(cli, "_cmd_session")


def test_session_project_reaches_the_handler_as_written(recorded, fw_root):
    code = cli.main(["session", "architect", "--project", "~/sat", "--framework-root", str(fw_root)])
    assert code == 0
    assert [args.project for args in recorded] == ["~/sat"]


def test_session_build_as_a_path_under_data_reaches_the_handler_as_its_name(
    recorded, fw_root, monkeypatch
):
    monkeypatch.chdir(fw_root)
    code = cli.main(["session", "integration", "--build", "data/b7", "--framework-root", str(fw_root)])
    assert code == 0
    assert [args.build for args in recorded] == ["b7"]


def test_session_build_as_a_path_outside_data_exits_2(recorded, fw_root, capsys):
    code = cli.main(["session", "integration", "--build", "~/sat", "--framework-root", str(fw_root)])
    assert code == 2
    assert recorded == []
    assert f"directly under {fw_root}/data" in capsys.readouterr().err


# --------------------------------------------------------------------------------------------
# §4.4 3: `register` adds exactly `next`, `session` and `harvest`; Core §4.1 over them
# --------------------------------------------------------------------------------------------


def test_register_adds_exactly_next_session_and_harvest_with_no_group():
    parser = argparse.ArgumentParser()
    registry = CommandRegistry(parser.add_subparsers(dest="command"))
    cycle_commands.register(registry)
    assert registry.names() == ["harvest", "next", "session"]
    for name in ("next", "session", "harvest"):
        with pytest.raises(ValueError, match="registered twice"):
            registry.group(name).names()
    for argv in (["next"], ["session", "qa"], ["harvest"]):
        args = parser.parse_args([*argv, "--framework-root", "/r"])
        assert args.framework_root == "/r"


def test_harvest_dispatches_this_modules_handler():
    args = parse_arguments(["harvest", "--build", "b1"])
    assert args._handler is cycle_commands._cmd_harvest
    assert cycle_commands._cmd_harvest.__module__ == "delta_console.commands.cycle"


def test_cli_defines_no_cycle_handler():
    for name in ("_cmd_next", "_cmd_session", "_cmd_harvest"):
        assert not hasattr(cli, name)


CYCLE_LEAVES = {
    "next": (["next"], "_cmd_next"),
    "session": (["session", "integration"], "_cmd_session"),
    "harvest": (["harvest"], "_cmd_harvest"),
}


@pytest.fixture
def cycle_dispatched(monkeypatch):
    """Each cycle handler replaced by a recorder of its namespace; nothing runs."""
    calls: dict[str, list] = {}
    for _, dispatcher in CYCLE_LEAVES.values():
        calls[dispatcher] = []

        def record(args, _name=dispatcher):
            calls[_name].append(args)
            return 0

        monkeypatch.setattr(cycle_commands, dispatcher, record)
    return calls


@pytest.mark.parametrize("leaf", sorted(CYCLE_LEAVES))
def test_subcommand_flag_top_level_value_survives_on_every_cycle_leaf(cycle_dispatched, leaf):
    argv, dispatcher = CYCLE_LEAVES[leaf]
    assert cli.main(["--framework-root", "/top-root-value", *argv, "--build", "b7"]) == 0
    (args,) = cycle_dispatched[dispatcher]
    assert args.framework_root == "/top-root-value"


@pytest.mark.parametrize("leaf", sorted(CYCLE_LEAVES))
def test_subcommand_flag_subcommand_value_wins_on_every_cycle_leaf(cycle_dispatched, leaf):
    argv, dispatcher = CYCLE_LEAVES[leaf]
    assert cli.main(
        ["--framework-root", "/top-root-value", *argv, "--build", "b7",
         "--framework-root", "/sub-root-value"]
    ) == 0
    (args,) = cycle_dispatched[dispatcher]
    assert args.framework_root == "/sub-root-value"


@pytest.mark.parametrize("leaf", sorted(CYCLE_LEAVES))
def test_subcommand_flag_given_only_after_the_subcommand_is_not_none(cycle_dispatched, leaf):
    argv, dispatcher = CYCLE_LEAVES[leaf]
    assert cli.main([*argv, "--build", "b7", "--framework-root", "/sub-root-value"]) == 0
    (args,) = cycle_dispatched[dispatcher]
    assert args.framework_root == "/sub-root-value"


@pytest.mark.parametrize("leaf", sorted(CYCLE_LEAVES))
def test_cwd_relative_build_path_reaches_every_cycle_handler_as_its_name(
    cycle_dispatched, fw_root, monkeypatch, leaf
):
    monkeypatch.chdir(fw_root)
    argv, dispatcher = CYCLE_LEAVES[leaf]
    assert cli.main([*argv, "--build", "data/b7", "--framework-root", str(fw_root)]) == 0
    (args,) = cycle_dispatched[dispatcher]
    assert args.build == "b7"


@pytest.mark.parametrize(
    ("leaf", "flag"), [("next", "--project"), ("harvest", "--project"), ("harvest", "-p")]
)
def test_retired_project_on_next_and_harvest_exits_two_with_its_correction(
    cycle_dispatched, fw_root, capsys, leaf, flag
):
    argv, dispatcher = CYCLE_LEAVES[leaf]
    assert cli.main([*argv, flag, "b7", "--framework-root", str(fw_root)]) == 2
    assert "did you mean --build b7?" in capsys.readouterr().err
    assert cycle_dispatched[dispatcher] == []
