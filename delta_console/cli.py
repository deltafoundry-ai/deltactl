"""`deltactl`: the operator console for Directive Loop.

This module is the shell only: the argument parser, the command registry, the build and framework
root resolution, and `main`, the sole error boundary. Commands live in `delta_console.commands.*`
and register themselves through `discover_commands`.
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

_FRAMEWORK_ROOT_HELP = "the Directive Loop root (default: $DELTA_FRAMEWORK_ROOT)"

Handler = Callable[[argparse.Namespace], int]


# ---------------------------------------------------------------------------------------------
# Resolution: the framework root and the build
# ---------------------------------------------------------------------------------------------


def _add_framework_root(parser: argparse.ArgumentParser) -> None:
    """Give a subcommand leaf `--framework-root` without overriding the top-level value."""
    parser.add_argument(
        "--framework-root",
        default=argparse.SUPPRESS,
        help=_FRAMEWORK_ROOT_HELP,
    )


def resolve_framework_root(arg: str | None) -> Path:
    """The absolute framework root from `--framework-root` or `$DELTA_FRAMEWORK_ROOT`."""
    raw = arg or os.environ.get("DELTA_FRAMEWORK_ROOT")
    if not raw:
        print(
            "error: no framework root: pass --framework-root or set $DELTA_FRAMEWORK_ROOT",
            file=sys.stderr,
        )
        raise SystemExit(2)
    if not Path(raw).is_dir():
        print(f"error: framework root {raw!r} is not a directory", file=sys.stderr)
        raise SystemExit(2)
    return Path(raw).resolve()


def add_build_flag(
    parser: argparse.ArgumentParser,
    *,
    required: bool = False,
    help: str = "build name under data/",
) -> None:
    """Declare `--build <name>` (never argparse-required) and the retired `--project`."""
    parser.add_argument(
        "--build",
        default=None,
        help=f"{help} (required)" if required else help,
    )
    parser.add_argument(
        "--project",
        dest="retired_project",
        default=None,
        help=argparse.SUPPRESS,
    )
    parser.set_defaults(build_required=required)


def _refuse_retired_project(args: argparse.Namespace) -> None:
    retired = getattr(args, "retired_project", None)
    if retired is not None:
        raise ValueError(
            f"--project names a project directory by its path; this command takes its build "
            f"as --build <name> — did you mean --build {retired}?"
        )


def _require_build(args: argparse.Namespace) -> None:
    if getattr(args, "build_required", False) and getattr(args, "build", None) is None:
        raise ValueError("--build <name> is required: the build under data/")


def _is_path(raw: str) -> bool:
    return raw.startswith("~") or "/" in raw or os.path.isabs(raw)


def _resolve_build_arg(args: argparse.Namespace) -> None:
    """Rewrite `args.build` once: a path directly under `<root>/data/` becomes the build's name."""
    raw = getattr(args, "build", None)
    if raw is None:
        return
    if raw in (".", ".."):
        raise ValueError(
            f"--build {raw!r} is not a build name: name a build directly under <root>/data"
        )
    if not _is_path(raw):
        return
    root = resolve_framework_root(getattr(args, "framework_root", None))
    resolved = Path(raw).expanduser().resolve()
    if resolved.parent != (root / "data").resolve():
        raise ValueError(
            f"--build {raw!r} is not a build directly under <root>/data ({root / 'data'})"
        )
    args.build = resolved.name


def did_you_mean_build(framework_root: Path, value: str) -> str:
    """` — did you mean --build <value>?` for a bare name that is a build and no local directory."""
    if _is_path(value) or Path(value).is_dir():
        return ""
    if (Path(framework_root) / "data" / value).is_dir():
        return f" — did you mean --build {value}?"
    return ""


# ---------------------------------------------------------------------------------------------
# The command registry
# ---------------------------------------------------------------------------------------------


class CommandGroup:
    """A top-level command with leaf subcommands of its own."""

    def __init__(
        self,
        name: str,
        parser: argparse.ArgumentParser,
        subparsers: "argparse._SubParsersAction",
        help_action: argparse.Action,
        help: str | None,
    ) -> None:
        self.name = name
        self.parser = parser
        self._subparsers = subparsers
        self._help_action = help_action
        self.help = help
        self._leaves: dict[str, argparse.ArgumentParser] = {}

    def _adopt_help(self, help: str) -> None:
        self.help = help
        self._help_action.help = help

    def command(self, name: str, *, help: str, handler: Handler) -> argparse.ArgumentParser:
        if name in self._leaves:
            raise ValueError(f"command {f'{self.name} {name}'!r} registered twice")
        parser = self._subparsers.add_parser(name, help=help)
        _add_framework_root(parser)
        parser.set_defaults(_handler=handler)
        self._leaves[name] = parser
        return parser

    def names(self) -> list[str]:
        return sorted(self._leaves)


