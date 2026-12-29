"""`deltactl eval …`: carry checks of a plan's milestones. Nothing here bills."""

import argparse
from pathlib import Path

from rich.console import Console
from rich.table import Table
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
from delta_console.cli import CommandRegistry, add_build_flag, resolve_framework_root
from delta_console.golden_carry import GoldenCarryReport, MilestoneCarry, load_and_score


def _abs_path(value: str | Path) -> Path:
    return Path(value).expanduser().resolve()


def _percent(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1%}"


def _missing(prescription: Prescription) -> str:
    return "\n".join(
        f"{anchor.text}  (in the carried section)" if anchor.carried else anchor.text
        for anchor in prescription.scoring_anchors
        if not anchor.found
    )


def _table(rows: list[Prescription]) -> Table:
    table = Table()
    for heading in ("tag", "section", "verdict", "carry", "files", "missing"):
        table.add_column(heading, overflow="fold")
    for p in rows:
        cells = (
            p.tag,
            p.section,
            p.verdict,
            _percent(p.carry),
            ", ".join(map(str, p.milestones)),
            _missing(p),
        )
        table.add_row(*(Text(cell) for cell in cells))
    return table


def _render(console: Console, report: AnchorReport, show_all: bool) -> None:
    def line(text: str) -> None:
        console.print(Text(text), soft_wrap=True)

    verdicts = [p.verdict for p in report.prescriptions]
    line(
        f"{report.stem}: {len(verdicts)} prescription(s), {report.milestone_count} milestone "
        f"file(s), offset {report.offset}"
    )
    line("  ".join(f"{verdict} {verdicts.count(verdict)}" for verdict in VERDICTS))
    line(f"mean carry: {_percent(report.mean_carry)}")
    if report.carried_files:
        line(
            f"delivered carry: {_percent(report.mean_delivered)} with the carried section of "
            f"{report.carried_files} milestone file(s)"
        )

    if show_all:
        rows = report.prescriptions
    else:
        rows = report.weak + [p for p in report.prescriptions if p.verdict == "UNROUTED"]
    if rows:
        console.print(_table(rows))
    else:
        line("no weak or unrouted prescriptions")


def _milestones_dir(args: argparse.Namespace, root: Path) -> Path:
    if args.milestones_dir is not None:
        return args.milestones_dir
    if args.build is not None:
        # Missing or not: the root's milestones are another plan's, never a stand-in.
        return root / "data" / args.build / ".ai" / "milestones"
    default = root / ".ai" / "milestones"
    if default.exists():
        return default
    raise ValueError(f"no {default}: pass --build <name> or --milestones-dir")


def _whole_percent(value: float | None) -> str:
    return "n/a" if value is None else f"{round(value * 100)}%"


def _render_bullet(line, bullet: MilestoneCarry, threshold: float, show_all: bool) -> None:
    def named(label: str, value: str, in_carried: list[str]) -> None:
        marker = "  (in the carried section)" if value in in_carried else ""
        line(f"        {label}: {value}{marker}")

    weak = bullet.carry is not None and bullet.carry < threshold
    if bullet.file is None:
        number, carried, status = "—", "—", "UNROUTED"
    else:
        number, status = bullet.file, "WEAK" if weak else "ok"
        carried = "—" if bullet.carry is None else _whole_percent(bullet.carry)
    line(f"M{bullet.ordinal} → file {number}: {carried} of {len(bullet.values)}  {status}")
    if weak or show_all:
        for value in bullet.missing:
            named("missing", value, bullet.in_carried)

    if bullet.tests_carry is not None:
        if bullet.tests_missing:
            verdict = "DROPPED"
        else:
            verdict = "AC-ONLY" if bullet.tests_ac_only else "ok"
        percent = _whole_percent(bullet.tests_carry)
        line(f"      tests: {percent} of {len(bullet.test_values)}  {verdict}")
        for value in bullet.tests_missing:
            named("not in the test list", value, bullet.tests_in_carried)
        for value in bullet.tests_ac_only:
            line(f"        only in the acceptance criteria: {value}")
    if bullet.tests_pointer is not None:
        line(f"      tests: POINTER — the test spec points at the contract: {bullet.tests_pointer}")
    if bullet.tests_unscored:
        line("      tests: UNSCORED — the Tests clause names no value and no test")


