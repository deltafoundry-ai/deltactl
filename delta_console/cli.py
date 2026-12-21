"""deltactl: the argparse shell, the command registry and the single error boundary.

This module holds no command handler, no subparser of its own and no dispatch table: every
command module under `delta_console.commands` registers itself through `register(registry)`.
"""

import argparse
import importlib
import os
import pkgutil
import subprocess
import sys
import types
from collections.abc import Callable
from pathlib import Path

from delta_console.framework import SHELL_GUARD_VAR, FrameworkUnavailable  # noqa: F401
from delta_console.session import load_session

_ROOT_HELP = "the Directive Loop root (default: $DELTA_FRAMEWORK_ROOT)"
_ROOT_VAR = "DELTA_FRAMEWORK_ROOT"

Handler = Callable[[argparse.Namespace], int]


def _add_framework_root(parser: argparse.ArgumentParser) -> None:
    """Declare `--framework-root` on a subparser so the top-level value survives dispatch."""
    parser.add_argument("--framework-root", default=argparse.SUPPRESS, help=_ROOT_HELP)


class CommandGroup:
    """A command with subcommands of its own; the group parser takes no flag and no handler."""

    def __init__(self, name: str, parser: argparse.ArgumentParser, help: str | None) -> None:
        self.name = name
        self.parser = parser
        self.help = help
        self._subparsers = parser.add_subparsers(dest=f"{name}_subcommand", required=True)

    def command(
        self, name: str, *, help: str, handler: Handler
    ) -> argparse.ArgumentParser:
        if name in self._subparsers._name_parser_map:
            raise ValueError(f"command {f'{self.name} {name}'!r} registered twice")
        parser = self._subparsers.add_parser(name, help=help)
        _add_framework_root(parser)
        parser.set_defaults(_handler=handler)
        return parser

    def names(self) -> list[str]:
        return sorted(self._subparsers._name_parser_map)


class CommandRegistry:
    """The top-level subparsers, and the groups made under them."""

    def __init__(self, subparsers: argparse._SubParsersAction) -> None:
        self._subparsers = subparsers
        self._groups: dict[str, CommandGroup] = {}

    def command(
        self, name: str, *, help: str, handler: Handler
    ) -> argparse.ArgumentParser:
        if name in self._subparsers._name_parser_map:
            raise ValueError(f"command {name!r} registered twice")
        parser = self._subparsers.add_parser(name, help=help)
        _add_framework_root(parser)
        parser.set_defaults(_handler=handler)
        return parser

    def group(self, name: str, *, help: str | None = None) -> CommandGroup:
        existing = self._groups.get(name)
        if existing is not None:
            if help is not None:
                if existing.help is None:
                    existing.help = help
                    # argparse fixed the group's line in `--help` at `add_parser`: replace it.
                    for action in self._subparsers._choices_actions:
                        if action.dest == name:
                            action.help = help
                elif existing.help != help:
                    raise ValueError(f"group {name!r} already has help {existing.help!r}")
            return existing
        if name in self._subparsers._name_parser_map:
            raise ValueError(f"command {name!r} registered twice")
        parser = self._subparsers.add_parser(name, help=help)
        group = CommandGroup(name, parser, help)
        self._groups[name] = group
        return group

    def names(self) -> list[str]:
        return sorted(self._subparsers._name_parser_map)


def build_parser() -> tuple[argparse.ArgumentParser, CommandRegistry]:
    parser = argparse.ArgumentParser(
        prog="deltactl",
        description="deltactl: the operator console for Directive Loop.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--framework-root", default=None, help=_ROOT_HELP)
    subparsers = parser.add_subparsers(dest="command", required=True)
    return parser, CommandRegistry(subparsers)


def discover_commands(
    registry: CommandRegistry, package: types.ModuleType | None = None
) -> list[str]:
    """Call `register(registry)` on each module of the package, in sorted name order."""
    if package is None:
        package = importlib.import_module("delta_console.commands")
    names = sorted(info.name for info in pkgutil.iter_modules(package.__path__))
    for name in names:
        module = importlib.import_module(f"{package.__name__}.{name}")
        register = getattr(module, "register", None)
        if not callable(register):
            raise TypeError(f"{package.__name__}.{name} has no register()")
        register(registry)
    return names


def add_build_flag(
    parser: argparse.ArgumentParser, *, required: bool = False, help: str = "build name under data/"
) -> None:
    """`--build <name>`, never argparse-required, and the retired `--project`."""
    parser.add_argument("--build", default=None, help=f"{help} (required)" if required else help)
    parser.add_argument("--project", dest="retired_project", default=None, help=argparse.SUPPRESS)
    parser.set_defaults(build_required=required)


