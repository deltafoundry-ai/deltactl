"""The workflow commands `init`, `plan` and `run`, registered with the command registry."""

import argparse
import asyncio
import os

from delta_console.cli import CommandRegistry, add_build_flag, resolve_framework_root
from delta_console.follow import follow
from delta_console.gate import cmd_gate_cleanup, cmd_gate_preflight, cmd_gate_run, cmd_gate_status
from delta_console.gitflow import abort_to_main, merge_to_main, require_delta_branch
from delta_console.reap import cmd_reap
from delta_console.workflows import cmd_init, cmd_plan, cmd_run

_EFFORTS = ("low", "medium", "high", "xhigh", "max")


def _cmd_init(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    return asyncio.run(
        cmd_init(args.name, root, source=args.source, template=args.template, scope=args.scope)
    )


def _cmd_plan(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    return asyncio.run(cmd_plan(args.directive, args.build, root))


def _cmd_run(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    return asyncio.run(
        cmd_run(
            args.build,
            args.thread,
            root,
            phase1_model=args.phase1_model,
            phase1_model_map=args.phase1_model_map,
            model=args.model,
            effort=args.effort,
            phase1_effort=args.phase1_effort,
        )
    )


def _cmd_abort(args: argparse.Namespace) -> int:
    project_dir = resolve_framework_root(args.framework_root) / "data" / args.build
    branch = abort_to_main(project_dir)
    print(f"aborted {branch} — WIP pinned (if any); now on main")
    return 0


def _cmd_finish(args: argparse.Namespace) -> int:
    project_dir = resolve_framework_root(args.framework_root) / "data" / args.build
    branch = require_delta_branch(project_dir, "finish")
    merge_to_main(project_dir, branch)
    print(f"{branch} merged to main: it may be cleaned up with `git branch -d {branch}`")
    return 0


def _cmd_follow(args: argparse.Namespace) -> int:
    project_dir = resolve_framework_root(args.framework_root) / "data" / args.build
    return asyncio.run(
        follow(
            project_dir,
            thread=args.thread,
            poll_s=args.poll,
            once=args.once,
            from_start=args.from_start,
        )
    )


def _python_path(value: str) -> str:
    """A `--python` holding a separator is made absolute against the cwd (the link itself is kept)."""
    if "/" in value or value.startswith("~"):
        return os.path.abspath(os.path.expanduser(value))
    return value


def _cmd_gate_run(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    return cmd_gate_run(
        root, args.build, directives=args.directive, python=args.python, archive=args.archive
    )


def _cmd_gate_status(args: argparse.Namespace) -> int:
    return cmd_gate_status(resolve_framework_root(args.framework_root), args.build)


def _cmd_gate_preflight(args: argparse.Namespace) -> int:
    return cmd_gate_preflight(resolve_framework_root(args.framework_root), args.build)


def _cmd_gate_cleanup(args: argparse.Namespace) -> int:
    return cmd_gate_cleanup(
        resolve_framework_root(args.framework_root), args.build, dry_run=args.dry_run
    )


def _cmd_reap(args: argparse.Namespace) -> int:
    framework_root = resolve_framework_root(args.framework_root)
    return cmd_reap(framework_root, yes=args.yes)


def register(registry: CommandRegistry) -> None:
    init = registry.command("init", help="create a target build under data/", handler=_cmd_init)
    init.add_argument("name", type=str, help="the new build's name")
    init.add_argument("--source", type=str, default=None, help="a source tree to build from")
    init.add_argument("--template", type=str, default=None, help="a template under <source>/scaffold/")
    init.add_argument(
        "--scope",
        type=str,
        default=None,
        help="Directives to rebuild in a scoped build (comma-separated)",
    )

    plan = registry.command("plan", help="plan a build from a directive", handler=_cmd_plan)
    plan.add_argument(
        "--directive", type=str, nargs="+", required=True, help="the directive(s) to plan, in order"
    )
    add_build_flag(plan, required=True)

    run = registry.command("run", help="run a build's foreman", handler=_cmd_run)
    add_build_flag(run, required=False, help="Target build name")
    run.add_argument("--thread", type=str, default=None, help="the planning thread (default: session)")
    run.add_argument("--phase1-model", type=str, default=None, help="model for Phase 1")
    run.add_argument("--phase1-model-map", type=str, default=None, help="per-milestone Phase 1 model map")
    run.add_argument("--model", type=str, default=None, help="the foreman's model")
    run.add_argument("--effort", choices=_EFFORTS, default=None, help="the foreman's effort level")
    run.add_argument("--phase1-effort", choices=_EFFORTS, default=None, help="Phase 1 effort level")

    abort = registry.command(
        "abort", help="return a delta branch's build to main, pinning its work", handler=_cmd_abort
    )
    add_build_flag(abort, required=True, help="Target build name")

    finish = registry.command(
        "finish", help="merge a build's delta branch into main", handler=_cmd_finish
    )
    add_build_flag(finish, required=True, help="Target build name")

    follow_parser = registry.command("follow", help="follow live build feed", handler=_cmd_follow)
    follow_parser.add_argument("build", help="build name under data/")
    follow_parser.add_argument("--thread", type=str, default=None, help="the planning thread's UUID")
    follow_parser.add_argument("--once", action="store_true", help="render a single snapshot")
    follow_parser.add_argument(
        "--from-start", action="store_true", help="include events before the first milestone start"
    )
    follow_parser.add_argument("--poll", type=float, default=1.0, help="polling interval in seconds")

    gate = registry.group("gate", help="run and check a build's operator gates")
    gate_run = gate.command("run", help="run a build's gate scripts", handler=_cmd_gate_run)
    add_build_flag(gate_run, required=True, help="Target build name")
    gate_run.add_argument(
        "--directive", nargs="*", default=None, help="the directive id(s) to run (default: all)"
    )
    gate_run.add_argument("--python", type=_python_path, default=None, help="the interpreter for the scripts")
    gate_run.add_argument(
        "--no-archive",
        action="store_false",
        dest="archive",
        help="leave the build's data/ subjects in place",
    )

    gate_status = gate.command("status", help="show each gate's runs and report", handler=_cmd_gate_status)
    add_build_flag(gate_status, required=True, help="Target build name")

    gate_preflight = gate.command(
        "preflight", help="check the host before a gate run", handler=_cmd_gate_preflight
    )
    add_build_flag(gate_preflight, required=True, help="Target build name")

    gate_cleanup = gate.command(
        "cleanup", help="remove a build's orphaned gate resources", handler=_cmd_gate_cleanup
    )
    add_build_flag(gate_cleanup, required=True, help="Target build name")
    gate_cleanup.add_argument(
        "--dry-run", action="store_true", help="list what would be removed; remove nothing"
    )

    reap = registry.command(
        "reap", help="remove dangling framework Docker stacks", handler=_cmd_reap
    )
    reap.add_argument("--yes", action="store_true", help="confirm: remove the stacks listed as [reap]")
