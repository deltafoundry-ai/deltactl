"""The CLI shell: registry, resolution, help block, error boundary and suite isolation."""

import argparse
import ast
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from delta_console import cli
from delta_console.framework import FrameworkUnavailable
from delta_console.session import update_session

REPO = Path(__file__).resolve().parent.parent


# --- helpers -------------------------------------------------------------------------------------


def run_with(monkeypatch, register, argv):
    """`main(argv)` with `register(registry)` standing in for command discovery."""
    monkeypatch.setattr(cli, "discover_commands", lambda registry, package=None: register(registry) or [])
    return cli.main(argv)


def recording_leaf(name="cmd", *, build=None, result=0):
    """A register function adding one top-level leaf; `seen` collects each handler's args."""
    seen: list[argparse.Namespace] = []

    def handler(args):
        seen.append(args)
        return result

    def register(registry):
        parser = registry.command(name, help="h", handler=handler)
        if build is not None:
            cli.add_build_flag(parser, required=build)

    return register, seen


def make_root(tmp_path, builds=("b",)):
    root = tmp_path / "root"
    for build in builds:
        (root / "data" / build).mkdir(parents=True)
    return root


def make_package(tmp_path, monkeypatch, request, name, modules):
    """A command package `name` of `modules` {module name: source} on `sys.path`."""
    base = tmp_path / f"pkgs_{name}"
    package = base / name
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    for module, source in modules.items():
        (package / f"{module}.py").write_text(source)
    monkeypatch.syspath_prepend(str(base))
    request.addfinalizer(
        lambda: [sys.modules.pop(k) for k in list(sys.modules) if k.split(".")[0] == name]
    )
    return __import__(name)


def leaves(parser):
    """Every subparser with no subcommands of its own, at any depth."""
    subs = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
    if not subs:
        return [parser]
    found = []
    for action in subs:
        for child in action.choices.values():
            found.extend(leaves(child))
    return found


def framework_root_action(parser):
    for action in parser._actions:
        if "--framework-root" in action.option_strings:
            return action
    return None


# --- §7.1 [CLI] ----------------------------------------------------------------------------------


def test_cli_1_help_and_subcommand_parsing(monkeypatch, capsys):
    register, seen = recording_leaf()
    assert run_with(monkeypatch, register, ["cmd"]) == 0
    assert len(seen) == 1 and seen[0].command == "cmd"
    with pytest.raises(SystemExit) as exit_info:
        run_with(monkeypatch, register, ["--help"])
    assert exit_info.value.code == 0
    assert "usage: deltactl" in capsys.readouterr().out
    monkeypatch.setattr(cli, "discover_commands", lambda registry, package=None: register(registry) or [])
    assert cli.parse_arguments(["cmd"]).command == "cmd"


