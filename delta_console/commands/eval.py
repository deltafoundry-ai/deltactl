"""DeltaConsoleCycle's `eval` command group (§4.7): `eval anchors`, the prescription carry (§4.5).

`eval anchors --golden` runs the golden value carry (§4.6) in place of the prescription carry,
never both in one run, and writes no record.

`eval anchors` grades whether a directive's tagged prescriptions reached its plan's milestones. It
is `$0`: it synthesizes nothing, starts no model call and asks for no confirmation (§5.1). Under
`--build` it writes the anchors record a build review reads. Every console here reads no markup and
every data value reaches Rich as a `Text`, so a bracket in a tag, a literal or a path prints as
given (§5.3).
"""

from __future__ import annotations

import argparse
from pathlib import Path

from rich.console import Console
from rich.text import Text

from delta_console.anchors import AnchorReport, Prescription, load_and_report
from delta_console.anchors import record_path, write_record
from delta_console.build_records import satellite_root
from delta_console.cli import CommandRegistry, resolve_framework_root
from delta_console.golden_carry import GoldenCarryReport, MilestoneCarry, load_and_score

_HELP = "carry checks of a plan's milestones ($0)"
_CARRIED_MARK = "  (in the carried section)"


def _abs_path(value: str | Path) -> Path:
    """A path flag, absolute on entry (§5.2)."""
    return Path(value).expanduser().resolve()


def register(registry: CommandRegistry) -> None:
    group = registry.group("eval", help=_HELP)
    parser = group.command("anchors", help=_HELP, handler=_cmd_eval_anchors)
    parser.add_argument("--directive", required=True, metavar="STEM", help="the directive's stem")
    parser.add_argument(
        "--build", default=None, metavar="B", help="grade data/<B>/.ai/milestones and record it"
    )
    parser.add_argument(
        "--milestones-dir", type=_abs_path, default=None, metavar="DIR", help="the milestones"
    )
    parser.add_argument(
        "--directives-dir",
        type=_abs_path,
        default=None,
        metavar="DIR",
        help="the directives (default: <framework root>/.ai/_directives)",
    )
    parser.add_argument(
        "--threshold",
        type=float,
        default=None,
        metavar="F",
        help="the weak-carry threshold (default: the grader's own)",
    )
    parser.add_argument(
        "--all", action="store_true", help="list every prescription, not only the findings"
    )
    parser.add_argument("--golden", action="store_true", help="grade the golden value carry")


# --------------------------------------------------------------------------------------------
# The handler
# --------------------------------------------------------------------------------------------


def _milestones_dir(args: argparse.Namespace, root: Path) -> Path:
    if args.milestones_dir is not None:
        return args.milestones_dir
    if args.build is not None:
        return root / "data" / args.build / ".ai" / "milestones"
    own = root / ".ai" / "milestones"
    if own.is_dir():
        return own
    raise ValueError(
        f"no milestones to grade: {own} does not exist; pass --milestones-dir <dir> "
        "or --build <name>"
    )


def _cmd_eval_anchors(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    directives_dir = args.directives_dir or root / ".ai" / "_directives"
    milestones_dir = _milestones_dir(args, root)
    out = Console(markup=False, highlight=False)

    if args.golden:
        threshold = {} if args.threshold is None else {"weak_threshold": args.threshold}
        golden = load_and_score(
            directives_dir=directives_dir,
            stem=args.directive,
            milestones_dir=milestones_dir,
            **threshold,
        )
        _render_golden(out, golden, show_all=args.all)
        return 2 if golden.has_findings else 0

    report = load_and_report(
        directives_dir=directives_dir, stem=args.directive, milestones_dir=milestones_dir
    )
    if args.threshold is not None:
        report.weak_threshold = args.threshold

    recorded: Path | None = None
    if args.build is not None and args.milestones_dir is None:
        satellite = satellite_root(root / "data" / args.build)
        target_root = satellite if satellite is not None else root
        recorded = record_path(target_root, args.build, args.directive)
        write_record(report, recorded, args.build)

    _render_report(out, report, show_all=args.all)
    if recorded is not None:
        out.print(Text.assemble("recorded: ", str(recorded)), soft_wrap=True)
    return 2 if report.has_findings else 0


# --------------------------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------------------------


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}%"


def _row(p: Prescription) -> Text:
    carry = "-" if p.carry is None else f"{p.carry:.2f}"
    files = ", ".join(str(n) for n in p.milestones) or "-"
    return Text.assemble(
        (f"{p.verdict:<8}", "bold"),
        "  ",
        f"{carry:>4}",
        "  §",
        p.section or "-",
        "  ",
        p.tag,
        "  (milestones: ",
        files,
        ")",
    )


