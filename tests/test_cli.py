import argparse
import ast
import importlib
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from delta_console import cli
from delta_console.framework import FrameworkUnavailable, SHELL_GUARD_VAR
from delta_console.session import update_session

REPO = Path(__file__).resolve().parents[1]


def install(monkeypatch, register):
    """Make `parse_arguments` discover only the commands `register(registry)` adds."""
    monkeypatch.setattr(cli, "discover_commands", lambda registry, package=None: register(registry))


def make_root(tmp_path, *builds):
    root = tmp_path / "root"
    for build in builds:
        (root / "data" / build).mkdir(parents=True)
    if not builds:
        root.mkdir()
    return root.resolve()


def seen_leaf(registry, seen, *, required=False):
    """A top-level leaf `leaf` taking a build; its handler records the namespace."""

    def handler(args):
        seen.append(args)
        return 7

    parser = registry.command("leaf", help="a leaf", handler=handler)
    cli.add_build_flag(parser, required=required)
    return parser


# ---- §7.1 [CLI] 1-7 ---------------------------------------------------------------------------


def test_cli_1_help_and_subcommand_parsing(monkeypatch, capsys):
    install(monkeypatch, lambda registry: seen_leaf(registry, []))
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["--help"])
    assert exit_info.value.code == 0
    out = capsys.readouterr().out
    assert "deltactl: the operator console for Directive Loop." in out
    assert "leaf" in out
    args = cli.parse_arguments(["leaf", "--build", "b"])
    assert args.command == "leaf" and args.build == "b"


def test_cli_2_unset_root_exits_2_with_a_clean_message(capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli.resolve_framework_root(None)
    assert exit_info.value.code == 2
    err = capsys.readouterr().err
    assert err.startswith("error:") and "DELTA_FRAMEWORK_ROOT" in err
    assert "Traceback" not in err


def test_cli_2_unset_root_through_main_propagates_exit_2(monkeypatch, capsys):
    def register(registry):
        registry.command(
            "leaf", help="h", handler=lambda a: cli.resolve_framework_root(a.framework_root) and 0
        )

    install(monkeypatch, register)
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["leaf"])
    assert exit_info.value.code == 2
    assert "error:" in capsys.readouterr().err


def test_cli_2_root_that_is_not_a_directory_exits_2(tmp_path, capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli.resolve_framework_root(str(tmp_path / "missing-root-q"))
    assert exit_info.value.code == 2
    assert "error:" in capsys.readouterr().err


def test_cli_3_empty_flag_resolves_to_the_environment_root(tmp_path, monkeypatch):
    root = make_root(tmp_path)
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", str(root))
    assert cli.resolve_framework_root("") == root
    resolved = []

    def register(registry):
        registry.command(
            "leaf", help="h", handler=lambda a: resolved.append(cli.resolve_framework_root(a.framework_root)) or 0
        )

    install(monkeypatch, register)
    assert cli.main(["--framework-root", "", "leaf"]) == 0
    assert resolved == [root]


def test_cli_3_flag_wins_over_the_environment(tmp_path, monkeypatch):
    flag_root = make_root(tmp_path)
    other = tmp_path / "other-root"
    other.mkdir()
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", str(other))
    assert cli.resolve_framework_root(str(flag_root)) == flag_root


def test_cli_4_framework_unavailable_is_exit_3(monkeypatch, capsys):
    def boom(args):
        raise FrameworkUnavailable("no factory here")

    install(monkeypatch, lambda registry: registry.command("leaf", help="h", handler=boom))
    assert cli.main(["leaf"]) == 3
    assert "error: no factory here" in capsys.readouterr().err


def test_cli_5_timeout_expired_is_exit_2_with_one_error_line(monkeypatch, capsys):
    def boom(args):
        raise subprocess.TimeoutExpired(["claude", "-p"], 30)

    install(monkeypatch, lambda registry: registry.command("leaf", help="h", handler=boom))
    assert cli.main(["leaf"]) == 2
    lines = [l for l in capsys.readouterr().err.splitlines() if l.startswith("error:")]
    assert len(lines) == 1
    assert "claude" in lines[0] and "30" in lines[0]


@pytest.mark.parametrize(
    "exc",
    [
        FileNotFoundError("gone"),
        ValueError("bad value"),
        RuntimeError("broke"),
        subprocess.CalledProcessError(1, ["git", "x"]),
    ],
)
def test_main_maps_runtime_and_process_errors_to_exit_2(monkeypatch, capsys, exc):
    def boom(args):
        raise exc

    install(monkeypatch, lambda registry: registry.command("leaf", help="h", handler=boom))
    assert cli.main(["leaf"]) == 2
    assert capsys.readouterr().err.startswith("error:")


def test_main_lets_system_exit_propagate(monkeypatch):
    def boom(args):
        raise SystemExit(9)

    install(monkeypatch, lambda registry: registry.command("leaf", help="h", handler=boom))
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["leaf"])
    assert exit_info.value.code == 9


