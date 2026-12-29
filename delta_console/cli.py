"""The `deltactl` command line: the parser, the command registry and the one error boundary.

The commands themselves live in `delta_console.commands`, one `register(registry)` per module.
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

from delta_console.framework import SHELL_GUARD_VAR, FrameworkUnavailable
from delta_console.session import load_session

_ROOT_VAR = "DELTA_FRAMEWORK_ROOT"
_ROOT_HELP = "the Directive Loop root (default: $DELTA_FRAMEWORK_ROOT)"


def _add_framework_root(parser: argparse.ArgumentParser) -> None:
    # SUPPRESS: a leaf that was not given the flag must not overwrite the top-level value.
    parser.add_argument("--framework-root", default=argparse.SUPPRESS, help=_ROOT_HELP)


def _add_leaf(
    subparsers: argparse._SubParsersAction,
    name: str,
    help: str,
    handler: Callable[[argparse.Namespace], int],
) -> argparse.ArgumentParser:
    parser = subparsers.add_parser(name, help=help)
    _add_framework_root(parser)
    parser.set_defaults(_handler=handler)
    return parser


class CommandGroup:
    """One top-level command that only holds subcommands."""

    def __init__(self, name: str, subparsers: argparse._SubParsersAction, help: str | None):
        self.name = name
        self.help = help
        self._subparsers = subparsers
        self._names: set[str] = set()

    def command(
        self, name: str, *, help: str, handler: Callable[[argparse.Namespace], int]
    ) -> argparse.ArgumentParser:
        if name in self._names:
            path = f"{self.name} {name}"
            raise ValueError(f"command {path!r} registered twice")
        parser = _add_leaf(self._subparsers, name, help, handler)
        self._names.add(name)
        return parser

    def names(self) -> list[str]:
        return sorted(self._names)


class CommandRegistry:
    """The top-level commands and groups of one parser."""

    def __init__(self, subparsers: argparse._SubParsersAction):
        self._subparsers = subparsers
        self._commands: set[str] = set()
        self._groups: dict[str, CommandGroup] = {}

    def command(
        self, name: str, *, help: str, handler: Callable[[argparse.Namespace], int]
    ) -> argparse.ArgumentParser:
        if name in self._commands or name in self._groups:
            raise ValueError(f"command {name!r} registered twice")
        parser = _add_leaf(self._subparsers, name, help, handler)
        self._commands.add(name)
        return parser

    def group(self, name: str, *, help: str | None = None) -> CommandGroup:
        if name in self._commands:
            raise ValueError(f"command {name!r} registered twice")
        group = self._groups.get(name)
        if group is None:
            # help=None still makes argparse keep a help entry, which a later caller can fill.
            parser = self._subparsers.add_parser(name, help=help)
            leaves = parser.add_subparsers(dest=f"{name}_subcommand", required=True)
            group = self._groups[name] = CommandGroup(name, leaves, help)
        elif help is not None:
            if group.help is None:
                entry = next(a for a in self._subparsers._choices_actions if a.dest == name)
                entry.help = group.help = help
            elif help != group.help:
                raise ValueError(f"group {name!r} already has help {group.help!r}")
        return group

    def names(self) -> list[str]:
        return sorted([*self._commands, *self._groups])


def discover_commands(
    registry: CommandRegistry, package: types.ModuleType | None = None
) -> list[str]:
    """Register every module of the command package, in name order; return those names."""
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


def resolve_framework_root(arg: str | None) -> Path:
    """The absolute framework root from the flag or the environment; exits 2 without one."""
    raw = arg or os.environ.get(_ROOT_VAR)
    if not raw:
        print(f"error: no framework root: pass --framework-root or set ${_ROOT_VAR}", file=sys.stderr)
        raise SystemExit(2)
    if not Path(raw).is_dir():
        print(f"error: framework root is not a directory: {raw}", file=sys.stderr)
        raise SystemExit(2)
    return Path(raw).resolve()


def add_build_flag(
    parser: argparse.ArgumentParser, *, required: bool = False, help: str = "build name under data/"
) -> None:
    """Give a command its `--build <name>`; `main` enforces `required`, not argparse."""
    parser.add_argument("--build", default=None, help=f"{help} (required)" if required else help)
    parser.add_argument("--project", dest="retired_project", default=None, help=argparse.SUPPRESS)
    parser.set_defaults(build_required=required)


def did_you_mean_build(framework_root: Path, value: str) -> str:
    """The hint for a build name given where a path was expected, or ""."""
    if not value or "/" in value or value.startswith("~") or Path(value).is_dir():
        return ""
    if not (Path(framework_root) / "data" / value).is_dir():
        return ""
    return f" — did you mean --build {value}?"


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
    """Rewrite `args.build`, when given as a path to a build, to the build's name."""
    value = getattr(args, "build", None)
    if value is None:
        return
    if value == "" and not getattr(args, "build_required", True):
        args.build = None  # an empty flag counts as omitted wherever it may be omitted
        return
    refusal = "--build takes a build name, or a path directly under <root>/data"
    # Refused before anything is resolved, so no framework root is needed to say so.
    # "" is the cwd to pathlib, and `data/""` is data/ itself: refused with the dot forms.
    if value in ("", ".", ".."):
        raise ValueError(f"{refusal}: got {value!r}")
    if not (os.path.isabs(value) or "/" in value or value.startswith("~")):
        return
    data = resolve_framework_root(args.framework_root) / "data"
    path = Path(os.path.expanduser(value)).resolve()
    if path.parent != data.resolve():
        raise ValueError(f"{refusal}: {value!r} is not directly under {data}")
    args.build = path.name