def _render_golden(console: Console, report: GoldenCarryReport, show_all: bool) -> None:
    def line(text: str) -> None:
        console.print(Text(text), soft_wrap=True)

    total = sum(len(bullet.values) for bullet in report.scored)
    line(
        f"{report.stem}: golden carry {_whole_percent(report.carry)} pooled over {total} value(s) "
        f"in {len(report.scored)} bullet(s)"
    )
    if report.carried_files:
        line(
            f"{report.stem}: delivered carry {_whole_percent(report.delivered)} with the carried "
            f"section of {report.carried_files} milestone file(s)"
        )
    for bullet in report.milestones.values():
        if (
            bullet.values
            or bullet.test_values
            or bullet.tests_unscored
            or bullet.tests_pointer is not None
        ):
            _render_bullet(line, bullet, report.weak_threshold, show_all)
    if report.tests_ac_only:
        line(
            f"note — {len(report.tests_ac_only)} bullet(s) with Tests-clause values only in the "
            "acceptance criteria."
        )
    if _golden_findings(report):
        line(
            f"golden carry FINDINGS — {len(report.weak)} weak, "
            f"{len(report.tests_dropped)} tests dropped, {len(report.unrouted)} unrouted, "
            f"{len(report.tests_pointer)} pointer-only, {len(report.tests_unscored)} unscored."
        )


def _golden_findings(report: GoldenCarryReport) -> bool:
    return any(
        (
            report.weak,
            report.tests_dropped,
            report.unrouted,
            report.tests_pointer,
            report.tests_unscored,
        )
    )


def _golden_carry(args: argparse.Namespace, root: Path, directives_dir: Path) -> int:
    """The golden's carry check, in place of the contract grader. It writes no record."""
    report = load_and_score(
        directives_dir=directives_dir,
        stem=args.directive,
        milestones_dir=_milestones_dir(args, root),
        weak_threshold=0.7 if args.threshold is None else args.threshold,
    )
    _render_golden(Console(markup=False, highlight=False), report, args.all)
    return 2 if _golden_findings(report) else 0


def _cmd_eval_anchors(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    directives_dir = args.directives_dir or root / ".ai" / "_directives"
    if args.golden:
        return _golden_carry(args, root, directives_dir)
    report = load_and_report(
        directives_dir=directives_dir,
        stem=args.directive,
        milestones_dir=_milestones_dir(args, root),
    )
    if args.threshold is not None:
        report.weak_threshold = args.threshold

    # A record speaks for the build's own milestones, so an explicit directory writes none.
    record = None
    if args.build is not None and args.milestones_dir is None:
        records_root = satellite_root(root / "data" / args.build) or root
        record = record_path(records_root, args.build, args.directive)
        write_record(report, record, args.build)

    console = Console(markup=False, highlight=False)
    _render(console, report, args.all)
    if record is not None:
        console.print(Text(f"recorded: {record}"), soft_wrap=True)
    return 2 if report.has_findings else 0


def register(registry: CommandRegistry) -> None:
    group = registry.group("eval", help="carry checks of a plan's milestones ($0)")
    cmd = group.command(
        "anchors",
        help="check that each tagged prescription's values reached its milestones ($0)",
        handler=_cmd_eval_anchors,
    )
    cmd.add_argument("--directive", required=True, help="the directive's stem")
    add_build_flag(cmd, help="grade data/<build>'s milestones and record the result")
    cmd.add_argument(
        "--milestones-dir",
        type=_abs_path,
        default=None,
        help="grade the milestone files here (nothing is recorded)",
    )
    cmd.add_argument(
        "--directives-dir",
        type=_abs_path,
        default=None,
        help="the directives (default: <root>/.ai/_directives)",
    )
    cmd.add_argument(
        "--threshold",
        type=float,
        default=None,
        help="weak at or below this carry (default: 0.5); with --golden, below it (default: 0.7)",
    )
    cmd.add_argument(
        "--all",
        action="store_true",
        help="list every prescription; with --golden, every missing value",
    )
    cmd.add_argument("--golden", action="store_true", help="the golden's carry check")