def test_cli_2_unset_root_exits_2_with_clean_message(capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli.resolve_framework_root(None)
    assert exit_info.value.code == 2
    err = capsys.readouterr().err
    assert err.startswith("error: ") and err.count("\n") == 1 and "Traceback" not in err


def test_cli_2_unset_root_through_main_propagates_exit(monkeypatch, capsys, tmp_path):
    register, seen = recording_leaf(build=False)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as exit_info:
        run_with(monkeypatch, register, ["cmd", "--build", "data/b"])
    assert exit_info.value.code == 2
    assert capsys.readouterr().err.startswith("error: ")
    assert seen == []


def test_cli_2_root_that_is_not_a_directory_exits_2(tmp_path, capsys):
    file = tmp_path / "afile"
    file.write_text("x")
    for bad in (str(file), str(tmp_path / "missing")):
        with pytest.raises(SystemExit) as exit_info:
            cli.resolve_framework_root(bad)
        assert exit_info.value.code == 2
    assert capsys.readouterr().err.count("error: ") == 2


def test_cli_3_empty_flag_falls_back_to_env(monkeypatch, tmp_path):
    env_root = tmp_path / "env-root"
    env_root.mkdir()
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", str(env_root))
    assert cli.resolve_framework_root("") == env_root.resolve()
    assert cli.resolve_framework_root(None) == env_root.resolve()
    flag_root = tmp_path / "flag-root"
    flag_root.mkdir()
    assert cli.resolve_framework_root(str(flag_root)) == flag_root.resolve()


def test_cli_3_empty_env_is_unset(monkeypatch):
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", "")
    with pytest.raises(SystemExit) as exit_info:
        cli.resolve_framework_root(None)
    assert exit_info.value.code == 2


def test_cli_4_framework_unavailable_returns_3(monkeypatch, capsys):
    def handler(args):
        raise FrameworkUnavailable("no framework here")

    def register(registry):
        registry.command("cmd", help="h", handler=handler)

    assert run_with(monkeypatch, register, ["cmd"]) == 3
    assert capsys.readouterr().err == "error: no framework here\n"


def test_cli_5_timeout_returns_2_with_one_error_line(monkeypatch, capsys):
    def handler(args):
        raise subprocess.TimeoutExpired(["git", "fetch"], 7)

    def register(registry):
        registry.command("cmd", help="h", handler=handler)

    assert run_with(monkeypatch, register, ["cmd"]) == 2
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and err.startswith("error: ")
    assert "git" in err and "fetch" in err and "7" in err


@pytest.mark.parametrize(
    "exc",
    [
        FileNotFoundError("nope"),
        ValueError("bad"),
        RuntimeError("boom"),
        subprocess.CalledProcessError(1, ["git", "x"]),
    ],
)
def test_error_boundary_maps_each_exception_to_2(monkeypatch, capsys, exc):
    def handler(args):
        raise exc

    def register(registry):
        registry.command("cmd", help="h", handler=handler)

    assert run_with(monkeypatch, register, ["cmd"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("error: ") and err.count("\n") == 1


def test_error_boundary_lets_system_exit_propagate(monkeypatch):
    def handler(args):
        raise SystemExit(9)

    def register(registry):
        registry.command("cmd", help="h", handler=handler)

    with pytest.raises(SystemExit) as exit_info:
        run_with(monkeypatch, register, ["cmd"])
    assert exit_info.value.code == 9


def test_error_boundary_does_not_swallow_other_exceptions(monkeypatch):
    def handler(args):
        raise KeyError("x")

    def register(registry):
        registry.command("cmd", help="h", handler=handler)

    with pytest.raises(KeyError):
        run_with(monkeypatch, register, ["cmd"])


def test_cli_6_command_name_and_literals(monkeypatch, capsys):
    pyproject = tomllib.loads((REPO / "pyproject.toml").read_text())
    assert pyproject["project"]["name"] == "deltactl"
    assert pyproject["project"]["scripts"] == {"deltactl": "delta_console.cli:main"}
    assert "delta" not in pyproject["project"]["scripts"]

    parser, registry = cli.build_parser()
    assert parser.prog == "deltactl"
    assert parser.description == "deltactl: the operator console for Directive Loop."
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    assert "deltactl: the operator console for Directive Loop." in capsys.readouterr().out

    def register(reg):
        reg.command("one", help="h", handler=lambda a: 0)
        reg.group("grp").command("leaf", help="h", handler=lambda a: 0)

    parser, registry = cli.build_parser()
    register(registry)
    expected = "the Directive Loop root (default: $DELTA_FRAMEWORK_ROOT)"
    assert framework_root_action(parser).help == expected
    found = leaves(parser)
    assert len(found) == 2
    for leaf in found:
        assert framework_root_action(leaf).help == expected


def test_cli_7_bare_invocation_is_a_usage_error(capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli.main([])
    assert exit_info.value.code == 2
    err = capsys.readouterr().err
    assert "required" in err and "command" in err


def test_main_guarded_entry_point_exists():
    source = (REPO / "delta_console" / "cli.py").read_text()
    assert 'if __name__ == "__main__":\n    sys.exit(main())' in source


# --- §4.1 [The command registry] -----------------------------------------------------------------


LOGGING_MODULE = "import sys\n\ndef register(registry):\n    sys.modules['order_log_mod'].calls.append(__name__)\n"


@pytest.fixture
def order_log(monkeypatch):
    import types

    module = types.ModuleType("order_log_mod")
    module.calls = []
    monkeypatch.setitem(sys.modules, "order_log_mod", module)
    return module.calls


def test_registry_1_modules_discovered_in_sorted_order(tmp_path, monkeypatch, request, order_log):
    package = make_package(
        tmp_path, monkeypatch, request, "cmdpkg_order", {"b": LOGGING_MODULE, "a": LOGGING_MODULE}
    )
    _, registry = cli.build_parser()
    assert cli.discover_commands(registry, package) == ["a", "b"]
    assert order_log == ["cmdpkg_order.a", "cmdpkg_order.b"]


def test_registry_1_sorts_even_when_the_finder_does_not(tmp_path, monkeypatch, request, order_log):
    package = make_package(
        tmp_path, monkeypatch, request, "cmdpkg_unsorted", {"a": LOGGING_MODULE, "b": LOGGING_MODULE}
    )
    real = cli.pkgutil.iter_modules
    monkeypatch.setattr(cli.pkgutil, "iter_modules", lambda path: list(reversed(list(real(path)))))
    _, registry = cli.build_parser()
    assert cli.discover_commands(registry, package) == ["a", "b"]
    assert order_log == ["cmdpkg_unsorted.a", "cmdpkg_unsorted.b"]


def test_registry_2_missing_register_raises_typeerror(tmp_path, monkeypatch, request):
    package = make_package(tmp_path, monkeypatch, request, "cmdpkg_noreg", {"m": "x = 1\n"})
    _, registry = cli.build_parser()
    with pytest.raises(TypeError) as exc_info:
        cli.discover_commands(registry, package)
    assert str(exc_info.value) == "cmdpkg_noreg.m has no register()"


def test_registry_2_non_callable_register_raises_typeerror(tmp_path, monkeypatch, request):
    package = make_package(tmp_path, monkeypatch, request, "cmdpkg_noncall", {"m": "register = 5\n"})
    _, registry = cli.build_parser()
    with pytest.raises(TypeError) as exc_info:
        cli.discover_commands(registry, package)
    assert str(exc_info.value) == "cmdpkg_noncall.m has no register()"


def test_registry_discovers_the_default_package():
    _, registry = cli.build_parser()
    discovered = cli.discover_commands(registry)
    assert "core" in discovered
    assert set(registry.names()) >= {"init", "plan", "run"}


def test_registry_3_leaves_reach_their_handlers_through_main(monkeypatch):
    calls = []

    def top(args):
        calls.append(("top", args.command))
        return 11

    def grouped(args):
        calls.append(("grouped", args.command, args.group_subcommand))
        return 12

    def register(registry):
        top_parser = registry.command("top", help="h", handler=top)
        top_parser.add_argument("--flag", default="f")
        group = registry.group("group")
        group_parser = group.command("leaf", help="h", handler=grouped)
        group_parser.add_argument("--n", default="1")
        assert framework_root_action(top_parser).default == argparse.SUPPRESS
        assert framework_root_action(group_parser).default == argparse.SUPPRESS

    assert run_with(monkeypatch, register, ["top"]) == 11
    assert run_with(monkeypatch, register, ["group", "leaf", "--n", "2"]) == 12
    assert calls == [("top", "top"), ("grouped", "group", "leaf")]


def test_registry_3_handler_receives_parsed_arguments(monkeypatch):
    seen = []

    def register(registry):
        registry.command("top", help="h", handler=lambda a: seen.append(a) or 0).add_argument("--x")

    run_with(monkeypatch, register, ["top", "--x", "val"])
    assert seen[0].x == "val"


def test_registry_4_second_group_without_help_is_the_same_group(monkeypatch):
    calls = []
    _, registry = cli.build_parser()
    first = registry.group("promote", help="Promote")
    second = registry.group("promote")
    assert first is second
    first.command("a", help="h", handler=lambda a: calls.append("a") or 0)
    second.command("b", help="h", handler=lambda a: calls.append("b") or 0)
    assert first.names() == ["a", "b"]

    def register(reg):
        g = reg.group("promote", help="Promote")
        g.command("a", help="h", handler=lambda a: calls.append("a") or 0)
        reg.group("promote").command("b", help="h", handler=lambda a: calls.append("b") or 0)

    assert run_with(monkeypatch, register, ["promote", "a"]) == 0
    assert run_with(monkeypatch, register, ["promote", "b"]) == 0
    assert calls == ["a", "b"]


def test_registry_4_different_help_raises():
    _, registry = cli.build_parser()
    registry.group("promote", help="one")
    with pytest.raises(ValueError) as exc_info:
        registry.group("promote", help="two")
    assert str(exc_info.value) == "group 'promote' already has help 'one'"
    assert registry.group("promote", help="one") is registry.group("promote")


def test_registry_4_late_help_is_adopted_and_shown(monkeypatch, capsys):
    def register(registry):
        first = registry.group("promote")
        first.command("a", help="h", handler=lambda a: 0)
        assert registry.group("promote", help="Promote things") is first
        with pytest.raises(ValueError):
            registry.group("promote", help="other")

    with pytest.raises(SystemExit):
        run_with(monkeypatch, register, ["--help"])
    assert re.search(r"^\s+promote\s+Promote things$", capsys.readouterr().out, re.MULTILINE)


def test_registry_5_duplicates_raise_the_same_message():
    def fresh():
        _, registry = cli.build_parser()
        return registry

    registry = fresh()
    registry.command("x", help="h", handler=lambda a: 0)
    with pytest.raises(ValueError) as exc_info:
        registry.command("x", help="h", handler=lambda a: 0)
    assert str(exc_info.value) == "command 'x' registered twice"
    with pytest.raises(ValueError) as exc_info:
        registry.group("x")
    assert str(exc_info.value) == "command 'x' registered twice"

    registry = fresh()
    registry.group("g").command("leaf", help="h", handler=lambda a: 0)
    with pytest.raises(ValueError) as exc_info:
        registry.command("g", help="h", handler=lambda a: 0)
    assert str(exc_info.value) == "command 'g' registered twice"
    with pytest.raises(ValueError) as exc_info:
        registry.group("g").command("leaf", help="h", handler=lambda a: 0)
    assert str(exc_info.value) == "command 'g leaf' registered twice"


def test_registry_6_cli_names_no_command_module_and_holds_no_dispatch():
    tree = ast.parse((REPO / "delta_console" / "cli.py").read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert not any(a.name.startswith("delta_console.commands") for a in node.names)
        if isinstance(node, ast.ImportFrom):
            assert not (node.module or "").startswith("delta_console.commands")
            if node.module == "delta_console":
                assert not any(a.name == "commands" for a in node.names)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            assert not node.name.startswith("_cmd_")
        if isinstance(node, ast.Assign):
            assert not any(isinstance(t, ast.Name) and t.id == "_DISPATCH" for t in node.targets)
    top_level = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    assert "main" in top_level and "parse_arguments" in top_level


def test_registry_7_names_are_sorted():
    _, registry = cli.build_parser()
    registry.command("zeta", help="h", handler=lambda a: 0)
    group = registry.group("alpha")
    assert group.names() == []
    assert registry.names() == ["alpha", "zeta"]
    for leaf in ("two", "one", "three"):
        group.command(leaf, help="h", handler=lambda a: 0)
    assert group.names() == ["one", "three", "two"]


# --- §4.1 [The framework root] -------------------------------------------------------------------


def test_framework_root_1_relative_root_resolves_to_absolute(tmp_path, monkeypatch):
    (tmp_path / "rel-root").mkdir()
    elsewhere = tmp_path / "unrelated"
    elsewhere.mkdir()
    monkeypatch.chdir(tmp_path)
    flag = cli.resolve_framework_root("rel-root")
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", "rel-root")
    env = cli.resolve_framework_root(None)
    monkeypatch.chdir(elsewhere)
    assert flag == env == (tmp_path / "rel-root").resolve()
    assert flag.is_absolute()
    monkeypatch.chdir(tmp_path)
    assert cli.resolve_framework_root("../" + tmp_path.name + "/rel-root") == flag


# --- §4.1 [The help block] -----------------------------------------------------------------------


def top_help(monkeypatch, capsys, argv=("--help",), register=None):
    if register is None:
        register = lambda registry: None  # noqa: E731
    with pytest.raises(SystemExit) as exit_info:
        run_with(monkeypatch, register, list(argv))
    assert exit_info.value.code == 0
    return capsys.readouterr().out


def test_help_1_three_lines_from_session_and_env_root(monkeypatch, capsys, tmp_path):
    root = make_root(tmp_path, builds=("proj",))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", str(root))
    update_session(project="proj", thread="th")
    out = top_help(monkeypatch, capsys)
    lines = out.splitlines()
    start = lines.index("context:")
    block = [line.strip() for line in lines[start + 1 : start + 4]]
    checkout = Path(cli.__file__).resolve().parent.parent
    assert block[0].startswith(f"console: {checkout}")
    assert block[1] == f"framework root: {root.resolve()} (from $DELTA_FRAMEWORK_ROOT)"
    assert block[2] == "target project: proj (thread: th)  [session: .delta/session.json]"


def test_help_1_console_line_names_git_sha_in_a_repository(monkeypatch, capsys):
    out = top_help(monkeypatch, capsys)
    line = next(l for l in out.splitlines() if l.strip().startswith("console:"))
    assert re.search(r"\(git [0-9a-f]{7,}\)$", line)


def test_help_2_nothing_set_reports_not_set_and_none(monkeypatch, capsys, tmp_path):
    monkeypatch.chdir(tmp_path)
    out = top_help(monkeypatch, capsys)
    assert re.search(r"^\s+framework root: not set — ", out, re.MULTILINE)
    assert re.search(r"^\s+target project: none — ", out, re.MULTILINE)
    assert "[session:" not in out


def test_help_3_flag_overrides_env(monkeypatch, capsys, tmp_path):
    flag_root = tmp_path / "flag-root"
    env_root = tmp_path / "env-root"
    flag_root.mkdir()
    env_root.mkdir()
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", str(env_root))
    out = top_help(monkeypatch, capsys, argv=("--framework-root", str(flag_root), "--help"))
    assert f"framework root: {flag_root.resolve()} (from --framework-root)" in out
    assert "env-root" not in out


def test_help_3_root_that_is_no_directory_is_flagged_without_raising(monkeypatch, capsys, tmp_path):
    out = top_help(monkeypatch, capsys, argv=("--framework-root", str(tmp_path / "gone"), "--help"))
    assert re.search(r"framework root: .*gone \(from --framework-root\) — NOT A DIRECTORY", out)


def test_help_4_session_project_without_directory_is_flagged(monkeypatch, capsys, tmp_path):
    root = make_root(tmp_path, builds=("other",))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", str(root))
    update_session(project="ghost")
    out = top_help(monkeypatch, capsys)
    assert f"— not under {root.resolve()}/data/" in out
    update_session(project="other")
    assert "not under" not in top_help(monkeypatch, capsys)


def test_help_5_subcommand_help_has_no_block(monkeypatch, capsys, tmp_path):
    root = make_root(tmp_path)
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", str(root))
    register, _ = recording_leaf("run")
    out = top_help(monkeypatch, capsys, argv=("run", "--help"), register=register)
    assert "usage: deltactl run" in out
    assert "context:" not in out and "console:" not in out


def test_help_6_wants_top_level_help_truth_table():
    assert cli._wants_top_level_help(["-h"], ["run"]) is True
    assert cli._wants_top_level_help(["--framework-root", "x", "--help"], ["run"]) is True
    assert cli._wants_top_level_help(["run", "--help"], ["run"]) is False
    assert cli._wants_top_level_help(["run"], ["run"]) is False
    assert cli._wants_top_level_help([], ["run"]) is False
    assert cli._wants_top_level_help(["--help", "run"], ["run"]) is True


def test_help_6_wants_help_reads_sys_argv_when_argv_is_none(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["deltactl", "--help"])
    assert cli._wants_top_level_help(None, []) is True


# --- §4.1 [A build given as a path] --------------------------------------------------------------


def build_leaf(required=False):
    return recording_leaf("cmd", build=required)


def test_path_1_absolute_relative_and_tilde_reach_the_handler_as_the_name(monkeypatch, tmp_path):
    home = tmp_path / "home"
    root = home / "root"
    (root / "data" / "b").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(root)
    for given in (str(root / "data" / "b"), "data/b", "~/root/data/b", "data/b/"):
        register, seen = build_leaf(required=True)
        assert run_with(monkeypatch, register, ["--framework-root", str(root), "cmd", "--build", given]) == 0
        assert seen[0].build == "b", given


def test_path_1_root_may_come_from_the_environment(monkeypatch, tmp_path):
    root = make_root(tmp_path)
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", str(root))
    register, seen = build_leaf()
    run_with(monkeypatch, register, ["cmd", "--build", str(root / "data" / "b")])
    assert seen[0].build == "b"


COMMAND_PATHS = [["plan"], ["run"], ["abort"], ["finish"], ["gate", "check"], ["gate", "close"]]


def registering(path, *, required):
    """A register function putting one build-taking command at `path`, and the handler's `seen`."""
    seen: list[argparse.Namespace] = []

    def handler(args):
        seen.append(args)
        return 0

    def register(registry):
        if len(path) == 1:
            parser = registry.command(path[0], help="h", handler=handler)
        else:
            parser = registry.group(path[0]).command(path[1], help="h", handler=handler)
        cli.add_build_flag(parser, required=required)

    return register, seen


@pytest.mark.parametrize("path", COMMAND_PATHS, ids=lambda p: " ".join(p))
def test_path_2_cwd_relative_form_is_resolved_for_every_build_command(monkeypatch, tmp_path, path):
    root = make_root(tmp_path)
    monkeypatch.chdir(root)
    register, seen = registering(path, required=True)
    argv = ["--framework-root", str(root), *path, "--build", "data/b"]
    assert run_with(monkeypatch, register, argv) == 0
    assert [a.build for a in seen] == ["b"]


def test_path_3_bad_paths_exit_2_and_run_no_handler(monkeypatch, tmp_path, capsys):
    root = make_root(tmp_path)
    (tmp_path / "other" / "b").mkdir(parents=True)
    (root / "data" / "b" / "sub").mkdir()
    (root / "elsewhere").mkdir()
    monkeypatch.chdir(root)
    bad = [
        str(tmp_path / "other" / "b"),
        str(root / "data" / "b" / "sub"),
        "data/../elsewhere",
        str(root / "data"),
        str(root),
        ".",
        "..",
    ]
    for given in bad:
        register, seen = build_leaf()
        argv = ["--framework-root", str(root), "cmd", "--build", given]
        assert run_with(monkeypatch, register, argv) == 2, given
        assert "directly under <root>/data" in capsys.readouterr().err, given
        assert seen == [], given


def test_path_4_plain_name_passes_unchanged_without_a_root(monkeypatch):
    register, seen = build_leaf(required=True)
    assert run_with(monkeypatch, register, ["cmd", "--build", "b"]) == 0
    assert seen[0].build == "b"


def test_path_4_resolve_build_arg_rewrites_in_place(tmp_path):
    root = make_root(tmp_path)
    args = argparse.Namespace(build=str(root / "data" / "b"), framework_root=str(root))
    assert cli._resolve_build_arg(args) is None
    assert args.build == "b"
    args = argparse.Namespace(build=None)
    cli._resolve_build_arg(args)
    assert args.build is None


@pytest.mark.parametrize("path", COMMAND_PATHS, ids=lambda p: " ".join(p))
@pytest.mark.parametrize("required", [True, False])
def test_path_5_retired_project_flag_is_refused(monkeypatch, tmp_path, capsys, path, required):
    root = make_root(tmp_path)
    register, seen = registering(path, required=required)
    argv = ["--framework-root", str(root), *path, "--project", "b"]
    assert run_with(monkeypatch, register, argv) == 2
    err = capsys.readouterr().err
    assert "did you mean --build b?" in err
    assert err.startswith("error: ")
    assert seen == []
    with pytest.raises(SystemExit):
        run_with(monkeypatch, register, [*path, "--help"])
    assert "--project" not in capsys.readouterr().out


def test_path_5_retired_project_is_refused_before_a_missing_build(monkeypatch, capsys):
    register, seen = build_leaf(required=True)
    assert run_with(monkeypatch, register, ["cmd", "--project", "b"]) == 2
    assert "did you mean --build b?" in capsys.readouterr().err
    assert seen == []


def test_path_6_missing_required_build_exits_2(monkeypatch, capsys):
    register, seen = build_leaf(required=True)
    assert run_with(monkeypatch, register, ["cmd"]) == 2
    assert "--build <name> is required" in capsys.readouterr().err
    assert seen == []


def test_path_6_optional_build_may_be_absent_and_is_never_argparse_required(monkeypatch, capsys):
    register, seen = build_leaf(required=False)
    assert run_with(monkeypatch, register, ["cmd"]) == 0
    assert seen[0].build is None
    parser = argparse.ArgumentParser()
    cli.add_build_flag(parser, required=True, help="the build")
    actions = {a.dest: a for a in parser._actions}
    assert actions["build"].required is False
    assert actions["build"].help == "the build (required)"
    assert actions["retired_project"].help == argparse.SUPPRESS
    assert parser.get_default("build_required") is True


def test_path_7_did_you_mean_build(tmp_path, monkeypatch):
    root = make_root(tmp_path, builds=("b", "d"))
    cwd = tmp_path / "cwd"
    (cwd / "d").mkdir(parents=True)
    monkeypatch.chdir(cwd)
    assert cli.did_you_mean_build(root, "b") == " — did you mean --build b?"
    assert cli.did_you_mean_build(root, "nobuild") == ""
    assert cli.did_you_mean_build(root, "d") == ""  # an existing directory from the cwd
    assert cli.did_you_mean_build(root, "data/b") == ""  # a path


def test_path_8_dot_and_dotdot_refused_from_inside_a_build(monkeypatch, tmp_path, capsys):
    root = make_root(tmp_path)
    monkeypatch.chdir(root / "data" / "b")
    for given in (".", ".."):
        register, seen = build_leaf()
        argv = ["--framework-root", str(root), "cmd", "--build", given]
        assert run_with(monkeypatch, register, argv) == 2
        assert "directly under <root>/data" in capsys.readouterr().err
        assert seen == []


# --- §4.1 [The subcommand flag] ------------------------------------------------------------------


def flag_register(registry):
    registry.command("top", help="h", handler=lambda a: 0)
    registry.group("grp").command("leaf", help="h", handler=lambda a: 0)


FLAG_PATHS = [["top"], ["grp", "leaf"]]


def parsed_root(monkeypatch, argv):
    monkeypatch.setattr(cli, "discover_commands", lambda registry, package=None: flag_register(registry) or [])
    return cli.parse_arguments(argv).framework_root


@pytest.mark.parametrize("path", FLAG_PATHS, ids=lambda p: " ".join(p))
def test_flag_1_four_cases(monkeypatch, path):
    assert parsed_root(monkeypatch, ["--framework-root", "/before", *path]) == "/before"
    assert parsed_root(monkeypatch, ["--framework-root", "/before", *path, "--framework-root", "/after"]) == "/after"
    assert parsed_root(monkeypatch, [*path, "--framework-root", "/after"]) == "/after"
    assert parsed_root(monkeypatch, [*path]) is None


def test_flag_2_every_leaf_declares_it_with_suppress(monkeypatch):
    parser, registry = cli.build_parser()
    flag_register(registry)
    found = leaves(parser)
    assert len(found) == 2
    for leaf in found:
        action = framework_root_action(leaf)
        assert action is not None
        assert action.default == argparse.SUPPRESS
    assert framework_root_action(parser).default is None


# --- §7.1 [Suite isolation] ----------------------------------------------------------------------

CHILD_ENV_TEST = (
    "import os\n\n"
    "def test_root_absent():\n"
    "    assert 'DELTA_FRAMEWORK_ROOT' not in os.environ\n"
)

CHILD_GIT_TEST = '''
import subprocess


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=10)


def test_commit_and_config(tmp_path):
    assert git("init", "-q", cwd=tmp_path).returncode == 0
    (tmp_path / "f").write_text("x")
    assert git("add", "f", cwd=tmp_path).returncode == 0
    commit = git("-c", "user.name=t", "-c", "user.email=t@example.com",
                 "commit", "-q", "-m", "m", cwd=tmp_path)
    assert commit.returncode == 0, commit.stderr
    for key in ("commit.gpgsign", "core.hooksPath", "decoy.system"):
        assert git("config", "--get", key, cwd=tmp_path).returncode == 1, key
    log = git("log", "-1", "--format=%an <%ae>|%cn <%ce>", cwd=tmp_path)
    assert log.stdout.strip() == "t <t@example.com>|t <t@example.com>"
'''


def child_pytest(tmp_path, test_source, *, with_conftest, env_changes):
    child = tmp_path / "child"
    child.mkdir(exist_ok=True)
    for old in child.iterdir():
        old.unlink()
    (child / "test_child.py").write_text(test_source)
    if with_conftest:
        shutil.copy(Path(__file__).parent / "conftest.py", child / "conftest.py")
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("GIT_CONFIG_NOSYSTEM", "DELTA_FRAMEWORK_ROOT", "PYTEST_ADDOPTS")
        and not k.startswith(("GIT_AUTHOR_", "GIT_COMMITTER_", "GIT_CONFIG_"))
    }
    env.update({k: v for k, v in env_changes.items() if v is not None})
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir", str(child), str(child)],
        cwd=child,
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )


@pytest.mark.parametrize("decoy_set", [True, False])
def test_isolation_1_ambient_framework_root_is_stripped(tmp_path, decoy_set):
    env = {"DELTA_FRAMEWORK_ROOT": str(tmp_path / "decoy-root") if decoy_set else None}
    result = child_pytest(tmp_path, CHILD_ENV_TEST, with_conftest=True, env_changes=env)
    assert result.returncode == 0, result.stdout + result.stderr


def test_isolation_1_the_decoy_is_visible_without_the_fixture(tmp_path):
    env = {"DELTA_FRAMEWORK_ROOT": str(tmp_path / "decoy-root")}
    result = child_pytest(tmp_path, CHILD_ENV_TEST, with_conftest=False, env_changes=env)
    assert result.returncode != 0


def decoy_git_env(tmp_path):
    decoy_global = tmp_path / "decoy-global.gitconfig"
    decoy_global.write_text(
        f"[commit]\n\tgpgsign = true\n[core]\n\thooksPath = {tmp_path / 'no-such-hooks'}\n"
    )
    decoy_system = tmp_path / "decoy-system.gitconfig"
    decoy_system.write_text("[decoy]\n\tsystem = seen\n")
    return {"GIT_CONFIG_GLOBAL": str(decoy_global), "GIT_CONFIG_SYSTEM": str(decoy_system)}


def test_isolation_2_host_git_config_is_isolated(tmp_path):
    result = child_pytest(
        tmp_path, CHILD_GIT_TEST, with_conftest=True, env_changes=decoy_git_env(tmp_path)
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_isolation_2_the_decoys_bite_without_the_fixture(tmp_path):
    result = child_pytest(
        tmp_path, CHILD_GIT_TEST, with_conftest=False, env_changes=decoy_git_env(tmp_path)
    )
    assert result.returncode != 0


def test_isolation_fixtures_in_process():
    assert "DELTA_FRAMEWORK_ROOT" not in os.environ
    assert os.environ["GIT_CONFIG_GLOBAL"] == os.devnull
    assert os.environ["GIT_CONFIG_NOSYSTEM"] == "1"
    source = (Path(__file__).parent / "conftest.py").read_text()
    assert "GIT_AUTHOR" not in source and "GIT_COMMITTER" not in source
