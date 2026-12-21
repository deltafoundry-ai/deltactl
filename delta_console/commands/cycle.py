"""Cycle's commands `next`, `session` and `harvest`, and the reporter for Core's `plan` and `run`."""

import argparse
import subprocess
import sys

from delta_console import workflows
from delta_console.cli import CommandRegistry, add_build_flag, resolve_framework_root
from delta_console.cycle import cmd_next, next_report
from delta_console.framework import SHELL_GUARD_VAR
from delta_console.harvest import cmd_harvest
from delta_console.roles import (
    persona_path,
    refuse_project,
    session_argv,
    session_banner,
    session_cwd,
    session_env,
    session_satellite,
    session_stage_prompt,
)
from delta_console.session import load_session


def _cmd_next(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    build = args.build or load_session().get("project")
    if not build:
        raise ValueError("no build — pass --build or run `deltactl plan` first")
    return cmd_next(root, build)


def _cmd_session(args: argparse.Namespace) -> int:
    """Start one role's interactive `claude`; `main` has already resolved `--build` to a name."""
    root = resolve_framework_root(args.framework_root)
    # Every refusal comes before the banner and the session.
    satellite = session_satellite(root, args.role, build=args.build, project=args.project)
    refuse_project(args.role, args.project)
    cwd = session_cwd(root, args.role, build=args.build, satellite=satellite)
    argv = session_argv(root, args.role, model=args.model, satellite=satellite, build=args.build)
    prompt = session_stage_prompt(
        root, args.role, plan=args.plan, build=args.build, ad_hoc=args.ad_hoc
    )
    if prompt is not None:
        argv.append(prompt)

    flagged = args.build is not None or args.project is not None
    for line in session_banner(args.role, cwd, satellite, flagged=flagged):
        print(line, file=sys.stderr)
    env = session_env(args.role)
    persona = persona_path(root, args.role, satellite=satellite, build=args.build)
    guard = "off" if env.get(SHELL_GUARD_VAR) == "off" else "on"
    print(
        f"session {args.role}: persona {persona}; cwd {cwd}; shell guard {guard}",
        file=sys.stderr,
        flush=True,
    )
    return subprocess.run(argv, cwd=cwd, env=env).returncode


def _cmd_harvest(args: argparse.Namespace) -> int:
    return cmd_harvest(resolve_framework_root(args.framework_root), args)


def register(registry: CommandRegistry) -> None:
    parser = registry.command("next", help="the cycle of one build", handler=_cmd_next)
    add_build_flag(parser)
    workflows.NEXT_REPORT = next_report

    session = registry.command(
        "session", help="start an interactive Claude session in one role", handler=_cmd_session
    )
    session.add_argument("role", help="architect, reviewer, integration, coding, or a checkout's own")
    session.add_argument(
        "--project", default=None, help="a satellite checkout's path (architect or a checkout's role)"
    )
    stage = session.add_mutually_exclusive_group()
    stage.add_argument("--plan", default=None, help="the Mode-1 review of this build's plan")
    stage.add_argument("--build", default=None, help="build name under data/")
    session.add_argument("--ad-hoc", action="store_true", help="start no stage")
    session.add_argument("--model", default=None, help="the model claude runs")

    p_harvest = registry.command(
        "harvest", help="harvest retrospective declarations ($0)", handler=_cmd_harvest
    )
    add_build_flag(p_harvest)
    p_harvest.add_argument("-p", dest="retired_project", help=argparse.SUPPRESS)
    p_harvest.add_argument("--retrospective", type=str, default=None, help="a RETROSPECTIVE.md path")
    p_harvest.add_argument("--out", type=str, default=None, help="the report's path")
    p_harvest.add_argument("--backlog", type=str, default=None, help="the backlog's path")
    p_harvest.add_argument("--no-backlog", action="store_true", help="write the report only")
