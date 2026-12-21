"""`eval anchors`: the carry checks of a plan's milestones. Nothing here bills.

Every dynamic value (a tag, a section, a literal, a path, a count) reaches `rich` as `Text`, so a
glob class or a style tag prints as given.
"""

import argparse
from pathlib import Path

from rich.console import Console
from rich.table import Table
from rich.text import Text

from delta_console.anchors import AnchorReport, Prescription, load_and_report, record_path, write_record
from delta_console.build_records import satellite_root
from delta_console.cli import CommandRegistry, add_build_flag, resolve_framework_root
from delta_console.golden_carry import GoldenCarryReport, MilestoneCarry, load_and_score

_UNBOUNDED_WIDTH = 1_000_000


def _abs_path(value: str) -> Path:
    return Path(value).expanduser().resolve()


def _milestones_dir(args: argparse.Namespace, framework_root: Path) -> Path:
    if args.milestones_dir is not None:
        return args.milestones_dir
    if args.build is not None:
        # A named build is graded on its own milestones or not at all: never the root's.
        path = framework_root / "data" / args.build / ".ai" / "milestones"
        if not path.is_dir():
            raise FileNotFoundError(f"no milestones directory: {path}")
        return path
    path = framework_root / ".ai" / "milestones"
    if path.is_dir():
        return path
    raise ValueError(f"no {path}: pass --build <name> or --milestones-dir <dir>")


def _percent(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1%}"


def _say(console: Console, *parts: str | Text) -> None:
    console.print(Text.assemble(*parts), soft_wrap=True)


def _missing_cell(prescription: Prescription) -> Text:
    lines = [
        f"{anchor.text}  (in the carried section)" if anchor.carried else anchor.text
        for anchor in prescription.scoring_anchors
        if not anchor.found
    ]
    return Text("\n".join(lines))


def _print_table(console: Console, rows: list[Prescription]) -> None:
    table = Table()
    for header in ("tag", "section", "verdict", "carry", "missing"):
        table.add_column(header, no_wrap=True)
    for row in rows:
        table.add_row(
            Text(row.tag),
            Text(row.section),
            Text(row.verdict),
            Text(_percent(row.carry)),
            _missing_cell(row),
        )
    # A narrow terminal must not cut or fold a literal: the table takes its natural width.
    unbounded = console.options.update(max_width=_UNBOUNDED_WIDTH)
    natural = console.measure(table, options=unbounded).maximum
    if natural > console.width:
        table.width = natural
    console.print(table, crop=False)


def _render(console: Console, report: AnchorReport, show_all: bool) -> None:
    counts = ", ".join(f"{verdict} {count}" for verdict, count in report.counts.items())
    _say(console, "verdicts: ", Text(counts))
    _say(console, "mean carry: ", Text(_percent(report.mean_carry)))
    if report.carried_files > 0:
        _say(
            console,
            "delivered carry: ",
            Text(_percent(report.mean_delivered)),
            " with the carried section of ",
            Text(str(report.carried_files)),
            " milestone file(s)",
        )
    rows = report.prescriptions if show_all else report.weak + report.unrouted
    if rows:
        _print_table(console, rows)


def _ratio(value: float | None) -> str:
    return "—" if value is None else f"{value:.0%}"


def _bullet_line(console: Console, bullet: MilestoneCarry, weak: bool) -> None:
    if bullet.file is None:
        file, status = "—", "UNROUTED"
    else:
        file, status = str(bullet.file), "WEAK" if weak else "ok"
    _say(
        console,
        Text(f"M{bullet.ordinal} → file {file}: "),
        Text(f"{_ratio(bullet.carry)} of {len(bullet.values)}  {status}"),
    )


def _literal_line(console: Console, label: str, value: str, carried: list[str]) -> None:
    marker = "  (in the carried section)" if value in carried else ""
    _say(console, label, Text(value), marker)


def _test_lines(console: Console, bullet: MilestoneCarry) -> None:
    # A pointer or unscored line stands in place of the ratio and its values. Such a bullet still
    # counts as tests dropped when its values are missing from the test list.
    if bullet.tests_pointer is not None:
        _say(
            console,
            "      tests: POINTER — the test spec points at the contract: ",
            Text(bullet.tests_pointer),
        )
    if bullet.tests_unscored:
        _say(console, "      tests: UNSCORED — the Tests clause names no value and no test")
    if bullet.tests_pointer is not None or bullet.tests_unscored or bullet.tests_carry is None:
        return
    if bullet.tests_missing:
        status = "DROPPED"
    else:
        # Any AC-only value, as the carried directive says ("`AC-ONLY` in place of `ok`"). The
        # specification above it says "all carried test values"; the carried text governs.
        status = "AC-ONLY" if bullet.tests_ac_only else "ok"
    count = len(bullet.test_values)
    _say(console, "      tests: ", Text(f"{_ratio(bullet.tests_carry)} of {count}  {status}"))
    for value in bullet.tests_missing:
        _literal_line(console, "        not in the test list: ", value, bullet.tests_in_carried)
    for value in bullet.tests_ac_only:
        _say(console, "        only in the acceptance criteria: ", Text(value))


