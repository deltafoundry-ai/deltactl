"""`deltactl`: the operator console's shell (DeltaConsoleCore §4.1).

The argument parser, the command registry every directive's command module registers through,
the framework-root and `--build` conventions, the top-level help's `context:` block, and `main`,
the console's sole error boundary. No command handler, subparser or dispatch table lives here.
"""

from __future__ import annotations

import argparse
import importlib
import os
import pkgutil
import subprocess
import sys
import types
from pathlib import Path
from typing import Callable

from delta_console.framework import SHELL_GUARD_VAR, FrameworkUnavailable  # noqa: F401
from delta_console.session import load_session

FRAMEWORK_ROOT_ENV = "DELTA_FRAMEWORK_ROOT"
_FRAMEWORK_ROOT_HELP = "the Directive Loop root (default: $DELTA_FRAMEWORK_ROOT)"
_SESSION_PATH = Path(".delta") / "session.json"

Handler = Callable[[argparse.Namespace], int]


# --------------------------------------------------------------------------------------------
# The framework root
# --------------------------------------------------------------------------------------------


def _add_framework_root(parser: argparse.ArgumentParser) -> None:
    """Declare `--framework-root` on a leaf; SUPPRESS keeps a top-level value alive."""
    parser.add_argument("--framework-root", default=argparse.SUPPRESS, help=_FRAMEWORK_ROOT_HELP)


def resolve_framework_root(arg: str | None) -> Path:
    """The framework root from `--framework-root`, else `$DELTA_FRAMEWORK_ROOT`, made absolute."""
    raw = arg or os.environ.get(FRAMEWORK_ROOT_ENV)
    if not raw:
        print(
            "error: no framework root: pass --framework-root or set $DELTA_FRAMEWORK_ROOT",
            file=sys.stderr,
        )
        raise SystemExit(2)
    path = Path(raw)
    if not path.is_dir():
        print(f"error: framework root {raw} is not a directory", file=sys.stderr)
        raise SystemExit(2)
    return path.resolve()


# --------------------------------------------------------------------------------------------
# The build flag
# --------------------------------------------------------------------------------------------


def add_build_flag(
    parser: argparse.ArgumentParser, *, required: bool = False, help: str = "build name under data/"
) -> None:
    """Declare `--build` (never argparse-required) and the retired, hidden `--project`."""
    parser.add_argument("--build", default=None, help=f"{help} (required)" if required else help)
    parser.add_argument("--project", dest="retired_project", default=None, help=argparse.SUPPRESS)
    parser.set_defaults(build_required=required)


def _is_path(value: str) -> bool:
    return "/" in value or value.startswith("~") or value in (".", "..") or os.path.isabs(value)


def did_you_mean_build(framework_root: Path, value: str) -> str:
    """` — did you mean --build <value>?` when `value` names a build and nothing else."""
    if not value or _is_path(value) or Path(value).is_dir():
        return ""
    if (Path(framework_root) / "data" / value).is_dir():
        return f" — did you mean --build {value}?"
    return ""


def _refuse_retired_project(args: argparse.Namespace) -> None:
    value = getattr(args, "retired_project", None)
    if value is not None:
        raise ValueError(
            "--project names a project directory by its path; this command takes its build as "
            f"--build <name> — did you mean --build {value}?"
        )


def _require_build(args: argparse.Namespace) -> None:
    if getattr(args, "build_required", False) and getattr(args, "build", None) is None:
        raise ValueError("--build <name> is required: the build under data/")


def _resolve_build_arg(args: argparse.Namespace) -> None:
    """Rewrite a `--build` given as a path under `<root>/data/` into the build's name, once."""
    raw = getattr(args, "build", None)
    if raw is None or not _is_path(raw):
        return
    root = resolve_framework_root(getattr(args, "framework_root", None))
    data = (root / "data").resolve()
    resolved = Path(raw).expanduser().resolve()
    if raw in (".", "..") or resolved.parent != data or not resolved.is_dir():
        raise ValueError(
            f"--build {raw} names no build: a build given as a path is a directory "
            f"directly under {root}/data"
        )
    args.build = resolved.name


# --------------------------------------------------------------------------------------------
# The command registry
# --------------------------------------------------------------------------------------------


def _add_leaf(
    subparsers: argparse._SubParsersAction, name: str, help: str, handler: Handler
) -> argparse.ArgumentParser:
    parser = subparsers.add_parser(name, help=help, description=help)
    _add_framework_root(parser)
    parser.set_defaults(_handler=handler)
    return parser


class CommandGroup:
    """A top-level command holding leaves of its own (`promote gaps`, `gate run`)."""

    def __init__(
        self,
        name: str,
        parser: argparse.ArgumentParser,
        subparsers: argparse._SubParsersAction,
        help: str | None,
    ) -> None:
        self.name = name
        self.parser = parser
        self.help = help
        self._subparsers = subparsers
        self._leaves: dict[str, argparse.ArgumentParser] = {}

    def command(self, name: str, *, help: str, handler: Handler) -> argparse.ArgumentParser:
        if name in self._leaves:
            raise ValueError(f"command {f'{self.name} {name}'!r} registered twice")
        parser = _add_leaf(self._subparsers, name, help, handler)
        self._leaves[name] = parser
        return parser

    def names(self) -> list[str]:
        return sorted(self._leaves)


