"""`eval anchors`: carry checks of a plan's milestones ($0: reads files, bills nothing).

Every data value renders as a literal `Text`, never markup.
"""

import argparse
from pathlib import Path

from rich.console import Console
from rich.text import Text

from delta_console.anchors import (
    VERDICTS,
    AnchorReport,
    Prescription,
    load_and_report,
    record_path,
    write_record,
)
from delta_console.build_records import satellite_root
from delta_console.cli import CommandRegistry, resolve_framework_root
from delta_console.golden_carry import GoldenCarryReport, MilestoneCarry, load_and_score


def _abs_path(value: str) -> Path:
    return Path(value).expanduser().resolve()


def _say(console: Console, text: str) -> None:
    console.print(Text(text), soft_wrap=True)


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}%"


def _render_row(console: Console, p: Prescription) -> None:
    carry = _pct(p.carry) if p.milestones else "unrouted"
    _say(console, f"{p.verdict}  {carry}  {p.tag}  §{p.section}  (line {p.lineno})")
    for anchor in p.scoring_anchors:
        if anchor.found:
            continue
        marker = "  (in the carried section)" if anchor.carried else ""
        _say(console, f"    missing: {anchor.text}{marker}")


def _render(console: Console, report: AnchorReport, *, show_all: bool) -> None:
    counts = ", ".join(
        f"{verdict} {sum(1 for p in report.prescriptions if p.verdict == verdict)}"
        for verdict in VERDICTS
    )
    _say(console, f"prescriptions: {len(report.prescriptions)} ({counts})")
    _say(console, f"mean carry: {_pct(report.mean_carry)}")
    if report.carried_files > 0:
        _say(
            console,
            f"delivered carry: {_pct(report.mean_delivered)} with the carried section of "
            f"{report.carried_files} milestone file(s)",
        )
    if show_all:
        rows = list(report.prescriptions)
    else:
        weak = report.weak
        rows = weak + [
            p for p in report.prescriptions if p.verdict == "UNROUTED" and p not in weak
        ]
    for p in rows:
        _render_row(console, p)


def _milestones_dir(args: argparse.Namespace, root: Path) -> Path:
    if args.milestones_dir:
        return args.milestones_dir
    if args.build:
        return root / "data" / args.build / ".ai" / "milestones"
    if (root / ".ai" / "milestones").is_dir():
        return root / ".ai" / "milestones"
    raise ValueError(
        "no milestones to check: pass --build <name> (data/<name>/.ai/milestones) "
        "or --milestones-dir <path>"
    )


def _gpct(value: float | None) -> str:
    return "—" if value is None else f"{value * 100:.0f}%"


def _render_golden_bullet(
    console: Console, report: GoldenCarryReport, m: MilestoneCarry, *, show_all: bool
) -> None:
    file_display = "—" if m.file is None else str(m.file)
    if m.file is None:
        status = "UNROUTED"
    elif m.carry is not None and m.carry < report.weak_threshold:
        status = "WEAK"
    else:
        status = "ok"
    _say(
        console,
        f"M{m.ordinal} → file {file_display}: {_gpct(m.carry)} of {len(m.values)}  {status}",
    )
    if status == "WEAK" or show_all:
        for value in m.missing:
            marker = "  (in the carried section)" if value in m.in_carried else ""
            _say(console, f"        missing: {value}{marker}")
    if m.test_values and m.tests_carry is not None:
        if m.tests_missing:
            test_status = "DROPPED"
        elif m.tests_ac_only:
            test_status = "AC-ONLY"
        else:
            test_status = "ok"
        _say(
            console,
            f"      tests: {_gpct(m.tests_carry)} of {len(m.test_values)}  {test_status}",
        )
        for value in m.tests_missing:
            marker = "  (in the carried section)" if value in m.tests_in_carried else ""
            _say(console, f"        not in the test list: {value}{marker}")
        for value in m.tests_ac_only:
            _say(console, f"        only in the acceptance criteria: {value}")
    if m.tests_pointer is not None:
        _say(
            console,
            f"      tests: POINTER — the test spec points at the contract: {m.tests_pointer}",
        )
    if m.tests_unscored:
        _say(console, "      tests: UNSCORED — the Tests clause names no value and no test")


def _render_golden(console: Console, report: GoldenCarryReport, *, show_all: bool) -> None:
    scored = report.scored
    pooled = "n/a" if report.carry is None else _gpct(report.carry)
    _say(
        console,
        f"{report.stem}: golden carry {pooled} pooled over "
        f"{sum(len(m.values) for m in scored)} value(s) in {len(scored)} bullet(s)",
    )
    if report.carried_files > 0:
        delivered = "n/a" if report.delivered is None else _gpct(report.delivered)
        _say(
            console,
            f"{report.stem}: delivered carry {delivered} with the carried section of "
            f"{report.carried_files} milestone file(s)",
        )
    for m in report.milestones:
        if m.values or m.test_values or m.tests_unscored or m.tests_pointer is not None:
            _render_golden_bullet(console, report, m, show_all=show_all)
    if report.has_findings:
        _say(
            console,
            f"golden carry FINDINGS — {len(report.weak)} weak, "
            f"{len(report.tests_dropped)} tests dropped, {len(report.unrouted)} unrouted, "
            f"{len(report.tests_pointer)} pointer-only, {len(report.tests_unscored)} unscored.",
        )
    if report.tests_ac_only:
        _say(
            console,
            f"note — {len(report.tests_ac_only)} bullet(s) with Tests-clause values only "
            "in the acceptance criteria.",
        )


def _cmd_eval_anchors(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    directives_dir = args.directives_dir or (root / ".ai" / "_directives")
    milestones_dir = _milestones_dir(args, root)

    if args.golden:
        golden_report = load_and_score(
            directives_dir=directives_dir,
            stem=args.directive,
            milestones_dir=milestones_dir,
            **({} if args.threshold is None else {"threshold": args.threshold}),
        )
        _render_golden(
            Console(markup=False, highlight=False), golden_report, show_all=args.all
        )
        return 2 if golden_report.has_findings else 0

    report = load_and_report(
        directives_dir=directives_dir, stem=args.directive, milestones_dir=milestones_dir
    )
    if args.threshold is not None:
        report.weak_threshold = args.threshold

    console = Console(markup=False, highlight=False)
    if args.build and not args.milestones_dir:
        records_root = satellite_root(root / "data" / args.build) or root
        path = record_path(records_root, args.build, args.directive)
        write_record(report, path, args.build)
        _say(console, f"recorded: {path}")
    _render(console, report, show_all=args.all)
    return 2 if report.has_findings else 0


def register(registry: CommandRegistry) -> None:
    group = registry.group("eval", help="carry checks of a plan's milestones ($0)")
    parser = group.command(
        "anchors",
        help="carry checks of a plan's milestones ($0)",
        handler=_cmd_eval_anchors,
    )
    parser.add_argument("--directive", required=True, type=str, help="directive stem")
    parser.add_argument("--build", type=str, default=None, help="build name")
    parser.add_argument(
        "--milestones-dir", type=_abs_path, default=None, help="path to milestones directory"
    )
    parser.add_argument(
        "--directives-dir", type=_abs_path, default=None, help="path to directives directory"
    )
    parser.add_argument(
        "--threshold", type=float, default=None, help="weak carry threshold override"
    )
    parser.add_argument("--all", action="store_true", help="show all prescriptions")
    parser.add_argument(
        "--golden", action="store_true", help="grade golden value carry instead of prescription carry"
    )
