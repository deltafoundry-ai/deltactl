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
from delta_console.framework import FrameworkUnavailable
from delta_console.session import save_session

ROOT_HELP = "the Directive Loop root (default: $DELTA_FRAMEWORK_ROOT)"
REPO = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def work(tmp_path, monkeypatch):
    """Each test runs in an empty cwd, so no session of the checkout is read."""
    path = tmp_path / "work"
    path.mkdir()
    monkeypatch.chdir(path)
    return path


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "root"
    (path / "data" / "b1").mkdir(parents=True)
    (path / "data" / "b1" / "below").mkdir()
    return path


class Recorder:
    """A handler that keeps the namespaces it was called with."""

    def __init__(self, code=0):
        self.code = code
        self.calls = []

    def __call__(self, args):
        self.calls.append(args)
        return self.code


def install(monkeypatch, register):
    """Make `register` the only command discovery, for `parse_arguments` and `main`."""

    def discover(registry, package=None):
        register(registry)
        return []

    monkeypatch.setattr(cli, "discover_commands", discover)


def raising(error):
    def handler(args):
        raise error

    return handler


def install_probe(monkeypatch, handler):
    install(monkeypatch, lambda registry: registry.command("probe", help="p", handler=handler))


def install_build_leaves(monkeypatch):
    """`probe` (--build optional), `gate must` (--build required) and `tail <build>`."""
    handler = Recorder()

    def register(registry):
        cli.add_build_flag(registry.command("probe", help="p", handler=handler))
        must = registry.group("gate").command("must", help="m", handler=handler)
        cli.add_build_flag(must, required=True)
        registry.command("tail", help="t", handler=handler).add_argument("build")

    install(monkeypatch, register)
    return handler


def help_text(capsys, argv):
    with pytest.raises(SystemExit) as exit_info:
        cli.main(argv)
    assert exit_info.value.code == 0
    return capsys.readouterr().out


def context_line(text, label):
    lines = [line.strip() for line in text.splitlines() if line.strip().startswith(f"{label}:")]
    assert len(lines) == 1, text
    return lines[0]


def leaf_parsers(parser):
    groups = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
    if not groups:
        yield parser
    for group in groups:
        for child in group.choices.values():
            yield from leaf_parsers(child)


def root_action(parser):
    return next(a for a in parser._actions if "--framework-root" in a.option_strings)


# --- CLI ---------------------------------------------------------------------------------------


def test_help_exits_zero(capsys):
    assert "usage: deltactl" in help_text(capsys, ["--help"])


def test_parse_arguments_parses_a_subcommand(monkeypatch):
    handler = Recorder()
    install_probe(monkeypatch, handler)

    args = cli.parse_arguments(["probe"])

    assert (args.command, args._handler, args.framework_root) == ("probe", handler, None)


def test_unset_root_exits_2_with_a_message(monkeypatch, capsys):
    install_probe(monkeypatch, lambda args: cli.resolve_framework_root(args.framework_root))

    with pytest.raises(SystemExit) as exit_info:
        cli.main(["probe"])

    assert exit_info.value.code == 2
    assert capsys.readouterr().err.startswith("error: ")


def test_root_that_is_a_file_exits_2(tmp_path, capsys):
    (tmp_path / "file").write_text("x")

    with pytest.raises(SystemExit) as exit_info:
        cli.resolve_framework_root(str(tmp_path / "file"))

    assert exit_info.value.code == 2
    assert capsys.readouterr().err.startswith("error: ")


def test_empty_flag_resolves_to_the_environment(monkeypatch, root):
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", str(root))
    seen = []
    install_probe(
        monkeypatch,
        lambda args: seen.append(cli.resolve_framework_root(args.framework_root)) or 0,
    )

    assert cli.main(["probe", "--framework-root", ""]) == 0
    assert seen == [root]


def test_framework_unavailable_exits_3(monkeypatch, capsys):
    install_probe(monkeypatch, raising(FrameworkUnavailable("no framework here")))

    assert cli.main(["probe"]) == 3
    assert capsys.readouterr().err == "error: no framework here\n"


def test_timeout_exits_2_with_one_error_line(monkeypatch, capsys):
    install_probe(monkeypatch, raising(subprocess.TimeoutExpired(["slow-tool", "go"], 17)))

    assert cli.main(["probe"]) == 2
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 1
    assert lines[0].startswith("error: ")
    assert "slow-tool" in lines[0] and "17 seconds" in lines[0]