class CommandRegistry:
    """Registers top-level commands and groups on the top-level parser's subparsers action."""

    def __init__(self, subparsers: "argparse._SubParsersAction") -> None:
        self._subparsers = subparsers
        self._commands: dict[str, argparse.ArgumentParser] = {}
        self._groups: dict[str, CommandGroup] = {}

    def command(self, name: str, *, help: str, handler: Handler) -> argparse.ArgumentParser:
        if name in self._commands or name in self._groups:
            raise ValueError(f"command {name!r} registered twice")
        parser = self._subparsers.add_parser(name, help=help)
        _add_framework_root(parser)
        parser.set_defaults(_handler=handler)
        self._commands[name] = parser
        return parser

    def group(self, name: str, *, help: str | None = None) -> CommandGroup:
        if name in self._commands:
            raise ValueError(f"command {name!r} registered twice")
        existing = self._groups.get(name)
        if existing is not None:
            if help is not None:
                if existing.help is None:
                    existing._adopt_help(help)
                elif existing.help != help:
                    raise ValueError(f"group {name!r} already has help {existing.help!r}")
            return existing
        parser = self._subparsers.add_parser(name, help=help)
        help_action = self._subparsers._choices_actions[-1]
        group = CommandGroup(
            name,
            parser,
            parser.add_subparsers(dest=f"{name}_subcommand", required=True),
            help_action,
            help,
        )
        self._groups[name] = group
        return group

    def names(self) -> list[str]:
        return sorted({*self._commands, *self._groups})


def build_parser() -> tuple[argparse.ArgumentParser, CommandRegistry]:
    """The top-level parser and an empty registry wrapping its subparsers."""
    parser = argparse.ArgumentParser(
        prog="deltactl",
        description="deltactl: the operator console for Directive Loop.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--framework-root", default=None, help=_FRAMEWORK_ROOT_HELP)
    subparsers = parser.add_subparsers(dest="command", required=True)
    return parser, CommandRegistry(subparsers)


def discover_commands(
    registry: CommandRegistry, package: types.ModuleType | None = None
) -> list[str]:
    """Import each module of the commands package in name order and call its `register`."""
    if package is None:
        package = importlib.import_module("delta_console.commands")
    discovered: list[str] = []
    for info in sorted(pkgutil.iter_modules(package.__path__), key=lambda m: m.name):
        module = importlib.import_module(f"{package.__name__}.{info.name}")
        register = getattr(module, "register", None)
        if not callable(register):
            raise TypeError(f"{package.__name__}.{info.name} has no register()")
        register(registry)
        discovered.append(info.name)
    return discovered


# ---------------------------------------------------------------------------------------------
# The top-level help's `context:` block
# ---------------------------------------------------------------------------------------------


def _wants_top_level_help(argv: list[str] | None, names: list[str]) -> bool:
    """True when `-h`/`--help` comes before any command name."""
    tokens = sys.argv[1:] if argv is None else argv
    for token in tokens:
        if token in ("-h", "--help"):
            return True
        if token in names:
            return False
    return False


def _flag_root(argv: list[str]) -> str | None:
    for index, token in enumerate(argv):
        if token == "--framework-root":
            return argv[index + 1] if index + 1 < len(argv) else None
        if token.startswith("--framework-root="):
            return token.partition("=")[2]
    return None


def _console_line() -> str:
    checkout = Path(__file__).resolve().parent.parent
    line = f"console: {checkout}"
    if (checkout / ".git").exists():
        try:
            result = subprocess.run(
                ["git", "-C", str(checkout), "rev-parse", "--short", "HEAD"],
                capture_output=True,
                text=True,
                timeout=5,
            )
        except (OSError, subprocess.SubprocessError):
            return line
        sha = result.stdout.strip()
        if result.returncode == 0 and sha:
            line += f" (git {sha})"
    return line


def _context_block(argv: list[str]) -> str:
    """The three `context:` lines, reported without raising or exiting."""
    flag = _flag_root(argv) or None
    env = os.environ.get("DELTA_FRAMEWORK_ROOT") or None
    root: Path | None = None
    if flag is None and env is None:
        root_line = (
            "framework root: not set — pass --framework-root or set $DELTA_FRAMEWORK_ROOT"
        )
    else:
        raw = flag if flag is not None else env
        source = "--framework-root" if flag is not None else "$DELTA_FRAMEWORK_ROOT"
        shown = Path(raw).resolve()
        root_line = f"framework root: {shown} (from {source})"
        if shown.is_dir():
            root = shown
        else:
            root_line += " — NOT A DIRECTORY"

    session = load_session()
    project = session.get("project")
    if project:
        thread = session.get("thread") or "none"
        target_line = f"target project: {project} (thread: {thread})"
        if root is not None and not (root / "data" / str(project)).is_dir():
            target_line += f" — not under {root}/data/"
        target_line += "  [session: .delta/session.json]"
    else:
        target_line = "target project: none — no project in .delta/session.json"

    return "\n".join(["context:", f"  {_console_line()}", f"  {root_line}", f"  {target_line}"])


# ---------------------------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------------------------


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser, registry = build_parser()
    discover_commands(registry)
    tokens = sys.argv[1:] if argv is None else argv
    if _wants_top_level_help(tokens, registry.names()):
        parser.epilog = _context_block(tokens)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run one command; the sole place an exception becomes an exit code."""
    try:
        args = parse_arguments(argv)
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