def _render_golden(console: Console, report: GoldenCarryReport, show_all: bool) -> bool:
    """Print the report; True when it holds a finding."""
    scored = report.scored
    value_count = sum(len(bullet.values) for bullet in scored)
    _say(
        console,
        Text(report.stem),
        f": golden carry {_ratio(report.carry)} pooled over {value_count} value(s)",
        f" in {len(scored)} bullet(s)",
    )
    if report.carried_files:
        _say(
            console,
            Text(report.stem),
            f": delivered carry {_ratio(report.delivered)} with the carried section of ",
            f"{report.carried_files} milestone file(s)",
        )
    weak = report.weak
    for bullet in report.milestones:
        if not (
            bullet.values
            or bullet.test_values
            or bullet.tests_unscored
            or bullet.tests_pointer is not None
        ):
            continue
        is_weak = bullet in weak
        _bullet_line(console, bullet, is_weak)
        if is_weak or show_all:
            for value in bullet.missing:
                _literal_line(console, "        missing: ", value, bullet.in_carried)
        _test_lines(console, bullet)

    if report.tests_ac_only:
        _say(
            console,
            f"note — {len(report.tests_ac_only)} bullet(s) with Tests-clause values only in the "
            "acceptance criteria.",
        )
    counts = (
        len(weak),
        len(report.tests_dropped),
        len(report.unrouted),
        len(report.tests_pointer),
        len(report.tests_unscored),
    )
    if any(counts):
        _say(
            console,
            "golden carry FINDINGS — {} weak, {} tests dropped, {} unrouted, {} pointer-only, "
            "{} unscored.".format(*counts),
        )
    return any(counts)


def _eval_golden(args: argparse.Namespace, directives_dir: Path, milestones_dir: Path) -> int:
    """The golden value grader: it writes no record."""
    report = load_and_score(
        directives_dir=directives_dir,
        stem=args.directive,
        milestones_dir=milestones_dir,
        threshold=0.7 if args.threshold is None else args.threshold,
    )
    console = Console(markup=False, highlight=False)
    return 2 if _render_golden(console, report, args.all) else 0


def _cmd_eval_anchors(args: argparse.Namespace) -> int:
    framework_root = resolve_framework_root(args.framework_root)
    directives_dir = args.directives_dir or framework_root / ".ai" / "_directives"
    if args.golden:
        return _eval_golden(args, directives_dir, _milestones_dir(args, framework_root))
    report = load_and_report(
        directives_dir=directives_dir,
        stem=args.directive,
        milestones_dir=_milestones_dir(args, framework_root),
    )
    if args.threshold is not None:
        report.weak_threshold = args.threshold

    console = Console(markup=False, highlight=False)
    # A record belongs to a build's own milestones, so one graded from elsewhere writes none.
    if args.build is not None and args.milestones_dir is None:
        satellite = satellite_root(framework_root / "data" / args.build)
        record_root = satellite if satellite is not None else framework_root
        path = record_path(record_root, args.build, args.directive)
        write_record(report, path, args.build)
        _say(console, "recorded: ", Text(str(path)))

    _render(console, report, args.all)
    return 2 if report.has_findings else 0


def register(registry: CommandRegistry) -> None:
    group = registry.group("eval", help="carry checks of a plan's milestones ($0)")
    cmd = group.command(
        "anchors",
        help="prescription carry checks of a plan's milestones ($0)",
        handler=_cmd_eval_anchors,
    )
    cmd.add_argument("--directive", required=True, type=str, help="directive stem")
    add_build_flag(cmd)
    cmd.add_argument("--milestones-dir", type=_abs_path, help="grade these milestones; no record")
    cmd.add_argument(
        "--directives-dir", type=_abs_path, help="default: <framework root>/.ai/_directives"
    )
    cmd.add_argument("--threshold", type=float, help="weak at or below this carry")
    cmd.add_argument("--all", action="store_true", help="list every prescription")
    cmd.add_argument("--golden", action="store_true", help="grade the golden plan's values")