@pytest.mark.parametrize(
    "error",
    [
        FileNotFoundError("gone"),
        ValueError("bad"),
        RuntimeError("broke"),
        subprocess.CalledProcessError(1, ["tool"]),
    ],
)
def test_expected_errors_exit_2(monkeypatch, capsys, error):
    install_probe(monkeypatch, raising(error))

    assert cli.main(["probe"]) == 2
    assert capsys.readouterr().err == f"error: {error}\n"


def test_system_exit_propagates_unchanged(monkeypatch, capsys):
    error = SystemExit(7)
    install_probe(monkeypatch, raising(error))

    with pytest.raises(SystemExit) as exit_info:
        cli.main(["probe"])

    assert exit_info.value is error
    assert capsys.readouterr().err == ""


def test_prog_and_description():
    parser, _ = cli.build_parser()
    assert parser.prog == "deltactl"
    assert parser.description == "deltactl: the operator console for Directive Loop."


def test_help_prints_the_description(capsys):
    assert "deltactl: the operator console for Directive Loop." in help_text(capsys, ["--help"])


def test_pyproject_names_the_one_script():
    project = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]

    assert project["name"] == "deltactl"
    assert project["scripts"] == {"deltactl": "delta_console.cli:main"}


def test_every_framework_root_option_has_the_help():
    parser, registry = cli.build_parser()
    cli.discover_commands(registry)
    registry.command("zz-probe", help="p", handler=Recorder())
    registry.group("zz-group").command("zz-leaf", help="l", handler=Recorder())

    for each in [parser, *leaf_parsers(parser)]:
        assert root_action(each).help == ROOT_HELP, each.prog


