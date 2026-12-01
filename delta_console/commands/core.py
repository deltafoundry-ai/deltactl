"""DeltaConsoleCore's commands: each leaf's parser and its `_cmd_*` dispatcher.

A dispatcher resolves the framework root once and hands it to its async handler through
`asyncio.run`. The registry gives every leaf `--framework-root`; no leaf declares it here.
"""

from __future__ import annotations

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

_EFFORT_CHOICES = ("low", "medium", "high", "xhigh", "max")


# --------------------------------------------------------------------------------------------
# Dispatchers
# --------------------------------------------------------------------------------------------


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


def _cmd_follow(args: argparse.Namespace) -> int:
    framework_root = resolve_framework_root(args.framework_root)
    project_dir = framework_root / "data" / args.build
    return asyncio.run(
        follow(
            project_dir,
            thread=args.thread,
            poll_s=args.poll,
            once=args.once,
            from_start=args.from_start,
        )
    )


def _cmd_abort(args: argparse.Namespace) -> int:
    framework_root = resolve_framework_root(args.framework_root)
    project_dir = framework_root / "data" / args.build
    branch = abort_to_main(project_dir)
    print(f"aborted {branch} — WIP pinned (if any); now on main", flush=True)
    return 0


def _cmd_finish(args: argparse.Namespace) -> int:
    framework_root = resolve_framework_root(args.framework_root)
    project_dir = framework_root / "data" / args.build
    branch = require_delta_branch(project_dir, "finish")
    merge_to_main(project_dir, branch)
    print(
        f"merged {branch} to main; the branch is kept and may be cleaned up: "
        f"git -C {project_dir} branch -d {branch}",
        flush=True,
    )
    return 0


def _python_arg(value: str) -> str:
    """A `--python` holding a separator, made absolute against the cwd (its symlink kept)."""
    if os.sep in value or "/" in value:
        return os.path.abspath(os.path.expanduser(value))
    return value


def _cmd_gate_run(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    return cmd_gate_run(
        root, args.build, args.directive, python=args.python, archive=args.archive
    )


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
    framework_root = resolve_framework_root(args.framework_root)
    return cmd_reap(framework_root, yes=args.yes)


# --------------------------------------------------------------------------------------------
# Registration
# --------------------------------------------------------------------------------------------


def register(registry: CommandRegistry) -> None:
    init = registry.command(
        "init", help="scaffold a build under data/ and install its host environment", handler=_cmd_init
    )
    init.add_argument("name", type=str, help="the build's name under data/")
    init.add_argument("--source", default=None, help="the checkout whose scaffold/ templates init uses")
    init.add_argument("--template", default=None, help="the template under the source's scaffold/")
    init.add_argument(
        "--scope", default=None, help="Directives to build; carry remaining from source checkout"
    )

    plan = registry.command(
        "plan", help="plan a directive into a build's milestones", handler=_cmd_plan
    )
    plan.add_argument(
        "--directive", nargs="+", required=True, type=str, help="the directive(s) to plan, in order"
    )
    add_build_flag(plan, required=True)

    run = registry.command("run", help="run the foreman over a planned build", handler=_cmd_run)
    add_build_flag(run, required=False, help="Build name")
    run.add_argument("--thread", default=None, help="the plan's thread (default: the session's)")
    run.add_argument("--phase1-model", default=None, help="Phase-1 model, passed to the foreman")
    run.add_argument(
        "--phase1-model-map", default=None, help="Phase-1 model map file, passed to the foreman"
    )
    run.add_argument("--model", default=None, help="run-wide model, passed to the foreman")
    run.add_argument(
        "--effort", choices=_EFFORT_CHOICES, default=None, help="run-wide effort, passed to the foreman"
    )
    run.add_argument(
        "--phase1-effort",
        choices=_EFFORT_CHOICES,
        default=None,
        help="Phase-1 effort, passed to the foreman",
    )

    abort = registry.command(
        "abort",
        help="pin a delta branch's uncommitted work as a WIP commit and return to main ($0)",
        handler=_cmd_abort,
    )
    add_build_flag(abort, required=True, help="Build name")

    finish = registry.command(
        "finish", help="merge a build's delta branch into main ($0)", handler=_cmd_finish
    )
    add_build_flag(finish, required=True, help="Build name")

    follow_parser = registry.command(
        "follow", help="a $0, read-only live feed of a build's milestones", handler=_cmd_follow
    )
    follow_parser.add_argument("build", type=str, help="the build's name under data/")
    follow_parser.add_argument(
        "--thread", default=None, help="the lifecycle log's thread (default: the newest log)"
    )
    follow_parser.add_argument("--once", action="store_true", help="render one snapshot and exit")
    follow_parser.add_argument(
        "--from-start",
        action="store_true",
        help="include events before the first milestone start",
    )
    follow_parser.add_argument(
        "--poll", type=float, default=1.0, help="seconds between polls (default: 1.0)"
    )

    gate = registry.group("gate", help="operator gate runs: run, status, preflight, cleanup")
    gate_run = gate.command(
        "run", help="run a build's gate scripts under the run lock", handler=_cmd_gate_run
    )
    add_build_flag(gate_run, required=True)
    gate_run.add_argument(
        "--directive", nargs="*", default=None, metavar="ID", help="the directive ids to run"
    )
    gate_run.add_argument(
        "--python", type=_python_arg, default=None, metavar="PY",
        help="the interpreter the scripts run under (default: this console's)",
    )
    gate_run.add_argument(
        "--no-archive", action="store_false", dest="archive",
        help="leave the build's subjects in data/ between scripts",
    )

    gate_status = gate.command(
        "status", help="each gate script's runs, last outcome and report", handler=_cmd_gate_status
    )
    add_build_flag(gate_status, required=True)

    gate_preflight = gate.command(
        "preflight", help="name what the host lacks for a gate run; change nothing",
        handler=_cmd_gate_preflight,
    )
    add_build_flag(gate_preflight, required=True)

    gate_cleanup = gate.command(
        "cleanup", help="remove what gate runs left behind and commit a record",
        handler=_cmd_gate_cleanup,
    )
    add_build_flag(gate_cleanup, required=True)
    gate_cleanup.add_argument(
        "--dry-run", action="store_true", help="print what would be removed; remove nothing"
    )

    reap = registry.command(
        "reap", help="Reap leftover framework Docker stacks", handler=_cmd_reap
    )
    reap.add_argument(
        "--yes", action="store_true", help="Confirm removal of reapable stacks"
    )
