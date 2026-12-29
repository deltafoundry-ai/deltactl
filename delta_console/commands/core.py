"""The Core commands: `init`, `plan`, `run`, `abort`, `finish`, `follow`, `gate` and `reap`."""

import argparse
import asyncio
import os

from delta_console.cli import CommandRegistry, add_build_flag, resolve_framework_root
from delta_console.follow import follow
from delta_console.gate import (
    cmd_gate_cleanup,
    cmd_gate_preflight,
    cmd_gate_run,
    cmd_gate_status,
)
from delta_console.gitflow import abort_to_main, merge_to_main, require_delta_branch
from delta_console.reap import cmd_reap
from delta_console.workflows import cmd_init, cmd_plan, cmd_run

_EFFORTS = ("low", "medium", "high", "xhigh", "max")


def _cmd_init(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    return asyncio.run(
        cmd_init(
            args.name, root, source=args.source, template=args.template, scope=args.scope
        )
    )


def _cmd_plan(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    return asyncio.run(
        cmd_plan(directives=args.directive, name=args.build, framework_root=root)
    )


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
    root = resolve_framework_root(args.framework_root)
    branch = abort_to_main(root / "data" / args.build)
    print(f"aborted {branch} — WIP pinned (if any); now on main")
    return 0


def _cmd_finish(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    project_dir = root / "data" / args.build
    branch = require_delta_branch(project_dir, "finish")
    merge_to_main(project_dir, branch)
    print(f"{branch} merged to main; the branch may be cleaned up")
    return 0


def _cmd_follow(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    return asyncio.run(
        follow(
            root / "data" / args.build,
            thread=args.thread,
            poll_s=args.poll,
            once=args.once,
            from_start=args.from_start,
        )
    )


def _python_path(value: str) -> str:
    # A gate script runs from the build root: a path is pinned to the cwd it was typed in.
    # A symlink is not resolved (a venv's python is one); a bare name is left for PATH.
    if os.sep not in value:
        return value
    return os.path.abspath(os.path.expanduser(value))


def _cmd_gate_run(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    return cmd_gate_run(
        root, args.build, args.directive, python=args.python, archive=args.archive
    )


def _cmd_gate_status(args: argparse.Namespace) -> int:
    return cmd_gate_status(resolve_framework_root(args.framework_root), args.build)


def _cmd_gate_preflight(args: argparse.Namespace) -> int:
    return cmd_gate_preflight(resolve_framework_root(args.framework_root), args.build)


def _cmd_gate_cleanup(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    return cmd_gate_cleanup(root, args.build, dry_run=args.dry_run)


def _cmd_reap(args: argparse.Namespace) -> int:
    return cmd_reap(resolve_framework_root(args.framework_root), yes=args.yes)


def _register_gate(registry: CommandRegistry) -> None:
    gate = registry.group("gate", help="operator gate runs and environment hygiene")

    run = gate.command(
        "run", help="run directive gate verification scripts", handler=_cmd_gate_run
    )
    add_build_flag(run, required=True, help="target build name")
    run.add_argument(
        "--directive", nargs="*", default=None, help="directive id(s) or stem(s) to run"
    )
    run.add_argument(
        "--python", type=_python_path, default=None, help="python interpreter for gate scripts"
    )
    run.add_argument(
        "--no-archive",
        dest="archive",
        action="store_false",
        default=True,
        # Never worded "skip": this help must show no way past the layout check (§4.8 case 17).
        help="leave subject directories in place, unarchived",
    )

    status = gate.command(
        "status", help="show gate run history and pass reports", handler=_cmd_gate_status
    )
    add_build_flag(status, required=True, help="target build name")

    preflight = gate.command(
        "preflight",
        help="audit host dependencies and container headroom",
        handler=_cmd_gate_preflight,
    )
    add_build_flag(preflight, required=True, help="target build name")

    cleanup = gate.command(
        "cleanup",
        help="tear down gate subjects, networks, and temp stubs",
        handler=_cmd_gate_cleanup,
    )
    add_build_flag(cleanup, required=True, help="target build name")
    cleanup.add_argument(
        "--dry-run", action="store_true", help="list planned teardowns without removing"
    )


def register(registry: CommandRegistry) -> None:
    init = registry.command("init", help="scaffold a target project", handler=_cmd_init)
    init.add_argument("name", type=str, help="Target project name")
    init.add_argument("--source", type=str, default=None, help="Path to source template repository")
    init.add_argument("--template", type=str, default=None, help="Name of template under scaffold/")
    init.add_argument(
        "--scope", default=None, help="comma-separated directives to build in a scoped build"
    )

    plan = registry.command("plan", help="plan directives for a build", handler=_cmd_plan)
    plan.add_argument(
        "--directive", type=str, nargs="+", required=True, help="Directive markdown paths"
    )
    add_build_flag(plan, required=True)

    run = registry.command("run", help="run the foreman on a planned build", handler=_cmd_run)
    add_build_flag(run, required=False, help="build name under data/ (default: the session's)")
    run.add_argument("--thread", type=str, default=None, help="Thread ID")
    run.add_argument("--phase1-model", type=str, default=None, help="Phase 1 model override")
    run.add_argument("--phase1-model-map", type=str, default=None, help="Path to model map JSON")
    run.add_argument("--model", type=str, default=None, help="Run-wide model override")
    run.add_argument("--effort", choices=_EFFORTS, default=None, help="Claude CLI effort level")
    run.add_argument(
        "--phase1-effort", choices=_EFFORTS, default=None, help="Claude CLI Phase 1 effort level"
    )

    abort = registry.command(
        "abort", help="leave a build's delta branch for main", handler=_cmd_abort
    )
    add_build_flag(abort, required=True)

    finish = registry.command(
        "finish", help="merge a build's delta branch into main", handler=_cmd_finish
    )
    add_build_flag(finish, required=True)

    feed = registry.command("follow", help="watch a build's live feed", handler=_cmd_follow)
    feed.add_argument("build", help="build name or path under data/")
    feed.add_argument("--thread", type=str, default=None, help="Thread ID (default: newest log)")
    feed.add_argument("--once", action="store_true", help="Print one snapshot and exit")
    feed.add_argument(
        "--from-start", action="store_true", help="Include events before the first milestone"
    )
    feed.add_argument("--poll", type=float, default=1.0, help="Seconds between polls")

    _register_gate(registry)

    reap = registry.command("reap", help="reap unused framework stacks", handler=_cmd_reap)
    reap.add_argument("--yes", action="store_true", default=False, help="remove reapable stacks")
