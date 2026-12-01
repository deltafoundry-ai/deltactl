"""DeltaConsoleCycle's command module (§4.4): `next`, `session` and `harvest`.

Core's registry imports this module and calls `register`, which adds the top-level `next` and
`session` and sets Core's `workflows.NEXT_REPORT` hook to `cycle.next_report`, so `plan` and `run`
end with the build's cycle. Nothing here is named in Core's `cli.py`. `harvest` reads a build's
retrospective through `harvest.py` and writes under the records root, never into the build. Every
role helper `session` calls lives in `roles.py`.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from delta_console import cycle
from delta_console import roles
from delta_console import workflows
from delta_console.build_records import satellite_root
from delta_console.cli import CommandRegistry
from delta_console.cli import add_build_flag
from delta_console.cli import resolve_framework_root
from delta_console.harvest import KIND_DECLARATION
from delta_console.harvest import KIND_FUTURE
from delta_console.harvest import KIND_REVIEW
from delta_console.harvest import append_backlog
from delta_console.harvest import harvest_retrospective
from delta_console.harvest import render_report
from delta_console.session import load_session

_NEXT_HELP = "show build cycle and next step ($0)"
_SESSION_HELP = "start a Claude role session with its persona (architect, reviewer, integration, coding)"


def register(registry: CommandRegistry) -> None:
    parser = registry.command("next", help=_NEXT_HELP, handler=_cmd_next)
    add_build_flag(parser)
    workflows.NEXT_REPORT = cycle.next_report

    p_session = registry.command("session", help=_SESSION_HELP, handler=_cmd_session)
    p_session.add_argument(
        "role", help="a built-in role, or a checkout's own role with --project <checkout>"
    )
    p_session.add_argument(
        "--project",
        default=None,
        help="a checkout path: the architect's satellite, or an open role's checkout",
    )
    stage = p_session.add_mutually_exclusive_group()
    stage.add_argument("--plan", default=None, help="the reviewer's Mode 1 plan review of <build>")
    stage.add_argument("--build", default=None, help="build name under data/")
    p_session.add_argument("--ad-hoc", action="store_true", help="start the role with no stage")
    p_session.add_argument("--model", default=None, help="the Claude model to run")

    p_harvest = registry.command(
        "harvest",
        help="harvest retrospective declarations ($0)",
        handler=_cmd_harvest,
    )
    add_build_flag(p_harvest)
    p_harvest.add_argument("-p", dest="retired_project", help=argparse.SUPPRESS)
    p_harvest.add_argument(
        "--retrospective",
        type=Path,
        default=None,
        help="a RETROSPECTIVE.md to read; its build is the directory two levels above it",
    )
    p_harvest.add_argument(
        "--out", type=Path, default=None, help="the report (default <root>/.ai/reports/DECLARATIONS_<build>.md)"
    )
    p_harvest.add_argument(
        "--backlog", type=Path, default=None, help="the backlog (default <root>/.ai/DECLARATION_BACKLOG.md)"
    )
    p_harvest.add_argument(
        "--no-backlog", action="store_true", default=False, help="write the report only"
    )


def _cmd_next(args: argparse.Namespace) -> int:
    framework_root = resolve_framework_root(args.framework_root)
    build = args.build or load_session().get("project")
    if not build:
        raise ValueError("no build — pass --build or run `deltactl plan` first")
    return cycle.cmd_next(framework_root, build)


def _cmd_session(args: argparse.Namespace) -> int:
    framework_root = resolve_framework_root(args.framework_root)
    satellite = roles.session_satellite(
        framework_root, args.role, build=args.build, project=args.project
    )
    roles.refuse_project(args.role, args.project)
    cwd = roles.session_cwd(framework_root, args.role, build=args.build, satellite=satellite)
    argv = roles.session_argv(framework_root, args.role, model=args.model, satellite=satellite)
    prompt = roles.session_stage_prompt(
        framework_root, args.role, plan=args.plan, build=args.build, ad_hoc=args.ad_hoc
    )
    if prompt is not None:
        argv.append(prompt)

    for line in roles.session_banner(
        args.role, cwd, satellite, flagged=bool(args.build or args.project)
    ):
        print(line, file=sys.stderr)
    env = roles.session_env(args.role)
    guard = "off" if env.get(roles.SHELL_GUARD_VAR) == "off" else "on"
    persona = roles.persona_path(framework_root, args.role, satellite)
    print(
        f"session {args.role}: persona {persona}; cwd {cwd}; shell guard {guard}",
        file=sys.stderr,
        flush=True,
    )
    return subprocess.run(argv, cwd=cwd, env=env).returncode


def _cmd_harvest(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    if not args.build and not args.retrospective:
        raise ValueError("harvest needs --build or --retrospective")
    if args.retrospective:
        retro_path = Path(args.retrospective)
        build = args.build or retro_path.resolve().parent.parent.name
    else:
        build = args.build
        retro_path = root / "data" / build / ".ai" / "RETROSPECTIVE.md"
    if not retro_path.exists():
        raise FileNotFoundError(f"no retrospective at {retro_path}")

    satellite = satellite_root(root / "data" / build)
    records_root = satellite if satellite is not None else root
    report_path = Path(args.out or (records_root / ".ai" / "reports" / f"DECLARATIONS_{build}.md"))
    backlog_path = Path(args.backlog or (records_root / ".ai" / "DECLARATION_BACKLOG.md"))

    text = retro_path.read_text(encoding="utf-8")
    items = harvest_retrospective(text, build)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(render_report(items, build, str(retro_path)), encoding="utf-8")
    added = 0
    if not args.no_backlog:
        backlog_path.parent.mkdir(parents=True, exist_ok=True)
        added = append_backlog(backlog_path, items)

    d = sum(1 for item in items if item.kind == KIND_DECLARATION)
    f = sum(1 for item in items if item.kind == KIND_FUTURE)
    r = sum(1 for item in items if item.kind == KIND_REVIEW)
    p = sum(1 for item in items if item.parent_refs)
    print(
        f"harvested {len(items)} item(s) from {retro_path}: {d} declaration(s), "
        f"{f} future-improvement(s), {r} operator-review request(s); {p} name a parent symbol"
    )
    print(f"report: {report_path}")
    if not args.no_backlog:
        print(f"backlog: {backlog_path} (+{added} new row(s))")
    return 0