def _wants_top_level_help(argv: list[str] | None, names: list[str]) -> bool:
    for token in sys.argv[1:] if argv is None else argv:
        if token in ("-h", "--help"):
            return True
        if token in names:
            return False
    return False


def _top_level_root_flag(argv: list[str] | None, names: list[str]) -> str | None:
    """The `--framework-root` given ahead of any command, read before argparse runs."""
    value = None
    tokens = iter(sys.argv[1:] if argv is None else argv)
    for token in tokens:
        if token in names:
            break
        flag, equals, rest = token.partition("=")
        if len(flag) > 2 and "--framework-root".startswith(flag):  # argparse takes a prefix too
            value = rest if equals else next(tokens, None)
    return value


def _git_suffix(checkout: Path) -> str:
    # Only a repository of its own: an enclosing one's sha would not be the console's.
    if not (checkout / ".git").exists():
        return ""
    try:
        result = subprocess.run(
            ["git", "-C", str(checkout), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return f" (git {result.stdout.strip()})" if result.returncode == 0 else ""


def _context_block(argv: list[str] | None, names: list[str]) -> str:
    """The `context:` epilog of the top-level help. It reports a bad state and never exits."""
    checkout = Path(__file__).resolve().parent.parent

    flag = _top_level_root_flag(argv, names)
    raw = flag or os.environ.get(_ROOT_VAR)
    root = Path(raw).resolve() if raw else None
    if root is None:
        root_text = f"not set — pass --framework-root or set ${_ROOT_VAR}"
    else:
        source = "--framework-root" if flag else f"${_ROOT_VAR}"
        root_text = f"{root} (from {source})"
        if not root.is_dir():
            root_text += " — NOT A DIRECTORY"

    session = load_session()
    project = session["project"]
    if not project:
        target = "none — no project in .delta/session.json"
    else:
        target = f"{project} (thread: {session['thread'] or 'none'})"
        if root is not None and not (root / "data" / str(project)).is_dir():
            target += f" — not under {root}/data/"
        target += "  [session: .delta/session.json]"

    return "\n".join(
        [
            "context:",
            f"  console: {checkout}{_git_suffix(checkout)}",
            f"  framework root: {root_text}",
            f"  target project: {target}",
        ]
    )


def build_parser() -> tuple[argparse.ArgumentParser, CommandRegistry]:
    """The top-level parser and its still empty registry."""
    parser = argparse.ArgumentParser(
        prog="deltactl",
        description="deltactl: the operator console for Directive Loop.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--framework-root", default=None, help=_ROOT_HELP)
    registry = CommandRegistry(parser.add_subparsers(dest="command", required=True))
    return parser, registry


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser, registry = build_parser()
    discover_commands(registry)
    names = registry.names()
    if _wants_top_level_help(argv, names):
        parser.epilog = _context_block(argv, names)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run one command. The sole place an exception becomes an `error:` line and an exit code."""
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
