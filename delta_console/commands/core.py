"""Core commands: `init`, `plan`, `run`, `abort`, `finish` and `follow`."""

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
    root = resolve_framework_root(args.framework_root)
    branch = abort_to_main(root / "data" / args.build)
    print(f"aborted {branch} — WIP pinned (if any); now on main")
    return 0


def _cmd_finish(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    project_dir = root / "data" / args.build
    branch = require_delta_branch(project_dir, "finish")
    merge_to_main(project_dir, branch)
    print(f"{branch} merged to main; branch may now be deleted")
    return 0


def _cmd_follow(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    project_dir = root / "data" / args.build
    return asyncio.run(
        follow(
            project_dir,
            thread=args.thread,
            poll_s=args.poll,
            once=args.once,
            from_start=args.from_start,
        )
    )


def _cmd_gate_run(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    python = args.python
    if python is not None and (os.sep in python or python.startswith("~")):
        python = os.path.abspath(os.path.expanduser(python))
    return cmd_gate_run(root, args.build, args.directives, python=python, archive=args.archive)


def _cmd_gate_status(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    return cmd_gate_status(root, args.build)


def _cmd_gate_preflight(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    return cmd_gate_preflight(root, args.build)


def _cmd_gate_cleanup(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    return cmd_gate_cleanup(root, args.build, dry_run=args.dry_run)


def _cmd_reap(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    return cmd_reap(framework_root=root, yes=args.yes)


def register(registry: CommandRegistry) -> None:
    init = registry.command("init", help="create a new build under data/", handler=_cmd_init)
    init.add_argument("name", help="build name")
    init.add_argument(
        "--source",
        type=str,
        default=None,
        help="source repository for blueprints and scaffold",
    )
    init.add_argument("--template", type=str, default=None, help="scaffold template name")
    init.add_argument(
        "--scope",
        type=str,
        default=None,
        help="build only the named directives, carrying the rest from --source",
    )

    plan = registry.command("plan", help="plan a directive into a build", handler=_cmd_plan)
    add_build_flag(plan, required=True)
    plan.add_argument(
        "--directive", nargs="+", required=True, type=str, help="path(s) to directive markdown"
    )

    run = registry.command("run", help="run a build's milestones", handler=_cmd_run)
    add_build_flag(run, required=False, help="the target build name")
    run.add_argument("--thread", type=str, default=None, help="session thread uuid")
    run.add_argument(
        "--phase1-model", type=str, default=None, help="override model for phase 1"
    )
    run.add_argument(
        "--phase1-model-map", type=str, default=None, help="path to phase 1 model map JSON"
    )
    run.add_argument("--model", type=str, default=None, help="run-wide model")
    run.add_argument(
        "--effort", choices=_EFFORTS, default=None, help="run-wide reasoning effort"
    )
    run.add_argument(
        "--phase1-effort", choices=_EFFORTS, default=None, help="phase 1 reasoning effort"
    )

    abort = registry.command(
        "abort", help="pin a delta branch's work and return to main", handler=_cmd_abort
    )
    add_build_flag(abort, required=True, help="the target build name")

    finish = registry.command(
        "finish", help="merge a delta branch into main", handler=_cmd_finish
    )
    add_build_flag(finish, required=True, help="the target build name")

    follow_cmd = registry.command(
        "follow", help="live read-only feed of a build's events", handler=_cmd_follow
    )
    follow_cmd.add_argument("build", help="build name under data/")
    follow_cmd.add_argument("--thread", type=str, default=None, help="thread uuid")
    follow_cmd.add_argument("--once", action="store_true", default=False, help="one snapshot")
    follow_cmd.add_argument(
        "--from-start", action="store_true", default=False, help="include pre-start history"
    )
    follow_cmd.add_argument("--poll", type=float, default=1.0, help="poll interval in seconds")

    gate = registry.group("gate", help="operator gate commands for target builds")

    gate_run = gate.command(
        "run", help="run gate verification scripts", handler=_cmd_gate_run
    )
    add_build_flag(gate_run, required=True, help="target build name")
    gate_run.add_argument(
        "--directive",
        dest="directives",
        nargs="*",
        default=None,
        help="gate script directive IDs",
    )
    gate_run.add_argument(
        "--python", dest="python", default=None, help="python interpreter to run scripts"
    )
    gate_run.add_argument(
        "--no-archive",
        dest="archive",
        action="store_false",
        default=True,
        help="do not archive data/ before runs",
    )

    gate_status = gate.command(
        "status",
        help="show gate run history and report status",
        handler=_cmd_gate_status,
    )
    add_build_flag(gate_status, required=True, help="target build name")

    gate_preflight = gate.command(
        "preflight", help="verify host readiness before gate runs", handler=_cmd_gate_preflight
    )
    add_build_flag(gate_preflight, required=True, help="target build name")

    gate_cleanup = gate.command(
        "cleanup", help="clean host resources left by gate runs", handler=_cmd_gate_cleanup
    )
    add_build_flag(gate_cleanup, required=True, help="target build name")
    gate_cleanup.add_argument(
        "--dry-run",
        dest="dry_run",
        action="store_true",
        default=False,
        help="show planned removals without acting",
    )

    reap = registry.command("reap", help="Reap unused framework Docker stacks.", handler=_cmd_reap)
    reap.add_argument(
        "--yes",
        action="store_true",
        default=False,
        help="Remove unused framework stacks without confirmation.",
    )
