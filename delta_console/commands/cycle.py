"""The `next`, `session` and `harvest` commands: the cycle of one build, the role sessions it
points to, and the harvest of its retrospective."""

import argparse
import subprocess
import sys
from pathlib import Path

from delta_console import workflows
from delta_console.build_records import satellite_root
from delta_console.cli import CommandRegistry, add_build_flag, resolve_framework_root
from delta_console.cycle import cmd_next, next_report
from delta_console.framework import SHELL_GUARD_VAR
from delta_console.roles import (
    persona_path,
    refuse_project,
    reviewed_satellite,
    session_argv,
    session_banner,
    session_cwd,
    session_env,
    session_satellite,
    session_stage_prompt,
)
from delta_console.harvest import append_backlog, harvest_retrospective, render_report
from delta_console.session import load_session


def _cmd_next(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    build = args.build or load_session().get("project")
    if not build:
        raise ValueError("no build — pass --build or run `deltactl plan` first")
    return cmd_next(root, build)


def _cmd_session(args: argparse.Namespace) -> int:
    framework_root = resolve_framework_root(args.framework_root)
    role = args.role
    build = args.build
    satellite = session_satellite(framework_root, role, build=build, project=args.project)
    refuse_project(role, args.project)
    cwd = session_cwd(framework_root, role, build=build, satellite=satellite)
    reviewed = reviewed_satellite(framework_root, role, plan=args.plan, build=build)
    argv = session_argv(
        framework_root,
        role,
        model=args.model,
        satellite=satellite,
        build=build,
        reviewed=reviewed,
    )
    stage_prompt = session_stage_prompt(
        framework_root, role, plan=args.plan, build=build, ad_hoc=args.ad_hoc
    )
    if stage_prompt is not None:
        argv.append(stage_prompt)

    # Every check, path and prompt is settled: a refused session printed nothing above.
    env = session_env(role)
    for line in session_banner(role, cwd, satellite, flagged=bool(build or args.project)):
        print(line, file=sys.stderr)
    persona = persona_path(framework_root, role, satellite=satellite, build=build)
    guard = "shell guard off" if env.get(SHELL_GUARD_VAR) == "off" else "shell guard on"
    echo = f"session {role}: persona {persona}; cwd {cwd}; {guard}"
    if reviewed is not None:
        echo += f"; added {reviewed} (writes its .ai/reports/)"
    print(echo, file=sys.stderr)
    return subprocess.run(argv, cwd=cwd, env=env).returncode


def _cmd_harvest(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    if not args.build and not args.retrospective:
        raise ValueError("harvest needs --build or --retrospective")
    if args.retrospective:
        retrospective = Path(args.retrospective).resolve()
        build = args.build or retrospective.parent.parent.name
    else:
        build = args.build
        retrospective = root / "data" / build / ".ai" / "RETROSPECTIVE.md"
    if not retrospective.is_file():
        raise FileNotFoundError(f"no retrospective at {retrospective}")

    satellite = satellite_root(root / "data" / build)
    records = satellite if satellite is not None else root
    report_path = (
        Path(args.out) if args.out else records / ".ai" / "reports" / f"DECLARATIONS_{build}.md"
    )
    backlog_path = (
        Path(args.backlog) if args.backlog else records / ".ai" / "DECLARATION_BACKLOG.md"
    )

    items = harvest_retrospective(retrospective.read_text(encoding="utf-8"), build)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(render_report(items, build, str(retrospective)), encoding="utf-8")
    added = None if args.no_backlog else append_backlog(backlog_path, items)

    declarations = sum(1 for item in items if item.kind == "declaration")
    futures = sum(1 for item in items if item.kind == "future")
    reviews = sum(1 for item in items if item.kind == "review")
    named = sum(1 for item in items if item.parent_refs)
    print(
        f"harvested {len(items)} item(s) from {retrospective}: {declarations} declaration(s), "
        f"{futures} future-improvement(s), {reviews} operator-review request(s); "
        f"{named} name a parent symbol"
    )
    print(f"report: {report_path}")
    if added is not None:
        print(f"backlog: {backlog_path} (+{added} new row(s))")
    return 0


def register(registry: CommandRegistry) -> None:
    parser = registry.command("next", help="the cycle of one build ($0)", handler=_cmd_next)
    add_build_flag(parser, required=False)
    workflows.NEXT_REPORT = next_report

    parser = registry.command(
        "session",
        help="start a Claude role's interactive session ($0 of its own)",
        handler=_cmd_session,
    )
    parser.add_argument("role", type=str, help="architect, reviewer, integration, coding, or a "
                        "checkout's own role (with --project)")
    parser.add_argument(
        "--project",
        type=str,
        default=None,
        help="a checkout's path: the architect's satellite, or an open role's checkout",
    )
    stage = parser.add_mutually_exclusive_group()
    stage.add_argument("--plan", type=str, default=None, help="the build whose plan to review")
    stage.add_argument("--build", type=str, default=None, help="the build the session works on")
    parser.add_argument("--ad-hoc", action="store_true", help="start with no stage prompt")
    parser.add_argument("--model", type=str, default=None, help="the Claude model")

    parser = registry.command(
        "harvest",
        help="harvest retrospective declarations into a report and backlog ($0)",
        handler=_cmd_harvest,
    )
    add_build_flag(parser)
    parser.add_argument("-p", dest="retired_project", help=argparse.SUPPRESS)
    parser.add_argument("--retrospective", type=str, default=None, help="a retrospective file")
    parser.add_argument("--out", type=str, default=None, help="the declaration report's path")
    parser.add_argument("--backlog", type=str, default=None, help="the backlog file's path")
    parser.add_argument(
        "--no-backlog", action="store_true", help="write the report only, no backlog"
    )