class CommandRegistry:
    """The top-level subparsers, through which every command module registers its commands."""

    def __init__(self, subparsers: argparse._SubParsersAction) -> None:
        self._subparsers = subparsers
        self._commands: dict[str, argparse.ArgumentParser] = {}
        self._groups: dict[str, CommandGroup] = {}

    def command(self, name: str, *, help: str, handler: Handler) -> argparse.ArgumentParser:
        if name in self._commands or name in self._groups:
            raise ValueError(f"command {name!r} registered twice")
        parser = _add_leaf(self._subparsers, name, help, handler)
        self._commands[name] = parser
        return parser

    def group(self, name: str, *, help: str | None = None) -> CommandGroup:
        if name in self._commands:
            raise ValueError(f"command {name!r} registered twice")
        existing = self._groups.get(name)
        if existing is not None:
            if help is not None and existing.help is not None and help != existing.help:
                raise ValueError(f"group {name!r} already has help {existing.help!r}")
            if help is not None and existing.help is None:
                self._adopt_help(existing, help)
            return existing
        kwargs = {} if help is None else {"help": help, "description": help}
        parser = self._subparsers.add_parser(name, **kwargs)
        subparsers = parser.add_subparsers(dest=f"{name}_subcommand", required=True)
        group = CommandGroup(name, parser, subparsers, help)
        self._groups[name] = group
        return group

    def _adopt_help(self, group: CommandGroup, help: str) -> None:
        """A help-less group takes the first help it is given, on its top-level help line too."""
        group.help = help
        group.parser.description = help
        # argparse lists a subcommand on the top-level help only through its choices pseudo-action,
        # made at add_parser time when a help is given; add it now, in creation order.
        order = list(self._subparsers._name_parser_map)
        position = order.index(group.name)
        actions = self._subparsers._choices_actions
        index = sum(1 for action in actions if action.dest in order[:position])
        action = self._subparsers._ChoicesPseudoAction(group.name, (), help)
        actions.insert(index, action)

    def names(self) -> list[str]:
        return sorted([*self._commands, *self._groups])


def discover_commands(
    registry: CommandRegistry, package: types.ModuleType | None = None
) -> list[str]:
    """Import each command module of `package` in sorted name order and call its `register`."""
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


# --------------------------------------------------------------------------------------------
# The top-level help's context block
# --------------------------------------------------------------------------------------------


def _wants_top_level_help(argv: list[str] | None, names: list[str]) -> bool:
    """True when `-h`/`--help` comes before any registered top-level command name."""
    tokens = sys.argv[1:] if argv is None else argv
    for token in tokens:
        if token in ("-h", "--help"):
            return True
        if token in names:
            return False
    return False


def _top_level_root_flag(tokens: list[str], names: list[str]) -> str | None:
    """The last top-level `--framework-root` value before any command name."""
    value = None
    for index, token in enumerate(tokens):
        if token in names:
            break
        if token == "--framework-root" and index + 1 < len(tokens):
            value = tokens[index + 1]
        elif token.startswith("--framework-root="):
            value = token.split("=", 1)[1]
    return value


def _console_line() -> str:
    console = Path(__file__).resolve().parent.parent
    try:
        result = subprocess.run(
            ["git", "-C", str(console), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return str(console)
    sha = result.stdout.strip()
    return f"{console} (git {sha})" if result.returncode == 0 and sha else str(console)


def _context_block(argv: list[str] | None, names: list[str]) -> str:
    tokens = sys.argv[1:] if argv is None else argv
    flag = _top_level_root_flag(tokens, names)
    root: Path | None = None
    if flag:
        raw, source = flag, "--framework-root"
    else:
        raw, source = os.environ.get(FRAMEWORK_ROOT_ENV) or None, "$DELTA_FRAMEWORK_ROOT"
    if raw is None:
        root_line = "not set — pass --framework-root or set $DELTA_FRAMEWORK_ROOT"
    elif not Path(raw).is_dir():
        root_line = f"{raw} — NOT A DIRECTORY  (from {source})"
    else:
        root = Path(raw).resolve()
        root_line = f"{root}  (from {source})"

    session = load_session()
    project = session.get("project")
    if not project:
        target_line = f"none — no session project in {Path.cwd() / _SESSION_PATH}"
    else:
        thread = session.get("thread") or "no thread"
        target_line = f"{project} ({thread})"
        if root is not None and not (root / "data" / project).is_dir():
            target_line += f" — not under {root}/data/"
        target_line += f"  [session: {_SESSION_PATH.as_posix()}]"

    return "\n".join(
        [
            "context:",
            f"  console:        {_console_line()}",
            f"  framework root: {root_line}",
            f"  target project: {target_line}",
        ]
    )


class _TopLevelParser(argparse.ArgumentParser):
    """The top-level parser: computes the `context:` epilog only for top-level help."""

    registry: CommandRegistry | None = None

    def parse_known_args(self, args=None, namespace=None):
        names = self.registry.names() if self.registry is not None else []
        if _wants_top_level_help(args, names):
            self.epilog = _context_block(args, names)
        else:
            self.epilog = None
        return super().parse_known_args(args, namespace)


# --------------------------------------------------------------------------------------------
# Parsing and the error boundary
# --------------------------------------------------------------------------------------------


def build_parser() -> tuple[argparse.ArgumentParser, CommandRegistry]:
    """The top-level parser and an empty registry over its subparsers."""
    parser = _TopLevelParser(
        prog="deltactl",
        description="deltactl: the operator console for Directive Loop.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--framework-root", default=None, help=_FRAMEWORK_ROOT_HELP)
    subparsers = parser.add_subparsers(
        dest="command", required=True, parser_class=argparse.ArgumentParser
    )
    registry = CommandRegistry(subparsers)
    parser.registry = registry
    return parser, registry


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser, registry = build_parser()
    discover_commands(registry)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Parse, check the build flag, dispatch: the console's sole error boundary."""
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