def test_bare_command_is_a_usage_error(capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli.main([])

    assert exit_info.value.code == 2
    assert "required: command" in capsys.readouterr().err


# --- The command registry ----------------------------------------------------------------------


def make_package(tmp_path, monkeypatch, name, modules):
    directory = tmp_path / "packages" / name
    directory.mkdir(parents=True)
    (directory / "__init__.py").write_text("calls = []\n")
    for module, source in modules.items():
        (directory / f"{module}.py").write_text(source)
    monkeypatch.syspath_prepend(str(tmp_path / "packages"))
    importlib.invalidate_caches()
    return importlib.import_module(name)


def test_discovery_registers_in_sorted_name_order(tmp_path, monkeypatch):
    source = "import {package}\ndef register(registry):\n    {package}.calls.append('{module}')\n"
    package = make_package(
        tmp_path,
        monkeypatch,
        "cmdpkg_order",
        {m: source.format(package="cmdpkg_order", module=m) for m in ("b", "a")},
    )
    _, registry = cli.build_parser()

    assert cli.discover_commands(registry, package) == ["a", "b"]
    assert package.calls == ["a", "b"]


def test_discovery_sorts_whatever_order_the_finder_gives(tmp_path, monkeypatch):
    source = "def register(registry):\n    pass\n"
    package = make_package(tmp_path, monkeypatch, "cmdpkg_unsorted", {"a": source, "b": source})
    real = cli.pkgutil.iter_modules
    monkeypatch.setattr(cli.pkgutil, "iter_modules", lambda *a: list(real(*a))[::-1])
    _, registry = cli.build_parser()

    assert cli.discover_commands(registry, package) == ["a", "b"]


def test_module_without_register_raises(tmp_path, monkeypatch):
    package = make_package(tmp_path, monkeypatch, "cmdpkg_missing", {"lonely": "x = 1\n"})
    _, registry = cli.build_parser()

    with pytest.raises(TypeError) as error:
        cli.discover_commands(registry, package)

    assert str(error.value) == "cmdpkg_missing.lonely has no register()"


def test_module_with_uncallable_register_raises(tmp_path, monkeypatch):
    package = make_package(tmp_path, monkeypatch, "cmdpkg_noncall", {"m": "register = 5\n"})
    _, registry = cli.build_parser()

    with pytest.raises(TypeError) as error:
        cli.discover_commands(registry, package)

    assert str(error.value) == "cmdpkg_noncall.m has no register()"


@pytest.mark.parametrize("argv", [["top", "--name", "n"], ["grp", "leaf", "--name", "n"]])
def test_leaf_reaches_its_own_handler(monkeypatch, argv):
    top, leaf = Recorder(code=11), Recorder(code=11)

    def register(registry):
        registry.command("top", help="t", handler=top).add_argument("--name")
        registry.group("grp").command("leaf", help="l", handler=leaf).add_argument("--name")

    install(monkeypatch, register)

    assert cli.main(argv) == 11
    reached, other = (top, leaf) if argv[0] == "top" else (leaf, top)
    assert [args.name for args in reached.calls] == ["n"]
    assert other.calls == []


@pytest.mark.parametrize("path", ["top", "grp leaf"])
def test_each_leaf_declares_a_suppressed_framework_root(path):
    parser, registry = cli.build_parser()
    leaves = {
        "top": registry.command("top", help="t", handler=Recorder()),
        "grp leaf": registry.group("grp").command("leaf", help="l", handler=Recorder()),
    }
    assert root_action(leaves[path]).default is argparse.SUPPRESS


def test_a_group_asked_for_again_is_the_same_group():
    parser, registry = cli.build_parser()
    first = registry.group("promote", help="promotion")
    first.command("one", help="1", handler=Recorder())

    second = registry.group("promote")
    second.command("two", help="2", handler=Recorder())

    assert second is first
    assert parser.parse_args(["promote", "one"]).promote_subcommand == "one"
    assert parser.parse_args(["promote", "two"]).promote_subcommand == "two"


def test_a_group_asked_for_with_other_help_raises():
    _, registry = cli.build_parser()
    registry.group("promote", help="promotion")

    with pytest.raises(ValueError) as error:
        registry.group("promote", help="other")

    assert str(error.value) == "group 'promote' already has help 'promotion'"


def test_a_group_adopts_the_first_help_it_is_given():
    parser, registry = cli.build_parser()
    first = registry.group("promote")

    assert registry.group("promote", help="helpful-words") is first
    assert any(
        "promote" in line and "helpful-words" in line
        for line in parser.format_help().splitlines()
    )
    with pytest.raises(ValueError):
        registry.group("promote", help="other")


def _command_twice(registry):
    registry.command("x", help="h", handler=Recorder())
    registry.command("x", help="h", handler=Recorder())


def _group_over_command(registry):
    registry.command("x", help="h", handler=Recorder())
    registry.group("x")


def _command_over_group(registry):
    registry.group("x")
    registry.command("x", help="h", handler=Recorder())


def _leaf_twice(registry):
    registry.group("g").command("leaf", help="h", handler=Recorder())
    registry.group("g").command("leaf", help="h", handler=Recorder())


@pytest.mark.parametrize(
    ("duplicate", "path"),
    [
        (_command_twice, "x"),
        (_group_over_command, "x"),
        (_command_over_group, "x"),
        (_leaf_twice, "g leaf"),
    ],
)
def test_a_duplicate_registration_raises(duplicate, path):
    _, registry = cli.build_parser()

    with pytest.raises(ValueError) as error:
        duplicate(registry)

    assert str(error.value) == f"command '{path}' registered twice"


def test_cli_names_no_command_module_and_holds_no_handler():
    tree = ast.parse(Path(cli.__file__).read_text(encoding="utf-8"))
    imported = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            prefix = "delta_console." if node.level else ""
            module = f"{prefix}{node.module or ''}".rstrip(".")
            imported += [f"{module}.{alias.name}" for alias in node.names]
    assert not [name for name in imported if name.startswith("delta_console.commands.")]

    defined = [n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]
    assert not [name for name in defined if name.startswith("_cmd_")]
    assert "_DISPATCH" not in [n.id for n in ast.walk(tree) if isinstance(n, ast.Name)]


def test_top_level_names_are_sorted():
    _, registry = cli.build_parser()
    registry.command("zeta", help="z", handler=Recorder())
    registry.group("alpha")

    assert registry.names() == ["alpha", "zeta"]


def test_group_names_are_sorted():
    _, registry = cli.build_parser()
    group = registry.group("g")
    for name in ("two", "one", "three"):
        group.command(name, help=name, handler=Recorder())

    assert group.names() == ["one", "three", "two"]


def test_empty_group_has_no_names():
    _, registry = cli.build_parser()
    assert registry.group("g").names() == []


# --- The help block ----------------------------------------------------------------------------


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    path = tmp_path / "checkout"
    (path / "delta_console").mkdir(parents=True)
    monkeypatch.setattr(cli, "__file__", str(path / "delta_console" / "cli.py"))
    return path.resolve()


def git(cwd, *argv):
    result = subprocess.run(
        ["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@example.com", *argv],
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    return result.stdout.strip()


def test_help_block_reports_session_and_environment_root(monkeypatch, capsys, root, checkout):
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", str(root))
    save_session({"project": "b1", "thread": None, "directive": None})

    out = help_text(capsys, ["--help"])

    assert "context:" in out
    assert context_line(out, "console") == f"console: {checkout}"
    assert context_line(out, "framework root") == (
        f"framework root: {root.resolve()} (from $DELTA_FRAMEWORK_ROOT)"
    )
    assert context_line(out, "target project") == (
        "target project: b1 (thread: none)  [session: .delta/session.json]"
    )


def test_help_block_names_the_console_commit(capsys, checkout):
    git(checkout, "init", "-q")
    git(checkout, "commit", "-q", "--allow-empty", "-m", "m")
    sha = git(checkout, "rev-parse", "--short", "HEAD")

    out = help_text(capsys, ["-h"])

    assert context_line(out, "console") == f"console: {checkout} (git {sha})"


def test_help_block_with_neither_root_nor_session(capsys):
    out = help_text(capsys, ["--help"])

    assert context_line(out, "framework root").startswith("framework root: not set — ")
    assert context_line(out, "target project").startswith("target project: none — ")


@pytest.mark.parametrize("form", ["separate", "joined"])
def test_help_block_prefers_the_flag(monkeypatch, capsys, root, tmp_path, form):
    other = tmp_path / "other-root"
    other.mkdir()
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", str(other))
    flag = ["--framework-root", str(root)] if form == "separate" else [f"--framework-root={root}"]

    out = help_text(capsys, [*flag, "--help"])

    assert context_line(out, "framework root") == (
        f"framework root: {root.resolve()} (from --framework-root)"
    )


def test_help_block_marks_a_root_that_is_no_directory(capsys, tmp_path):
    out = help_text(capsys, ["--framework-root", str(tmp_path / "absent-root"), "--help"])

    assert context_line(out, "framework root").endswith("— NOT A DIRECTORY")


def test_help_block_flags_a_project_with_no_build(monkeypatch, capsys, root):
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", str(root))
    save_session({"project": "no-such-build", "thread": "t9", "directive": None})

    line = context_line(help_text(capsys, ["--help"]), "target project")

    assert line == (
        f"target project: no-such-build (thread: t9) — not under {root.resolve()}/data/"
        "  [session: .delta/session.json]"
    )


def test_subcommand_help_has_no_block(monkeypatch, capsys):
    install(monkeypatch, lambda r: r.command("run", help="r", handler=Recorder()))

    assert "context:" not in help_text(capsys, ["run", "--help"])


@pytest.mark.parametrize(
    ("argv", "wanted"),
    [
        (["-h"], True),
        (["--framework-root", "x", "--help"], True),
        (["run", "--help"], False),
        (["run"], False),
    ],
)
def test_wants_top_level_help(argv, wanted):
    assert cli._wants_top_level_help(argv, ["run"]) is wanted


def test_target_line_ends_with_the_session_path(capsys):
    save_session({"project": "some-build", "thread": None, "directive": None})

    line = context_line(help_text(capsys, ["--help"]), "target project")

    assert line.endswith("  [session: .delta/session.json]")


# --- The framework root ------------------------------------------------------------------------


@pytest.mark.parametrize("given", ["flag", "environment"])
def test_a_relative_root_resolves_to_its_absolute_path(monkeypatch, root, tmp_path, given):
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.chdir(tmp_path / "elsewhere")
    if given == "environment":
        monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", "../root")

    resolved = cli.resolve_framework_root("../root" if given == "flag" else None)

    assert resolved == root.resolve()
    assert resolved.is_absolute()


# --- A build given as a path -------------------------------------------------------------------

LEAVES = [["probe", "--build"], ["gate", "must", "--build"], ["tail"]]


@pytest.mark.parametrize("leaf", LEAVES)
@pytest.mark.parametrize("form", ["absolute", "relative", "home"])
def test_a_path_to_a_build_reaches_the_handler_as_its_name(monkeypatch, root, leaf, form):
    handler = install_build_leaves(monkeypatch)
    monkeypatch.chdir(root)
    monkeypatch.setenv("HOME", str(root.parent))
    value = {"absolute": f"{root}/data/b1", "relative": "data/b1", "home": "~/root/data/b1"}[form]

    assert cli.main(["--framework-root", str(root), *leaf, value]) == 0
    assert [args.build for args in handler.calls] == ["b1"]


@pytest.mark.parametrize("leaf", LEAVES)
@pytest.mark.parametrize(
    "value",
    ["{tmp}/outside", "data/b1/below", "data/../outside", ".", ".."],
)
def test_any_other_path_is_refused(monkeypatch, capsys, root, tmp_path, leaf, value):
    handler = install_build_leaves(monkeypatch)
    monkeypatch.chdir(root)

    code = cli.main(["--framework-root", str(root), *leaf, value.format(tmp=tmp_path)])

    assert code == 2
    err = capsys.readouterr().err
    assert "directly under <root>/data" in err
    assert handler.calls == []


def test_an_empty_build_counts_as_omitted_where_it_may_be(monkeypatch, capsys, root):
    handler = install_build_leaves(monkeypatch)

    assert cli.main(["--framework-root", str(root), "probe", "--build", ""]) == 0
    assert [args.build for args in handler.calls] == [None]
    for leaf in (["gate", "must", "--build"], ["tail"]):
        assert cli.main(["--framework-root", str(root), *leaf, ""]) == 2
        assert "directly under <root>/data" in capsys.readouterr().err
    assert len(handler.calls) == 1


@pytest.mark.parametrize("value", [".", ".."])
def test_a_bare_dot_is_refused_with_no_framework_root(monkeypatch, capsys, value):
    handler = install_build_leaves(monkeypatch)

    assert cli.main(["probe", "--build", value]) == 2
    assert "directly under <root>/data" in capsys.readouterr().err
    assert handler.calls == []


@pytest.mark.parametrize("value", [".", ".."])
def test_a_bare_dot_is_refused_from_inside_a_build(monkeypatch, capsys, root, value):
    handler = install_build_leaves(monkeypatch)
    monkeypatch.chdir(root / "data" / "b1")

    assert cli.main(["--framework-root", str(root), "probe", "--build", value]) == 2
    assert "directly under <root>/data" in capsys.readouterr().err
    assert handler.calls == []


def test_a_plain_name_passes_unchanged(monkeypatch):
    handler = install_build_leaves(monkeypatch)

    assert cli.main(["probe", "--build", "not-yet-built"]) == 0
    assert [args.build for args in handler.calls] == ["not-yet-built"]


@pytest.mark.parametrize("leaf", [["probe"], ["gate", "must"]])
def test_the_retired_project_flag_is_refused(monkeypatch, capsys, root, leaf):
    handler = install_build_leaves(monkeypatch)

    assert cli.main(["--framework-root", str(root), *leaf, "--project", "b1"]) == 2
    assert "did you mean --build b1?" in capsys.readouterr().err
    assert handler.calls == []


@pytest.mark.parametrize("leaf", [["probe"], ["gate", "must"]])
def test_the_retired_flag_is_not_in_the_help(monkeypatch, capsys, leaf):
    install_build_leaves(monkeypatch)

    out = help_text(capsys, [*leaf, "--help"])

    assert "--build" in out
    assert "--project" not in out


def test_a_missing_required_build_is_refused(monkeypatch, capsys):
    handler = install_build_leaves(monkeypatch)

    assert cli.main(["gate", "must"]) == 2
    assert "--build <name> is required" in capsys.readouterr().err
    assert handler.calls == []


def test_a_missing_optional_build_reaches_the_handler(monkeypatch):
    handler = install_build_leaves(monkeypatch)

    assert cli.main(["probe"]) == 0
    assert [args.build for args in handler.calls] == [None]


@pytest.mark.parametrize(("required", "text"), [(True, "which (required)"), (False, "which")])
def test_build_flag_help(required, text):
    parser = argparse.ArgumentParser()
    cli.add_build_flag(parser, required=required, help="which")

    action = next(a for a in parser._actions if a.dest == "build")

    assert (action.help, action.required) == (text, False)
    assert parser.parse_args([]).build_required is required


def test_did_you_mean_names_a_build(root):
    assert cli.did_you_mean_build(root, "b1") == " — did you mean --build b1?"


def test_did_you_mean_is_silent_for_no_build(root):
    assert cli.did_you_mean_build(root, "no-such-build") == ""


def test_did_you_mean_is_silent_for_an_existing_directory(root, work):
    (work / "b1").mkdir()
    assert cli.did_you_mean_build(root, "b1") == ""


def test_did_you_mean_is_silent_for_a_path(root):
    assert cli.did_you_mean_build(root, "sub/../b1") == ""


# --- The subcommand flag -----------------------------------------------------------------------


@pytest.mark.parametrize("leaf", [["top"], ["grp", "leaf"]])
@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        ("/root-before", None, "/root-before"),
        ("/root-before", "/root-after", "/root-after"),
        (None, "/root-after", "/root-after"),
        (None, None, None),
    ],
)
def test_the_subcommand_flag(monkeypatch, leaf, before, after, expected):
    handler = Recorder()

    def register(registry):
        registry.command("top", help="t", handler=handler)
        registry.group("grp").command("leaf", help="l", handler=handler)

    install(monkeypatch, register)
    argv = [
        *(["--framework-root", before] if before else []),
        *leaf,
        *(["--framework-root", after] if after else []),
    ]

    assert cli.main(argv) == 0
    assert [args.framework_root for args in handler.calls] == [expected]