def did_you_mean_build(framework_root: Path, value: str) -> str:
    """` — did you mean --build <value>?` for a plain name that is a build and no local directory."""
    if "/" in value or value.startswith("~") or value in (".", ".."):
        return ""
    if Path(value).is_dir():
        return ""
    if (Path(framework_root) / "data" / value).is_dir():
        return f" — did you mean --build {value}?"
    return ""


def resolve_framework_root(arg: str | None) -> Path:
    """The absolute root from `--framework-root` or `$DELTA_FRAMEWORK_ROOT`; exit 2 if unusable."""
    raw = arg if arg else os.environ.get(_ROOT_VAR)
    if not raw:
        print(
            f"error: no framework root: pass --framework-root or set ${_ROOT_VAR}",
            file=sys.stderr,
        )
        raise SystemExit(2)
    root = Path(raw).resolve()
    if not root.is_dir():
        print(f"error: framework root {str(root)!r} is not a directory", file=sys.stderr)
        raise SystemExit(2)
    return root


def _refuse_retired_project(args: argparse.Namespace) -> None:
    value = getattr(args, "retired_project", None)
    if value is not None:
        raise ValueError(
            "--project names a project directory by its path; this command takes its build "
            f"as --build <name> — did you mean --build {value}?"
        )


def _require_build(args: argparse.Namespace) -> None:
    if getattr(args, "build_required", False) and getattr(args, "build", None) is None:
        raise ValueError("--build <name> is required: the build under data/")


def _resolve_build_arg(args: argparse.Namespace) -> None:
    """Rewrite a `--build` given as a path directly under `<root>/data` to the build's name."""
    raw = getattr(args, "build", None)
    if raw is None:
        return
    is_dot = raw in (".", "..")
    if not (is_dot or raw.startswith("~") or "/" in raw):
        return
    root = resolve_framework_root(getattr(args, "framework_root", None))
    data = root / "data"
    refusal = (
        f"--build {raw!r} must be a build name, or a path to a directory directly under "
        f"<root>/data, that is directly under {data}"
    )
    if is_dot:
        raise ValueError(refusal)
    path = Path(raw).expanduser().resolve()
    if path.parent != data:
        raise ValueError(refusal)
    args.build = path.name


def _wants_top_level_help(argv: list[str] | None, names: list[str]) -> bool:
    """True when `-h`/`--help` comes before any command name."""
    for arg in sys.argv[1:] if argv is None else argv:
        if arg in names:
            return False
        if arg in ("-h", "--help"):
            return True
    return False


def _flag_value(argv: list[str], flag: str) -> str | None:
    for index, arg in enumerate(argv):
        if arg == flag:
            return argv[index + 1] if index + 1 < len(argv) else None
        if arg.startswith(flag + "="):
            return arg[len(flag) + 1 :]
    return None


def _git_short_sha(directory: Path) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(directory), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    sha = result.stdout.strip()
    return sha if result.returncode == 0 and sha else None


def _context_block(argv: list[str]) -> str:
    console = Path(__file__).resolve().parent.parent
    sha = _git_short_sha(console)
    console_line = f"console: {console}" + (f" (git {sha})" if sha else "")

    flag = _flag_value(argv, "--framework-root")
    root: Path | None = None
    if flag:
        root, source = Path(flag).resolve(), "--framework-root"
    elif os.environ.get(_ROOT_VAR):
        root, source = Path(os.environ[_ROOT_VAR]).resolve(), f"${_ROOT_VAR}"
    if root is None:
        root_line = f"framework root: not set — pass --framework-root or set ${_ROOT_VAR}"
    elif root.is_dir():
        root_line = f"framework root: {root} (from {source})"
    else:
        root_line = f"framework root: {root} (from {source}) — NOT A DIRECTORY"

    session = load_session()
    project = session.get("project")
    if not project:
        target_line = "target project: none — no project in .delta/session.json"
    else:
        target_line = f"target project: {project}"
        if session.get("thread"):
            target_line += f" (thread {session['thread']})"
        if root is not None and root.is_dir() and not (root / "data" / str(project)).is_dir():
            target_line += f" — not under {root}/data/"
        target_line += "  [session: .delta/session.json]"

    return "\n".join(["context:", f"  {console_line}", f"  {root_line}", f"  {target_line}"])


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser, registry = build_parser()
    discover_commands(registry)
    if _wants_top_level_help(argv, registry.names()):
        parser.epilog = _context_block(sys.argv[1:] if argv is None else argv)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """The sole application error boundary."""
    args = parse_arguments(argv)
    try:
        _refuse_retired_project(args)
        _require_build(args)
        _resolve_build_arg(args)
        return args._handler(args)
    except FrameworkUnavailable as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3
    except (
        FileNotFoundError,
        ValueError,
        RuntimeError,
        subprocess.CalledProcessError,
        subprocess.TimeoutExpired,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
