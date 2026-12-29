"""`deltactl next`: where a build stands and whose move it is. It never writes or bills.

`deltactl session <role>`: the interactive Claude session of one role.

`deltactl harvest`: the declarations of a build's retrospective, to a report and the backlog. It
never writes into the build and never bills.
"""

import argparse
import subprocess
import sys
from pathlib import Path

from delta_console import cycle, harvest, workflows
from delta_console.build_records import satellite_root
from delta_console.cli import CommandRegistry, add_build_flag, resolve_framework_root
from delta_console.roles import (
    PARENT_ROLES,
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
from delta_console.session import load_session


def _cmd_next(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    build = args.build or load_session().get("project")
    if not build:
        raise ValueError("no build — pass --build or run `deltactl plan` first")
    return cycle.cmd_next(root, build, copy=args.copy, command_only=args.command_only)


def _cmd_session(args: argparse.Namespace) -> int:
    # Everything that can refuse runs first: a refused session prints no banner.
    root = resolve_framework_root(args.framework_root)
    satellite = session_satellite(root, args.role, build=args.build, project=args.project)
    refuse_project(args.role, args.project)
    cwd = session_cwd(root, args.role, build=args.build, satellite=satellite)
    reviewed = reviewed_satellite(root, args.role, plan=args.plan, build=args.build)
    prompt = session_stage_prompt(
        root, args.role, plan=args.plan, build=args.build, ad_hoc=args.ad_hoc
    )
    argv = session_argv(
        root,
        args.role,
        model=args.model,
        satellite=satellite,
        build=args.build,
        reviewed=reviewed,
    )
    if prompt is not None:
        argv.append(prompt)

    flagged = bool(args.build or args.project)
    for line in session_banner(args.role, cwd, satellite, flagged=flagged):
        print(line, file=sys.stderr)
    persona = persona_path(root, args.role, satellite=satellite, build=args.build)
    guard = "shell guard off" if args.role in PARENT_ROLES else "shell guard on"
    reach = f"; added {reviewed} (writes its .ai/reports/)" if reviewed else ""
    print(
        f"session {args.role}: persona {persona}; cwd {cwd}; {guard}{reach}",
        file=sys.stderr,
        flush=True,
    )
    return subprocess.run(argv, cwd=cwd, env=session_env(args.role)).returncode


def _cmd_harvest(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    if not args.build and args.retrospective is None:
        raise ValueError("harvest needs --build or --retrospective")
    if args.retrospective is not None:
        source = Path(args.retrospective)
        build = args.build or source.resolve().parent.parent.name
    else:
        build = args.build
        source = root / "data" / build / ".ai" / "RETROSPECTIVE.md"
    if not source.is_file():
        raise FileNotFoundError(f"no retrospective at {source}")

    project = root / "data" / build
    records = satellite_root(project) or root
    report = Path(args.out) if args.out else records / ".ai" / "reports" / f"DECLARATIONS_{build}.md"
    backlog = Path(args.backlog) if args.backlog else records / ".ai" / "DECLARATION_BACKLOG.md"
    # Both paths are checked before either is written.
    for path in [report] if args.no_backlog else [report, backlog]:
        if path.resolve().is_relative_to(project.resolve()):
            raise ValueError(f"harvest writes nothing into the build: {path} is inside {project}")

    source = source.resolve()
    items = harvest.harvest_retrospective(source.read_text(encoding="utf-8"), build)
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(harvest.render_report(items, build, source), encoding="utf-8")
    added = 0 if args.no_backlog else harvest.append_backlog(backlog, items)

    kinds = [item.kind for item in items]
    print(
        f"harvested {len(items)} item(s) from {source}: "
        f"{kinds.count(harvest.KIND_DECLARATION)} declaration(s), "
        f"{kinds.count(harvest.KIND_FUTURE)} future-improvement(s), "
        f"{kinds.count(harvest.KIND_REVIEW)} operator-review request(s); "
        f"{sum(bool(item.parent_refs) for item in items)} name a parent symbol"
    )
    print(f"report: {report}")
    if not args.no_backlog:
        print(f"backlog: {backlog} (+{added} new row(s))")
    return 0


def register(registry: CommandRegistry) -> None:
    parser = registry.command("next", help="show build cycle and next step", handler=_cmd_next)
    add_build_flag(parser, required=False)
    output = parser.add_mutually_exclusive_group()
    output.add_argument(
        "--copy", action="store_true", help="also put the next command on the clipboard"
    )
    output.add_argument(
        "--command", dest="command_only", action="store_true", help="print the next command alone"
    )
    workflows.NEXT_REPORT = cycle.next_report

    session = registry.command(
        "session",
        help="start an interactive Claude session for a framework role",
        handler=_cmd_session,
    )
    session.add_argument(
        "role", help="architect, reviewer, integration, coding, or a checkout's own role"
    )
    session.add_argument(
        "--project", help="a checkout's path, for the architect or a checkout's own role"
    )
    stage = session.add_mutually_exclusive_group()
    stage.add_argument("--plan", help="review the plan of this build (reviewer)")
    stage.add_argument("--build", help="the build under data/ the session is for")
    session.add_argument("--ad-hoc", action="store_true", help="start no stage")
    session.add_argument("--model", help="the model claude runs")

    harvesting = registry.command(
        "harvest",
        help="harvest declarations of a build's retrospective ($0)",
        handler=_cmd_harvest,
    )
    add_build_flag(harvesting)
    # `add_build_flag` declares the retired `--project`; `harvest` once took `-p` too.
    harvesting.add_argument("-p", dest="retired_project", help=argparse.SUPPRESS)
    harvesting.add_argument("--retrospective", type=str, default=None, help="path to retrospective file")
    harvesting.add_argument("--out", type=str, default=None, help="path to write declarations report")
    harvesting.add_argument("--backlog", type=str, default=None, help="path to backlog file")
    harvesting.add_argument(
        "--no-backlog", action="store_true", default=False, help="do not update declaration backlog"
    )