def test_no_leaf_overrides_the_top_level_root():
    parser, registry = cli.build_parser()
    cli.discover_commands(registry)
    registry.group("zz-group").command("zz-leaf", help="l", handler=Recorder())

    leaves = list(leaf_parsers(parser))

    assert leaves
    for leaf in leaves:
        assert root_action(leaf).default is argparse.SUPPRESS, leaf.prog


# --- Suite isolation ---------------------------------------------------------------------------


def child_suite(tmp_path, name, probe, env):
    """Run `probe` under a copy of this suite's conftest, in a child pytest with `env`."""
    suite = tmp_path / name
    suite.mkdir()
    shutil.copy(Path(__file__).with_name("conftest.py"), suite / "conftest.py")
    (suite / "pytest.ini").write_text("[pytest]\n")
    (suite / "test_probe.py").write_text(probe)
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(suite)],
        cwd=suite,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )


def shell_env():
    """This environment without what the suite's fixtures, or an identity, would have set."""
    dropped = ("DELTA_FRAMEWORK_ROOT", "GIT_CONFIG", "GIT_AUTHOR_", "GIT_COMMITTER_")
    return {key: value for key, value in os.environ.items() if not key.startswith(dropped)}


@pytest.mark.parametrize("ambient", [None, "/decoy-framework-root"])
def test_the_suite_hides_an_ambient_framework_root(tmp_path, ambient):
    env = shell_env()
    if ambient:
        env["DELTA_FRAMEWORK_ROOT"] = ambient
    probe = "import os\n\ndef test_probe():\n    assert 'DELTA_FRAMEWORK_ROOT' not in os.environ\n"

    result = child_suite(tmp_path, "root-suite", probe, env)

    assert result.returncode == 0, result.stdout + result.stderr


