"""The CLI shell, its error boundary, the help block and the registry (DeltaConsoleCore §4.1)."""

import argparse
import ast
import importlib
import json
import os
import subprocess
import sys
import tomllib
import types
from pathlib import Path

import pytest

from delta_console import cli
from delta_console.cli import (
    CommandRegistry,
    _wants_top_level_help,
    add_build_flag,
    build_parser,
    did_you_mean_build,
    discover_commands,
    main,
    parse_arguments,
    resolve_framework_root,
)
from delta_console.framework import FrameworkUnavailable

PROJECT_ROOT = Path(cli.__file__).resolve().parent.parent
THIS_FILE = Path(__file__).resolve()


# --------------------------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------------------------


@pytest.fixture
def commands(monkeypatch):
    """Install a register function as the only command module `main` discovers."""

    def install(register):
        def fake_discover(registry, package=None):
            register(registry)
            return ["under_test"]

        monkeypatch.setattr(cli, "discover_commands", fake_discover)

    return install


@pytest.fixture
def root(tmp_path):
    """A framework root holding one build, `build-b`."""
    path = tmp_path / "fw-root"
    (path / "data" / "build-b").mkdir(parents=True)
    return path


class Recorder:
    def __init__(self, value=0):
        self.calls: list[argparse.Namespace] = []
        self.value = value

    def __call__(self, args):
        self.calls.append(args)
        return self.value


def _raising(exc):
    def handler(args):
        raise exc

    return handler


def _context_lines(out: str) -> dict[str, str]:
    lines = out.splitlines()
    start = lines.index("context:")
    return {
        line.strip().split(":", 1)[0]: line
        for line in lines[start + 1 : start + 4]
    }


# --------------------------------------------------------------------------------------------
# §7.1 [CLI]
# --------------------------------------------------------------------------------------------