def _render_report(console: Console, report: AnchorReport, *, show_all: bool = False) -> None:
    """The verdict counts, the mean carry, and the table of findings (or of every prescription)."""
    console.print(
        Text.assemble(
            ("eval anchors: ", "bold"),
            report.stem,
            f"  ({report.milestone_count} milestone file(s), offset {report.offset})",
        ),
        soft_wrap=True,
    )
    counts = report.counts
    console.print(
        Text("  ".join(f"{verdict} {counts[verdict]}" for verdict in counts)), soft_wrap=True
    )
    console.print(Text(f"mean carry: {_pct(report.mean_carry)}"), soft_wrap=True)
    if report.carried_files > 0:
        console.print(
            Text(
                f"delivered carry: {_pct(report.mean_delivered)} with the carried section of "
                f"{report.carried_files} milestone file(s)"
            ),
            soft_wrap=True,
        )

    if show_all:
        rows = list(report.prescriptions)
    else:
        rows = [*report.weak, *report.unrouted]
    if not rows:
        return
    console.print(
        Text("findings (weak and unrouted):" if not show_all else "prescriptions:", style="bold"),
        soft_wrap=True,
    )
    for p in rows:
        console.print(_row(p), soft_wrap=True)
        for anchor in p.missing:
            line = Text("    missing: ")
            line.append(anchor.text)
            if anchor.carried:
                line.append(_CARRIED_MARK)
            console.print(line, soft_wrap=True)


# --------------------------------------------------------------------------------------------
# Rendering the golden value carry (§4.6)
# --------------------------------------------------------------------------------------------


def _whole_pct(value: float | None) -> str:
    return "—" if value is None else f"{value * 100:.0f}%"


def _line(console: Console, *parts: str) -> None:
    console.print(Text.assemble(*parts), soft_wrap=True)


def _golden_printed(m: MilestoneCarry) -> bool:
    return bool(m.values or m.test_values or m.tests_unscored or m.tests_pointer is not None)


def _render_golden_bullet(
    console: Console, report: GoldenCarryReport, m: MilestoneCarry, *, show_all: bool
) -> None:
    if m.file is None:
        status = "UNROUTED"
    elif m.carry is not None and m.carry < report.weak_threshold:
        status = "WEAK"
    else:
        status = "ok"
    file = "—" if m.file is None else str(m.file)
    _line(console, f"M{m.ordinal} → file {file}: {_whole_pct(m.carry)} of {len(m.values)}  {status}")
    if status == "WEAK" or show_all:
        for value in m.missing:
            mark = _CARRIED_MARK if value in m.in_carried else ""
            _line(console, "        missing: ", value, mark)
    if m.tests_carry is not None:
        if m.tests_missing:
            tests_status = "DROPPED"
        elif m.tests_ac_only:
            tests_status = "AC-ONLY"
        else:
            tests_status = "ok"
        _line(
            console,
            f"      tests: {_whole_pct(m.tests_carry)} of {len(m.test_values)}  {tests_status}",
        )
        for value in m.tests_missing:
            mark = _CARRIED_MARK if value in m.tests_in_carried else ""
            _line(console, "        not in the test list: ", value, mark)
        for value in m.tests_ac_only:
            _line(console, "        only in the acceptance criteria: ", value)
    if m.tests_pointer is not None:
        _line(console, "      tests: POINTER — the test spec points at the contract: ", m.tests_pointer)
    if m.tests_unscored:
        _line(console, "      tests: UNSCORED — the Tests clause names no value and no test")


def _render_golden(console: Console, report: GoldenCarryReport, *, show_all: bool = False) -> None:
    """The pooled carry, each printed bullet, the acceptance-criteria note and the findings."""
    scored = report.scored
    _line(
        console,
        report.stem,
        f": golden carry {_whole_pct(report.carry)} pooled over "
        f"{sum(len(m.values) for m in scored)} value(s) in {len(scored)} bullet(s)",
    )
    if report.carried_files > 0:
        _line(
            console,
            report.stem,
            f": delivered carry {_whole_pct(report.delivered)} with the carried section of "
            f"{report.carried_files} milestone file(s)",
        )
    for m in report.milestones:
        if _golden_printed(m):
            _render_golden_bullet(console, report, m, show_all=show_all)
    if report.tests_ac_only:
        _line(
            console,
            f"note — {len(report.tests_ac_only)} bullet(s) with Tests-clause values only in the "
            "acceptance criteria.",
        )
    if report.has_findings:
        _line(
            console,
            f"golden carry FINDINGS — {len(report.weak)} weak, {len(report.tests_dropped)} tests "
            f"dropped, {len(report.unrouted)} unrouted, {len(report.tests_pointer)} pointer-only, "
            f"{len(report.tests_unscored)} unscored.",
        )