GIT_PROBE = """\
import subprocess


def test_probe(tmp_path):
    def git(*argv):
        return subprocess.run(
            ["git", "-C", str(tmp_path), *argv], capture_output=True, text=True, timeout=5
        )

    assert git("init", "-q").returncode == 0
    commit = git(
        "-c", "user.name=t", "-c", "user.email=t@example.com",
        "commit", "--allow-empty", "-m", "m",
    )
    assert commit.returncode == 0, commit.stderr
    for key in ("commit.gpgsign", "core.hooksPath", "decoy.system"):
        assert git("config", "--get", key).returncode == 1, key
    identity = git("log", "-1", "--format=%an <%ae>|%cn <%ce>").stdout.strip()
    assert identity == "t <t@example.com>|t <t@example.com>"
"""


def test_the_suite_hides_the_host_git_config(tmp_path):
    global_config = tmp_path / "decoy-global"
    global_config.write_text(
        f"[commit]\n\tgpgsign = true\n[core]\n\thooksPath = {tmp_path / 'no-hooks'}\n"
    )
    system_config = tmp_path / "decoy-system"
    system_config.write_text("[decoy]\n\tsystem = seen\n")
    env = shell_env()
    env["GIT_CONFIG_GLOBAL"] = str(global_config)
    env["GIT_CONFIG_SYSTEM"] = str(system_config)

    result = child_suite(tmp_path, "git-suite", GIT_PROBE, env)

    assert result.returncode == 0, result.stdout + result.stderr