def test_main_help_exits_zero(capsys, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0
    assert "usage: deltactl" in capsys.readouterr().out


def test_parse_arguments_parses_a_subcommand(commands):
    handler = Recorder()
    commands(lambda registry: registry.command("leaf", help="a leaf", handler=handler))
    args = parse_arguments(["leaf"])
    assert args.command == "leaf"
    assert args._handler is handler


def test_no_root_anywhere_exits_two_with_a_clean_message(commands, capsys):
    commands(
        lambda registry: registry.command(
            "leaf", help="a leaf", handler=lambda a: resolve_framework_root(a.framework_root) and 0
        )
    )
    with pytest.raises(SystemExit) as exc:
        main(["leaf"])
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert err.startswith("error: ")
    assert "Traceback" not in err
    assert "$DELTA_FRAMEWORK_ROOT" in err


def test_root_that_is_not_a_directory_exits_two(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        resolve_framework_root(str(tmp_path / "no-such-root"))
    assert exc.value.code == 2
    assert capsys.readouterr().err.startswith("error: ")


def test_empty_framework_root_flag_falls_back_to_env(root, monkeypatch):
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", str(root))
    assert resolve_framework_root("") == root.resolve()


def test_framework_root_flag_wins_over_env(root, tmp_path, monkeypatch):
    other = tmp_path / "env-root-other"
    other.mkdir()
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", str(other))
    assert resolve_framework_root(str(root)) == root.resolve()


def test_framework_unavailable_exits_three(commands, capsys):
    commands(
        lambda registry: registry.command(
            "leaf", help="a leaf", handler=_raising(FrameworkUnavailable("stack down"))
        )
    )
    assert main(["leaf"]) == 3
    assert capsys.readouterr().err == "error: stack down\n"


@pytest.mark.parametrize(
    "exc",
    [
        ValueError("bad value"),
        FileNotFoundError("no file"),
        RuntimeError("broke"),
        subprocess.CalledProcessError(1, ["git", "status"]),
    ],
)
def test_typed_errors_exit_two(commands, capsys, exc):
    commands(lambda registry: registry.command("leaf", help="a leaf", handler=_raising(exc)))
    assert main(["leaf"]) == 2
    err = capsys.readouterr().err
    assert err == f"error: {exc}\n"


def test_timeout_exits_two_with_one_error_line_naming_command_and_timeout(commands, capsys):
    exc = subprocess.TimeoutExpired(["poetry", "run", "python", "plan.py"], 37)
    commands(lambda registry: registry.command("leaf", help="a leaf", handler=_raising(exc)))
    assert main(["leaf"]) == 2
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 1
    assert lines[0].startswith("error: ")
    assert "plan.py" in lines[0]
    assert "37" in lines[0]


def test_system_exit_propagates(commands):
    commands(lambda registry: registry.command("leaf", help="a leaf", handler=_raising(SystemExit(7))))
    with pytest.raises(SystemExit) as exc:
        main(["leaf"])
    assert exc.value.code == 7


def test_handler_return_value_is_mains(commands):
    commands(lambda registry: registry.command("leaf", help="a leaf", handler=Recorder(value=5)))
    assert main(["leaf"]) == 5


def test_command_name_by_value():
    assert build_parser()[0].prog == "deltactl"
    with open(PROJECT_ROOT / "pyproject.toml", "rb") as fh:
        project = tomllib.load(fh)
    assert project["project"]["name"] == "deltactl"
    assert project["project"]["scripts"] == {"deltactl": "delta_console.cli:main"}
    assert "delta" not in project["project"]["scripts"]


# --------------------------------------------------------------------------------------------
# §4.1 [The framework root]
# --------------------------------------------------------------------------------------------


def test_relative_root_flag_resolves_to_absolute(root, tmp_path, monkeypatch):
    elsewhere = tmp_path / "unrelated-cwd"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    result = resolve_framework_root("../fw-root")
    assert result.is_absolute()
    assert result == root.resolve()


def test_relative_root_env_resolves_to_absolute(root, tmp_path, monkeypatch):
    elsewhere = tmp_path / "unrelated-cwd"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", "../fw-root")
    result = resolve_framework_root(None)
    assert result.is_absolute()
    assert result == root.resolve()


def test_relative_root_reaches_handler_resolved(root, tmp_path, monkeypatch, commands):
    seen = []
    commands(
        lambda registry: registry.command(
            "leaf",
            help="a leaf",
            handler=lambda a: seen.append(resolve_framework_root(a.framework_root)) or 0,
        )
    )
    elsewhere = tmp_path / "unrelated-cwd"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert main(["--framework-root", "../fw-root", "leaf"]) == 0
    assert seen == [root.resolve()]


# --------------------------------------------------------------------------------------------
# §4.1 [The help block]
# --------------------------------------------------------------------------------------------


def _write_session(directory: Path, **fields) -> None:
    (directory / ".delta").mkdir(parents=True, exist_ok=True)
    (directory / ".delta" / "session.json").write_text(json.dumps(fields))


def test_help_block_three_lines_from_session_and_env_root(root, tmp_path, monkeypatch, capsys):
    cwd = tmp_path / "operator-cwd"
    cwd.mkdir()
    _write_session(cwd, project="build-b", thread="thread-7")
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", str(root))
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0
    lines = _context_lines(capsys.readouterr().out)
    assert lines["console"].startswith(f"  console:        {PROJECT_ROOT}")
    assert lines["framework root"] == (
        f"  framework root: {root.resolve()}  (from $DELTA_FRAMEWORK_ROOT)"
    )
    assert lines["target project"] == (
        "  target project: build-b (thread-7)  [session: .delta/session.json]"
    )


def test_help_block_with_no_root_and_no_session(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0
    lines = _context_lines(capsys.readouterr().out)
    assert lines["framework root"].startswith("  framework root: not set — ")
    assert lines["target project"].startswith("  target project: none — ")


def test_help_block_flag_root_wins_and_names_its_source(root, tmp_path, monkeypatch, capsys):
    env_root = tmp_path / "env-root-decoy"
    env_root.mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", str(env_root))
    with pytest.raises(SystemExit):
        main(["--framework-root", str(root), "--help"])
    line = _context_lines(capsys.readouterr().out)["framework root"]
    assert line == f"  framework root: {root.resolve()}  (from --framework-root)"
    assert "env-root-decoy" not in line


def test_help_block_root_not_a_directory_is_reported(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as exc:
        main(["--framework-root", str(tmp_path / "missing-root"), "--help"])
    assert exc.value.code == 0
    line = _context_lines(capsys.readouterr().out)["framework root"]
    assert "NOT A DIRECTORY" in line


def test_help_block_flags_a_project_not_under_data(root, tmp_path, monkeypatch, capsys):
    cwd = tmp_path / "operator-cwd"
    cwd.mkdir()
    _write_session(cwd, project="ghost-build", thread="t1")
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", str(root))
    with pytest.raises(SystemExit):
        main(["--help"])
    line = _context_lines(capsys.readouterr().out)["target project"]
    assert f"— not under {root.resolve()}/data/" in line


def test_help_block_present_project_is_not_flagged(root, tmp_path, monkeypatch, capsys):
    cwd = tmp_path / "operator-cwd"
    cwd.mkdir()
    _write_session(cwd, project="build-b", thread="t1")
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", str(root))
    with pytest.raises(SystemExit):
        main(["--help"])
    assert "not under" not in _context_lines(capsys.readouterr().out)["target project"]


def test_subcommand_help_has_no_block(commands, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    commands(lambda registry: registry.command("run", help="run a build", handler=Recorder()))
    with pytest.raises(SystemExit) as exc:
        main(["run", "--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "usage: deltactl run" in out
    assert "context:" not in out


def test_wants_top_level_help():
    assert _wants_top_level_help(["-h"], ["run"]) is True
    assert _wants_top_level_help(["--framework-root", "x", "--help"], ["run"]) is True
    assert _wants_top_level_help(["run", "--help"], ["run"]) is False
    assert _wants_top_level_help(["run"], ["run"]) is False


def test_help_block_session_path_by_value(root, tmp_path, monkeypatch, capsys):
    cwd = tmp_path / "operator-cwd"
    cwd.mkdir()
    _write_session(cwd, project="ghost-build", thread="t1")
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", str(root))
    with pytest.raises(SystemExit):
        main(["--help"])
    line = _context_lines(capsys.readouterr().out)["target project"]
    assert line.endswith("  [session: .delta/session.json]")


# --------------------------------------------------------------------------------------------
# §4.1 [A build given as a path]
# --------------------------------------------------------------------------------------------


@pytest.fixture
def build_leaves(commands):
    """Two leaves taking `--build`: `opt` (not required) and `req` (required)."""
    handlers = {"opt": Recorder(), "req": Recorder()}

    def register(registry):
        add_build_flag(registry.command("opt", help="optional build", handler=handlers["opt"]))
        add_build_flag(
            registry.command("req", help="required build", handler=handlers["req"]), required=True
        )

    commands(register)
    return handlers


def test_build_as_absolute_path_reaches_handler_as_name(build_leaves, root, monkeypatch):
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", str(root))
    assert main(["opt", "--build", str(root / "data" / "build-b")]) == 0
    assert build_leaves["opt"].calls[-1].build == "build-b"


def test_build_as_cwd_relative_path_reaches_handler_as_name(build_leaves, root, monkeypatch):
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", str(root))
    monkeypatch.chdir(root)
    assert main(["req", "--build", "data/build-b"]) == 0
    assert build_leaves["req"].calls[-1].build == "build-b"


def test_build_as_home_path_reaches_handler_as_name(build_leaves, root, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(root / "data")
    assert main(["--framework-root", str(root), "opt", "--build", "~/fw-root/data/build-b"]) == 0
    assert build_leaves["opt"].calls[-1].build == "build-b"


def test_build_as_path_with_subcommand_root_flag(build_leaves, root):
    assert main(["opt", "--build", str(root / "data" / "build-b"), "--framework-root", str(root)]) == 0
    assert build_leaves["opt"].calls[-1].build == "build-b"


@pytest.mark.parametrize(
    "case",
    ["outside", "below-build", "dotdot-escape", "bare-dot", "bare-dotdot"],
)
def test_build_path_not_directly_under_data_is_refused(
    build_leaves, root, tmp_path, monkeypatch, capsys, case
):
    (tmp_path / "outside-dir").mkdir()
    (root / "data" / "build-b" / "sub").mkdir()
    (root / "outside-sibling").mkdir()
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", str(root))
    monkeypatch.chdir(root / "data")
    value = {
        "outside": str(tmp_path / "outside-dir"),
        "below-build": "build-b/sub",
        "dotdot-escape": "build-b/../../outside-sibling",
        "bare-dot": ".",
        "bare-dotdot": "..",
    }[case]
    assert main(["opt", "--build", value]) == 2
    assert f"directly under {root.resolve()}/data" in capsys.readouterr().err
    assert build_leaves["opt"].calls == []


@pytest.mark.parametrize("bare", [".", ".."])
def test_a_bare_dot_from_inside_a_build_is_still_refused(
    build_leaves, root, monkeypatch, capsys, bare
):
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", str(root))
    monkeypatch.chdir(root / "data" / "build-b")  # "." resolves to a build here
    assert main(["opt", "--build", bare]) == 2
    assert f"directly under {root.resolve()}/data" in capsys.readouterr().err
    assert build_leaves["opt"].calls == []


def test_build_plain_name_passes_unchanged(build_leaves, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert main(["opt", "--build", "some-build-name"]) == 0
    assert build_leaves["opt"].calls[-1].build == "some-build-name"


@pytest.mark.parametrize("leaf", ["opt", "req"])
def test_retired_project_is_refused_with_its_correction(
    build_leaves, root, monkeypatch, capsys, leaf
):
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", str(root))
    assert main([leaf, "--project", "build-b"]) == 2
    assert "did you mean --build build-b?" in capsys.readouterr().err
    assert build_leaves[leaf].calls == []


def test_retired_project_is_refused_before_a_missing_build(build_leaves, capsys):
    assert main(["req", "--project", "build-b"]) == 2
    err = capsys.readouterr().err
    assert "did you mean --build build-b?" in err
    assert "is required" not in err


@pytest.mark.parametrize("leaf", ["opt", "req"])
def test_retired_project_absent_from_leaf_help(build_leaves, capsys, leaf):
    with pytest.raises(SystemExit):
        main([leaf, "--help"])
    out = capsys.readouterr().out
    assert "--build" in out
    assert "--project" not in out


def test_required_build_marked_in_help_and_not_argparse_required():
    parser = argparse.ArgumentParser()
    add_build_flag(parser, required=True, help="the build")
    action = next(a for a in parser._actions if "--build" in a.option_strings)
    assert action.required is False
    assert action.help == "the build (required)"
    assert parser.parse_args([]).build_required is True


def test_missing_required_build_exits_two(build_leaves, capsys):
    assert main(["req"]) == 2
    assert "--build <name> is required" in capsys.readouterr().err
    assert build_leaves["req"].calls == []


def test_missing_optional_build_dispatches(build_leaves):
    assert main(["opt"]) == 0
    assert build_leaves["opt"].calls[-1].build is None


def test_did_you_mean_build(root, tmp_path, monkeypatch):
    cwd = tmp_path / "operator-cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    assert did_you_mean_build(root, "build-b") == " — did you mean --build build-b?"
    assert did_you_mean_build(root, "no-such-build") == ""
    (cwd / "build-b").mkdir()
    assert did_you_mean_build(root, "build-b") == ""


# --------------------------------------------------------------------------------------------
# §4.1 [The subcommand flag]
# --------------------------------------------------------------------------------------------


def _register_tree(registry):
    registry.command("leaf", help="a leaf", handler=Recorder())
    group = registry.group("grp", help="a group")
    group.command("inner", help="an inner leaf", handler=Recorder())


@pytest.mark.parametrize("path", [["leaf"], ["grp", "inner"]])
def test_subcommand_flag_top_level_value_survives(commands, path):
    commands(_register_tree)
    args = parse_arguments(["--framework-root", "/top-root-value", *path])
    assert args.framework_root == "/top-root-value"


@pytest.mark.parametrize("path", [["leaf"], ["grp", "inner"]])
def test_subcommand_flag_subcommand_value_wins(commands, path):
    commands(_register_tree)
    args = parse_arguments(
        ["--framework-root", "/top-root-value", *path, "--framework-root", "/sub-root-value"]
    )
    assert args.framework_root == "/sub-root-value"


@pytest.mark.parametrize("path", [["leaf"], ["grp", "inner"]])
def test_subcommand_flag_given_only_after_subcommand(commands, path):
    commands(_register_tree)
    args = parse_arguments([*path, "--framework-root", "/sub-root-value"])
    assert args.framework_root == "/sub-root-value"


@pytest.mark.parametrize("path", [["leaf"], ["grp", "inner"]])
def test_subcommand_flag_given_nowhere_is_none(commands, path):
    commands(_register_tree)
    assert parse_arguments(path).framework_root is None


def _subparser_actions(parser):
    return [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]


def _leaf_flag_faults(parser, path=()):
    """Each leaf below `parser` lacking `--framework-root`, or declaring it not SUPPRESS'd."""
    faults = []
    for action in _subparser_actions(parser):
        for name, child in action.choices.items():
            child_path = (*path, name)
            if _subparser_actions(child):
                faults += _leaf_flag_faults(child, child_path)
                continue
            flag = [a for a in child._actions if "--framework-root" in a.option_strings]
            if not flag:
                faults.append((" ".join(child_path), "missing"))
            elif flag[0].default is not argparse.SUPPRESS:
                faults.append((" ".join(child_path), f"default {flag[0].default!r}"))
    return faults


def test_every_discovered_leaf_declares_the_flag_suppressed():
    parser, registry = build_parser()
    discover_commands(registry)
    assert _leaf_flag_faults(parser) == []


def test_every_registered_leaf_at_any_depth_declares_the_flag_suppressed():
    parser, registry = build_parser()
    _register_tree(registry)
    registry.group("empty-grp")
    assert _leaf_flag_faults(parser) == []


def test_leaf_walk_catches_a_leaf_without_the_flag():
    parser, registry = build_parser()
    _register_tree(registry)
    group = registry.group("grp")
    group._subparsers.add_parser("rogue")
    plain = argparse.ArgumentParser()
    plain_sub = plain.add_subparsers()
    plain_sub.add_parser("bad").add_argument("--framework-root", default=None)
    assert _leaf_flag_faults(parser) == [("grp rogue", "missing")]
    assert _leaf_flag_faults(plain) == [("bad", "default None")]


# --------------------------------------------------------------------------------------------
# §4.1 [The command registry]
# --------------------------------------------------------------------------------------------


class _OrderRecorder:
    def __init__(self):
        self.calls: list[str] = []


def _make_package(tmp_path, monkeypatch, name, modules):
    """A temporary command package `name` holding `modules`, dropped from sys.modules after."""
    pkg = tmp_path / name
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    for module, body in modules.items():
        (pkg / f"{module}.py").write_text(body)
    monkeypatch.syspath_prepend(str(tmp_path))
    for module in (name, *(f"{name}.{m}" for m in modules)):
        # Recorded as absent, so the test's teardown drops whatever import put there.
        monkeypatch.delitem(sys.modules, module, raising=False)
        monkeypatch.setitem(sys.modules, module, None)
        del sys.modules[module]
    importlib.invalidate_caches()
    return importlib.import_module(name)


_RECORDING_MODULE = "def register(registry):\n    registry.calls.append({name!r})\n"


@pytest.mark.parametrize("listed", [["b", "a"], ["a", "b"]])
def test_discover_commands_registers_in_sorted_order(tmp_path, monkeypatch, listed):
    name = f"cmdpkg_order_{'_'.join(listed)}"
    package = _make_package(
        tmp_path,
        monkeypatch,
        name,
        {m: _RECORDING_MODULE.format(name=m) for m in ("b", "a")},
    )
    real = cli.pkgutil.iter_modules

    def listed_order(path):
        infos = {info.name: info for info in real(path)}
        return [infos[n] for n in listed]

    monkeypatch.setattr(cli.pkgutil, "iter_modules", listed_order)
    recorder = _OrderRecorder()
    assert discover_commands(recorder, package) == ["a", "b"]
    assert recorder.calls == ["a", "b"]


def test_discover_commands_over_a_real_package(tmp_path, monkeypatch):
    package = _make_package(
        tmp_path,
        monkeypatch,
        "cmdpkg_real",
        {m: _RECORDING_MODULE.format(name=m) for m in ("b", "a")},
    )
    recorder = _OrderRecorder()
    assert discover_commands(recorder, package) == ["a", "b"]
    assert recorder.calls == ["a", "b"]


def test_discover_commands_refuses_a_module_without_register(tmp_path, monkeypatch):
    package = _make_package(
        tmp_path,
        monkeypatch,
        "cmdpkg_missing",
        {"a": _RECORDING_MODULE.format(name="a"), "noreg": "VALUE = 1\n"},
    )
    with pytest.raises(TypeError) as exc:
        discover_commands(_OrderRecorder(), package)
    assert str(exc.value) == "cmdpkg_missing.noreg has no register()"


def test_discover_commands_defaults_to_the_commands_package():
    parser, registry = build_parser()
    names = discover_commands(registry)
    assert names == sorted(names)


def test_leaves_reach_their_own_handlers_through_main(commands):
    top, inner = Recorder(value=11), Recorder(value=22)
    leaves = {}

    def register(registry):
        leaves["top"] = registry.command("top", help="top leaf", handler=top)
        leaves["top"].add_argument("--flavour")
        leaves["inner"] = registry.group("grp", help="g").command(
            "inner", help="inner leaf", handler=inner
        )
        leaves["inner"].add_argument("item")

    commands(register)
    assert main(["top", "--flavour", "mint"]) == 11
    assert main(["grp", "inner", "thing"]) == 22
    assert [a.flavour for a in top.calls] == ["mint"]
    assert [a.item for a in inner.calls] == ["thing"]
    for parser in leaves.values():
        flag = next(a for a in parser._actions if "--framework-root" in a.option_strings)
        assert flag.default is argparse.SUPPRESS
        assert flag.help == "the Directive Loop root (default: $DELTA_FRAMEWORK_ROOT)"


def test_group_parser_gets_no_handler_and_no_flag():
    parser, registry = build_parser()
    group = registry.group("grp", help="g")
    assert not any("--framework-root" in a.option_strings for a in group.parser._actions)
    assert group.parser.get_default("_handler") is None


def test_group_asked_again_is_the_same_group(commands):
    first, second = Recorder(value=1), Recorder(value=2)

    def register(registry):
        registry.group("promote", help="promotion").command("gaps", help="g", handler=first)
        again = registry.group("promote")
        again.command("release", help="r", handler=second)
        assert again is registry.group("promote", help="promotion")
        assert registry.group("promote").names() == ["gaps", "release"]

    commands(register)
    assert main(["promote", "gaps"]) == 1
    assert main(["promote", "release"]) == 2
    args = parse_arguments(["promote", "release"])
    assert args.promote_subcommand == "release"


def test_group_asked_with_different_help_raises():
    parser, registry = build_parser()
    registry.group("promote", help="promotion")
    with pytest.raises(ValueError) as exc:
        registry.group("promote", help="something else")
    assert str(exc.value) == "group 'promote' already has help 'promotion'"


def test_group_subcommand_is_required(commands):
    commands(lambda registry: registry.group("grp", help="g").command("x", help="x", handler=Recorder()))
    with pytest.raises(SystemExit) as exc:
        main(["grp"])
    assert exc.value.code == 2


@pytest.mark.parametrize(
    "case, expected",
    [
        ("command twice", "command 'x' registered twice"),
        ("group named as command", "command 'x' registered twice"),
        ("command named as group", "command 'x' registered twice"),
        ("leaf twice in group", "command 'x leaf' registered twice"),
    ],
)
def test_duplicates_raise(case, expected):
    parser, registry = build_parser()
    handler = Recorder()
    if case == "command twice":
        registry.command("x", help="x", handler=handler)
        call = lambda: registry.command("x", help="x", handler=handler)  # noqa: E731
    elif case == "group named as command":
        registry.command("x", help="x", handler=handler)
        call = lambda: registry.group("x")  # noqa: E731
    elif case == "command named as group":
        registry.group("x", help="x")
        call = lambda: registry.command("x", help="x", handler=handler)  # noqa: E731
    else:
        registry.group("x").command("leaf", help="l", handler=handler)
        call = lambda: registry.group("x").command("leaf", help="l", handler=handler)  # noqa: E731
    with pytest.raises(ValueError) as exc:
        call()
    assert str(exc.value) == expected


def test_cli_ast_names_no_command_module_and_no_dispatch():
    tree = ast.parse((PROJECT_ROOT / "delta_console" / "cli.py").read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("delta_console.commands.")
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            assert not module.startswith("delta_console.commands.")
            if module == "delta_console.commands":
                pytest.fail("cli.py imports from delta_console.commands")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            assert not node.name.startswith("_cmd_")
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                assert not (isinstance(target, ast.Name) and target.id == "_DISPATCH")


def test_names_sorted():
    parser, registry = build_parser()
    registry.command("zeta", help="z", handler=Recorder())
    registry.group("alpha", help="a")
    assert registry.names() == ["alpha", "zeta"]
    group = registry.group("beta")
    assert group.names() == []
    for leaf in ("two", "one", "three"):
        group.command(leaf, help=leaf, handler=Recorder())
    assert group.names() == ["one", "three", "two"]


def test_build_parser_returns_an_empty_registry():
    parser, registry = build_parser()
    assert isinstance(registry, CommandRegistry)
    assert registry.names() == []


# --------------------------------------------------------------------------------------------
# §7.1 [Suite isolation]: each runs the suite's own fixtures in a child pytest
# --------------------------------------------------------------------------------------------


def test_isolation_probe_framework_root_absent():
    """Run by the suite and by the child pytest below, with the shell setting a decoy."""
    assert "DELTA_FRAMEWORK_ROOT" not in os.environ


def test_isolation_probe_git_commit_without_host_config(tmp_path):
    """Run by the suite and by the child pytest below, with the shell's decoy git config."""
    repo = tmp_path / "fresh-repo"
    repo.mkdir()

    def git(*argv, check=True):
        return subprocess.run(
            ["git", *argv], cwd=repo, capture_output=True, text=True, timeout=10, check=check
        )

    git("init", "-q")
    (repo / "file.txt").write_text("content\n")
    git("add", "file.txt")
    git("-c", "user.name=Probe", "-c", "user.email=probe@example.invalid", "commit", "-q", "-m", "c")
    assert git("config", "--get", "commit.gpgsign", check=False).returncode == 1
    assert git("config", "--get", "core.hooksPath", check=False).returncode == 1


def _child_pytest(node: str, env: dict, cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "pytest", f"{THIS_FILE}::{node}", "-q", "-p", "no:cacheprovider"],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )


@pytest.mark.parametrize("decoy", [None, "/decoy-framework-root-xyz"])
def test_suite_isolates_ambient_framework_root(tmp_path, decoy):
    env = {k: v for k, v in os.environ.items() if k != "DELTA_FRAMEWORK_ROOT"}
    if decoy is not None:
        env["DELTA_FRAMEWORK_ROOT"] = decoy
    result = _child_pytest("test_isolation_probe_framework_root_absent", env, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout


def test_suite_isolates_host_git_config(tmp_path):
    decoy = tmp_path / "decoy-gitconfig"
    decoy.write_text(
        "[commit]\n\tgpgsign = true\n[core]\n\thooksPath = /no-such-hooks-dir-decoy\n"
    )
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM")
    }
    env["GIT_CONFIG_GLOBAL"] = str(decoy)
    # The decoy is live: without the suite's fixture, git reads it.
    probe = subprocess.run(
        ["git", "config", "--get", "commit.gpgsign"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert probe.stdout.strip() == "true"
    result = _child_pytest("test_isolation_probe_git_commit_without_host_config", env, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout


# Mode 2 (console-54-1): the rename's parser description, by value


def test_the_parser_description_by_value(capsys):
    assert build_parser()[0].description == "deltactl: the operator console for Directive Loop."
    with pytest.raises(SystemExit):
        main(["--help"])
    assert "deltactl: the operator console for Directive Loop." in capsys.readouterr().out