def test_cli_6_name_and_pyproject_by_value():
    parser, _ = cli.build_parser()
    assert parser.prog == "deltactl"
    assert parser.description == "deltactl: the operator console for Directive Loop."
    meta = tomllib.loads((REPO / "pyproject.toml").read_text())
    assert meta["project"]["name"] == "deltactl"
    assert meta["project"]["scripts"] == {"deltactl": "delta_console.cli:main"}
    assert "delta" not in meta["project"]["scripts"]


def test_cli_6_main_help_prints_the_description(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    assert "deltactl: the operator console for Directive Loop." in capsys.readouterr().out


def test_cli_6_every_framework_root_help_by_value():
    parser, registry = cli.build_parser()
    cli.discover_commands(registry)

    def flags(p):
        for action in p._actions:
            if isinstance(action, argparse._SubParsersAction):
                for sub in action.choices.values():
                    yield from flags(sub)
            elif "--framework-root" in action.option_strings:
                yield action

    found = list(flags(parser))
    assert len(found) > 1  # the top-level option and every leaf's
    assert {action.help for action in found} == {
        "the Directive Loop root (default: $DELTA_FRAMEWORK_ROOT)"
    }


def test_cli_7_bare_invocation_is_a_usage_error(capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli.main([])
    assert exit_info.value.code == 2
    assert "command" in capsys.readouterr().err


def test_framework_seam_names():
    assert issubclass(FrameworkUnavailable, RuntimeError)
    assert SHELL_GUARD_VAR == "DELTA_SHELL_GUARD"
    assert cli.FrameworkUnavailable is FrameworkUnavailable


def test_real_discovery_registers_nothing_at_m1():
    _, registry = cli.build_parser()
    cli.discover_commands(registry)
    assert isinstance(registry.names(), list)


# ---- §4.1 [The command registry] (1)-(7) ------------------------------------------------------


def make_package(tmp_path, monkeypatch, name, modules):
    pkg = tmp_path / name
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    for module, source in modules.items():
        (pkg / f"{module}.py").write_text(source)
    monkeypatch.syspath_prepend(str(tmp_path))
    importlib.invalidate_caches()
    return importlib.import_module(name)


def test_registry_1_discovery_runs_modules_in_sorted_order(tmp_path, monkeypatch):
    register = "def register(registry):\n    registry.append(__name__)\n"
    package = make_package(tmp_path, monkeypatch, "cmdpkg_order", {"b": register, "a": register})
    log = []
    assert cli.discover_commands(log, package) == ["a", "b"]
    assert log == ["cmdpkg_order.a", "cmdpkg_order.b"]


def test_registry_2_missing_register_raises_naming_the_module(tmp_path, monkeypatch):
    package = make_package(tmp_path, monkeypatch, "cmdpkg_missing", {"m": "x = 1\n"})
    with pytest.raises(TypeError) as exc_info:
        cli.discover_commands([], package)
    assert str(exc_info.value) == "cmdpkg_missing.m has no register()"


def test_registry_2_non_callable_register_raises(tmp_path, monkeypatch):
    package = make_package(tmp_path, monkeypatch, "cmdpkg_noncall", {"m": "register = 5\n"})
    with pytest.raises(TypeError) as exc_info:
        cli.discover_commands([], package)
    assert str(exc_info.value) == "cmdpkg_noncall.m has no register()"


def test_registry_3_leaves_reach_their_own_handler_through_main(monkeypatch):
    calls = []

    def register(registry):
        registry.command("top", help="t", handler=lambda a: calls.append(("top", a)) or 11)
        registry.group("grp").command("inner", help="i", handler=lambda a: calls.append(("inner", a)) or 12)

    install(monkeypatch, register)
    assert cli.main(["top"]) == 11
    assert cli.main(["grp", "inner"]) == 12
    assert [name for name, _ in calls] == ["top", "inner"]
    assert calls[0][1].command == "top"
    assert calls[1][1].command == "grp" and calls[1][1].grp_subcommand == "inner"
    parser, registry = cli.build_parser()
    register(registry)
    for leaf in _leaves(parser):
        assert _root_flag(leaf).default == argparse.SUPPRESS


def test_registry_4_group_is_shared_and_help_adopted(capsys):
    parser, registry = cli.build_parser()
    registry.group("promote").command("one", help="1", handler=lambda a: 1)
    registry.group("promote").command("two", help="2", handler=lambda a: 2)
    args = parser.parse_args(["promote", "two"])
    assert args.promote_subcommand == "two"
    assert registry.group("promote").names() == ["one", "two"]

    registry.group("fixed", help="first help")
    with pytest.raises(ValueError) as exc_info:
        registry.group("fixed", help="other help")
    assert str(exc_info.value) == "group 'fixed' already has help 'first help'"
    assert registry.group("fixed", help="first help") is registry.group("fixed")

    late = registry.group("late")
    assert registry.group("late", help="adopted help") is late
    help_text = parser.format_help()
    assert "adopted help" in help_text


def test_registry_4_adopted_help_shows_in_deltactl_help(monkeypatch, capsys):
    def register(registry):
        registry.group("late")
        registry.group("late", help="adopted help line")

    install(monkeypatch, register)
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    out = capsys.readouterr().out
    assert any("late" in l and "adopted help line" in l for l in out.splitlines())


def test_registry_5_duplicates_raise_exactly():
    def fresh():
        parser, registry = cli.build_parser()
        registry.command("x", help="h", handler=lambda a: 0)
        registry.group("g").command("leaf", help="h", handler=lambda a: 0)
        return registry

    with pytest.raises(ValueError) as e1:
        fresh().command("x", help="h", handler=lambda a: 0)
    assert str(e1.value) == "command 'x' registered twice"
    with pytest.raises(ValueError) as e2:
        fresh().group("x")
    assert str(e2.value) == "command 'x' registered twice"
    with pytest.raises(ValueError) as e3:
        fresh().command("g", help="h", handler=lambda a: 0)
    assert str(e3.value) == "command 'g' registered twice"
    with pytest.raises(ValueError) as e4:
        fresh().group("g").command("leaf", help="h", handler=lambda a: 0)
    assert str(e4.value) == "command 'g leaf' registered twice"


def test_registry_6_cli_source_names_no_command_module_and_no_dispatch():
    tree = ast.parse((REPO / "delta_console" / "cli.py").read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert not any(a.name.startswith("delta_console.commands") for a in node.names)
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            assert not module.startswith("delta_console.commands")
            if module == "delta_console":
                assert not any(a.name == "commands" for a in node.names)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            assert not node.name.startswith("_cmd_")
        if isinstance(node, ast.Name):
            assert node.id != "_DISPATCH"


def test_registry_7_names_are_sorted():
    _, registry = cli.build_parser()
    registry.command("zeta", help="h", handler=lambda a: 0)
    registry.group("alpha")
    assert registry.names() == ["alpha", "zeta"]
    group = registry.group("grp")
    assert group.names() == []
    for name in ("two", "one", "three"):
        group.command(name, help="h", handler=lambda a: 0)
    assert group.names() == ["one", "three", "two"]


# ---- §4.1 [The subcommand flag] (1)-(2) -------------------------------------------------------


def _root_flag(parser):
    for action in parser._actions:
        if "--framework-root" in action.option_strings:
            return action
    raise AssertionError(f"{parser.prog} declares no --framework-root")


def _subparsers_of(parser):
    return [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]


def _leaves(parser):
    subs = _subparsers_of(parser)
    if not subs:
        yield parser
        return
    for action in subs:
        for child in action.choices.values():
            yield from _leaves(child)


def _shapes(registry):
    registry.command("top", help="h", handler=lambda a: 0)
    registry.group("grp").command("inner", help="h", handler=lambda a: 0)


@pytest.mark.parametrize("path", [["top"], ["grp", "inner"]])
def test_subcommand_flag_1_top_level_survives_and_subcommand_wins(path):
    parser, registry = cli.build_parser()
    _shapes(registry)
    top = parser.parse_args(["--framework-root", "/top-root-x", *path])
    assert top.framework_root == "/top-root-x"
    both = parser.parse_args(["--framework-root", "/top-root-x", *path, "--framework-root", "/sub-root-y"])
    assert both.framework_root == "/sub-root-y"
    only_sub = parser.parse_args([*path, "--framework-root", "/sub-root-y"])
    assert only_sub.framework_root == "/sub-root-y"


def test_subcommand_flag_2_every_leaf_declares_the_flag_with_suppress():
    parser, registry = cli.build_parser()
    _shapes(registry)
    registry.group("deep").command("leaf", help="h", handler=lambda a: 0)
    cli.discover_commands(registry)
    leaves = list(_leaves(parser))
    assert len(leaves) >= 3
    for leaf in leaves:
        assert _root_flag(leaf).default == argparse.SUPPRESS


def test_group_parser_takes_no_flag_and_no_handler():
    parser, registry = cli.build_parser()
    group = registry.group("grp")
    assert not [a for a in group.parser._actions if "--framework-root" in a.option_strings]
    group.command("inner", help="h", handler=lambda a: 0)
    assert "_handler" not in group.parser._defaults


# ---- §4.1 [A build given as a path] (1)-(8) ---------------------------------------------------


@pytest.fixture
def build_env(tmp_path, monkeypatch):
    root = make_root(tmp_path, "b1")
    seen = []
    install(monkeypatch, lambda registry: seen_leaf(registry, seen))
    return root, seen


def test_build_path_1_absolute_relative_and_tilde_reach_the_handler_as_the_name(
    build_env, tmp_path, monkeypatch
):
    root, seen = build_env
    flag = ["--framework-root", str(root), "leaf", "--build"]
    assert cli.main([*flag, str(root / "data" / "b1")]) == 7
    monkeypatch.chdir(root)
    assert cli.main([*flag, "data/b1"]) == 7
    monkeypatch.setenv("HOME", str(tmp_path))
    assert cli.main([*flag, "~/root/data/b1"]) == 7
    assert [a.build for a in seen] == ["b1", "b1", "b1"]


@pytest.mark.parametrize("path", [["top"], ["grp", "inner"]])
def test_build_path_2_cwd_relative_form_is_resolved_by_main_alone(tmp_path, monkeypatch, path):
    root = make_root(tmp_path, "b1")
    seen = []

    def register(registry):
        def handler(args):
            seen.append(args.build)
            return 0

        cli.add_build_flag(registry.command("top", help="h", handler=handler))
        cli.add_build_flag(registry.group("grp").command("inner", help="h", handler=handler))

    install(monkeypatch, register)
    monkeypatch.chdir(root)
    assert cli.main(["--framework-root", str(root), *path, "--build", "data/b1"]) == 0
    assert seen == ["b1"]


def test_build_path_3_bad_paths_exit_2_with_no_handler_run(build_env, tmp_path, capsys):
    root, seen = build_env
    (root / "data" / "b1" / "sub").mkdir()
    (tmp_path / "elsewhere-q").mkdir()
    bad = [
        str(tmp_path / "elsewhere-q"),
        str(root / "data" / "b1" / "sub"),
        str(root / "data" / ".." / "x"),
        ".",
        "..",
    ]
    for value in bad:
        code = cli.main(["--framework-root", str(root), "leaf", "--build", value])
        assert code == 2, value
        err = capsys.readouterr().err
        assert "directly under <root>/data" in err, value
        assert f"directly under {root}/data" in err, value
    assert seen == []


def test_build_path_4_plain_name_passes_unchanged(build_env):
    root, seen = build_env
    assert cli.main(["leaf", "--build", "nowhere-z"]) == 7
    assert seen[0].build == "nowhere-z"


@pytest.mark.parametrize("required", [False, True])
def test_build_path_5_retired_project_flag_is_refused(tmp_path, monkeypatch, capsys, required):
    root = make_root(tmp_path, "b1")
    seen = []
    install(monkeypatch, lambda registry: seen_leaf(registry, seen, required=required))
    code = cli.main(["--framework-root", str(root), "leaf", "--project", "b1"])
    assert code == 2
    assert "did you mean --build b1?" in capsys.readouterr().err
    assert seen == []
    parser, registry = cli.build_parser()
    seen_leaf(registry, [], required=required)
    assert "--project" not in _leaf_help(parser, "leaf")


def _leaf_help(parser, name):
    return _subparsers_of(parser)[0].choices[name].format_help()


def test_build_path_6_required_build_must_be_given(monkeypatch, capsys):
    seen = []
    install(monkeypatch, lambda registry: seen_leaf(registry, seen, required=True))
    assert cli.main(["leaf"]) == 2
    assert "--build <name> is required" in capsys.readouterr().err
    assert seen == []
    parser, registry = cli.build_parser()
    seen_leaf(registry, [], required=True)
    assert "--build" in _leaf_help(parser, "leaf") and "(required)" in _leaf_help(parser, "leaf")


def test_build_flag_is_never_argparse_required():
    parser, registry = cli.build_parser()
    leaf = seen_leaf(registry, [], required=True)
    build = next(a for a in leaf._actions if "--build" in a.option_strings)
    assert build.required is False and build.nargs is None and build.default is None
    assert leaf.get_default("build_required") is True


def test_build_path_7_did_you_mean_build(tmp_path, monkeypatch):
    root = make_root(tmp_path, "b1")
    monkeypatch.chdir(tmp_path)
    assert "--build b1" in cli.did_you_mean_build(root, "b1")
    assert cli.did_you_mean_build(root, "nobuild") == ""
    (tmp_path / "b1").mkdir()  # now an existing directory from the cwd
    assert cli.did_you_mean_build(root, "b1") == ""
    assert cli.did_you_mean_build(root, "data/b1") == ""


def test_build_path_8_bare_dots_from_inside_a_build_are_refused(build_env, monkeypatch, capsys):
    root, seen = build_env
    monkeypatch.chdir(root / "data" / "b1")
    for value in (".", ".."):
        assert cli.main(["--framework-root", str(root), "leaf", "--build", value]) == 2
        assert "directly under <root>/data" in capsys.readouterr().err
    assert seen == []


# ---- §4.1 [The framework root] (1) ------------------------------------------------------------


def test_framework_root_1_relative_root_resolves_absolute(tmp_path, monkeypatch):
    root = make_root(tmp_path)
    unrelated = tmp_path / "unrelated-cwd"
    unrelated.mkdir()
    monkeypatch.chdir(root.parent)
    assert cli.resolve_framework_root("root") == root
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", "root")
    assert cli.resolve_framework_root(None) == root
    assert cli.resolve_framework_root(None).is_absolute()
    monkeypatch.chdir(unrelated)
    assert cli.resolve_framework_root("../root") == root


# ---- §4.1 [The help block] (1)-(7) ------------------------------------------------------------


def _help(capsys, argv):
    with pytest.raises(SystemExit) as exit_info:
        cli.main(argv)
    assert exit_info.value.code == 0
    return capsys.readouterr().out


def _line(out, prefix):
    matches = [l for l in out.splitlines() if l.strip().startswith(prefix)]
    assert len(matches) == 1, (prefix, out)
    return matches[0]


@pytest.fixture
def work(tmp_path, monkeypatch):
    cwd = tmp_path / "work"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    return cwd


def test_help_block_1_three_lines_from_session_and_env_root(tmp_path, monkeypatch, capsys, work):
    root = make_root(tmp_path, "b1")
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", str(root))
    update_session(project="b1", thread="t1")
    out = _help(capsys, ["--help"])
    assert "context:" in out
    assert str(Path(cli.__file__).resolve().parent.parent) in _line(out, "console:")
    assert _line(out, "framework root:").strip() == f"framework root: {root} (from $DELTA_FRAMEWORK_ROOT)"
    target = _line(out, "target project:")
    assert "b1" in target and "t1" in target and "not under" not in target


def test_help_block_2_nothing_set_reports_unset_and_exits_0(capsys, work):
    out = _help(capsys, ["-h"])
    assert "framework root: not set — " in out
    assert "target project: none — " in out


def test_help_block_3_flag_wins_over_the_environment(tmp_path, monkeypatch, capsys, work):
    flag_root = make_root(tmp_path)
    other = tmp_path / "env-root-k"
    other.mkdir()
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", str(other))
    out = _help(capsys, ["--framework-root", str(flag_root), "--help"])
    line = _line(out, "framework root:")
    assert str(flag_root) in line and "(from --framework-root)" in line
    assert str(other) not in line


def test_help_block_3_root_that_is_no_directory_is_flagged(tmp_path, capsys, work):
    out = _help(capsys, ["--framework-root", str(tmp_path / "gone-root-m"), "--help"])
    assert "NOT A DIRECTORY" in _line(out, "framework root:")


def test_help_block_4_session_project_without_a_build_directory_is_flagged(
    tmp_path, monkeypatch, capsys, work
):
    root = make_root(tmp_path, "present")
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", str(root))
    update_session(project="absent-p")
    assert f"— not under {root}/data/" in _line(_help(capsys, ["--help"]), "target project:")
    update_session(project="present")
    assert "not under" not in _line(_help(capsys, ["--help"]), "target project:")


def test_help_block_5_a_subcommand_help_has_no_block(monkeypatch, capsys, work):
    install(monkeypatch, lambda registry: seen_leaf(registry, []))
    out = _help(capsys, ["leaf", "--help"])
    assert "context:" not in out and "console:" not in out


def test_help_block_6_wants_top_level_help():
    assert cli._wants_top_level_help(["-h"], ["run"]) is True
    assert cli._wants_top_level_help(["--framework-root", "x", "--help"], ["run"]) is True
    assert cli._wants_top_level_help(["run", "--help"], ["run"]) is False
    assert cli._wants_top_level_help([], ["run"]) is False


def test_help_block_7_target_line_ends_with_the_session_marker(tmp_path, monkeypatch, capsys, work):
    root = make_root(tmp_path, "b1")
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", str(root))
    update_session(project="b1")
    target = _line(_help(capsys, ["--help"]), "target project:")
    assert target.endswith("  [session: .delta/session.json]")


# The suite's own fixtures (tests/conftest.py), run in a child pytest under a decoy environment.

CONFTEST = Path(__file__).resolve().parent / "conftest.py"


def _child(tmp_path: Path, test_source: str, env_overrides: dict, unset=()) -> subprocess.CompletedProcess:
    child = tmp_path / "child"
    child.mkdir()
    shutil.copy(CONFTEST, child / "conftest.py")
    (child / "test_child.py").write_text(test_source)
    env = dict(os.environ)
    for name in unset:
        env.pop(name, None)
    env.update(env_overrides)
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", "test_child.py"],
        cwd=child,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )


ROOT_TEST = """
import os

def test_root_absent():
    assert "DELTA_FRAMEWORK_ROOT" not in os.environ
"""


@pytest.mark.parametrize("decoy", [True, False])
def test_framework_root_is_absent_with_or_without_a_decoy_in_the_shell(tmp_path, decoy):
    overrides = {"DELTA_FRAMEWORK_ROOT": "/decoy-root-x"} if decoy else {}
    unset = () if decoy else ("DELTA_FRAMEWORK_ROOT",)
    result = _child(tmp_path, ROOT_TEST, overrides, unset)
    assert result.returncode == 0, result.stdout + result.stderr


GIT_TEST = """
import subprocess

def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True, timeout=10)

def test_commit_succeeds_and_host_config_is_invisible(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert git("init", "-q").returncode == 0
    (tmp_path / "f").write_text("x")
    assert git("add", "f").returncode == 0
    commit = git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "m")
    assert commit.returncode == 0, commit.stderr
    assert git("config", "--get", "commit.gpgsign").returncode == 1
    assert git("config", "--get", "core.hooksPath").returncode == 1
"""


def test_git_config_is_isolated_from_a_decoy_global_config(tmp_path):
    decoy = tmp_path / "decoy.gitconfig"
    decoy.write_text("[commit]\n\tgpgsign = true\n[core]\n\thooksPath = /nonexistent-hooks-x\n")
    result = _child(tmp_path, GIT_TEST, {"GIT_CONFIG_GLOBAL": str(decoy)})
    assert result.returncode == 0, result.stdout + result.stderr
