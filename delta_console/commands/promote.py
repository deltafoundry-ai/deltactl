"""The `promote` commands: `gaps`, the promotion-gap report, `check`, its gate, `build`, the
executor, `assets`, the hard-asset report and the carry preview, `refs`, the dangling-citation
report, and `tests`, the same-named test report.
"""

import argparse
import os
from pathlib import Path

from rich.console import Console
from rich.table import Table
from rich.text import Text

from delta_console.assets import (
    PUBLISH_PLAN,
    AssetReport,
    AssetRule,
    CarryPlan,
    check_assets,
    plan_carry,
    tracked_paths,
)
from delta_console.cli import CommandRegistry, resolve_framework_root
from delta_console.promote_build import carved_file, carved_paths, promote
from delta_console.promotion import PromotionGapReport, build_report
from delta_console.references import Reference, find_dangling
from delta_console.same_name_tests import SameNameReport, find_same_name_tests
from delta_console.steps import FAIL, PASS, PLANNED, SKIP, StepResult

_GROUP_HELP = (
    "promotion: the gap report and gate, the executor, and the hard-asset, reference and "
    "same-named test reports ($0)"
)
_PREVIEW_GROUPS = (
    "carry",
    "archive",
    "drop",
    "exclude",
    "remove",
    "parent_wins",
    "build_kept",
    "case_collisions",
)
_PREVIEW_LIMIT = 20
_SITES_SHOWN = 3
_VERDICT_STYLES = {"GAP": "red", "PARTIAL": "yellow", "COVERED": "green"}
_STATUS_MARKUP = {
    PASS: "[green]PASS[/green]",
    FAIL: "[red]FAIL[/red]",
    SKIP: "[dim]SKIP[/dim]",
    PLANNED: "[cyan]PLANNED[/cyan]",
}


def _line(console: Console, text: str) -> None:
    # Text is never read as markup, and a soft-wrapped line is never broken.
    console.print(Text(text), soft_wrap=True)


def _table(*headers: str | Text) -> Table:
    # A `str` header is read as markup; a `Text` one is printed as given.
    table = Table()
    for header in headers:
        table.add_column(header, overflow="fold")  # a narrow terminal must not cut a value
    return table


def _render(report: PromotionGapReport, *, tier2: bool) -> None:
    console = Console()
    _line(console, f"Promotion gaps — scanned {report.tree_root}")
    if report.prose_root is not None and report.prose_root != report.tree_root:
        _line(console, f"directives and promotion-gaps.toml from {report.prose_root}")

    findings = [c for c in report.constants if c.verdict != "COVERED"]
    table = _table("Constant / Scope", "File:Line", "Kind", "Verdict", "Missing literal(s)")
    for constant in findings:
        verdict = constant.verdict
        label = f"{verdict} (suppressed)" if constant.suppressed else verdict
        table.add_row(
            Text(constant.name),
            Text(f"{constant.source_file}:{constant.lineno}"),
            Text(constant.kind),
            Text(label, style=_VERDICT_STYLES[verdict]),
            Text("\n".join(constant.missing)),
        )
    console.print(table)
    suppressed = sum(constant.suppressed for constant in findings)
    _line(console, f"{len(report.gaps)} gating finding(s), {suppressed} suppressed.")

    if tier2:
        _line(console, "Tier 2 — symbol leads (a lead generator, never a gate)")
        leads = _table("Symbol", "File:Line", "Kind")
        for symbol in report.symbols:
            leads.add_row(
                Text(symbol.name),
                Text(f"{symbol.source_file}:{symbol.lineno}"),
                Text(symbol.kind),
            )
        console.print(leads)


def _report(args: argparse.Namespace) -> PromotionGapReport:
    root = resolve_framework_root(args.framework_root)
    report = build_report(root, build=args.build)
    _render(report, tier2=args.tier2)
    return report


def _cmd_promote_gaps(args: argparse.Namespace) -> int:
    _report(args)
    return 0


def _cmd_promote_check(args: argparse.Namespace) -> int:
    report = _report(args)
    if not report.has_findings:
        _line(Console(), "check PASSED — no unreviewed promotion gaps.")
        return 0
    _line(
        Console(),
        f"check FAILED — {len(report.gaps)} unreviewed promotion gap(s). "
        "Review or suppress in promotion-gaps.toml.",
    )
    return 2


def _source_path(raw: str, framework_root: Path) -> Path:
    """`--from`: a path as given, else the name of a build under `data/`."""
    if "/" in raw or raw.startswith("~") or os.path.isabs(raw):
        return Path(raw).expanduser()
    return framework_root / "data" / raw


def _cmd_promote_build(args: argparse.Namespace) -> int:
    framework_root = resolve_framework_root(args.framework_root)
    source = _source_path(args.source, framework_root)
    console = Console()

    def render_step(result: StepResult) -> None:
        line = Text.from_markup(_STATUS_MARKUP[result.status])
        line.append(f" {result.name}")
        if result.detail:
            line.append(f"  {result.detail}")
        console.print(line, soft_wrap=True)

    _line(console, f"promote build: {source} -> {args.dest}")
    result = promote(
        source=source,
        dest=args.dest,
        dry_run=args.dry_run,
        stop_after=args.stop_after,
        resume_from=args.resume_from,
        parent=framework_root,
        on_step=render_step,
    )
    if result.success:
        return 0
    failed = next(step.name for step in result.steps if step.status == FAIL)
    _line(console, f"Promotion failed. Fix the cause, then rerun with --resume-from {failed}")
    return 2


def _publish_cell(rule: AssetRule) -> str:
    if rule.publish == PUBLISH_PLAN:
        return PUBLISH_PLAN
    if isinstance(rule.publish, bool):
        return "yes" if rule.publish else "no"
    return "—"


def _render_asset_tables(console: Console, report: AssetReport) -> None:
    _line(console, f"Hard assets — {report.tree_root}")
    rules = _table("#", "Paths", "Promote", "Source", "Publish", "Matched", "Reason")
    for rule in report.rules:
        rules.add_row(
            Text(str(rule.index)),
            Text("\n".join(rule.paths)),
            Text(rule.promote),
            Text(rule.source),
            Text(_publish_cell(rule)),
            Text(str(len(report.matches[rule.index]))),
            Text(rule.reason),
        )
    console.print(rules)

    if report.has_findings:
        findings = _table("Finding", "Subject", "Detail")
        for finding in report.findings:
            findings.add_row(Text(finding.kind), Text(finding.subject), Text(finding.detail))
        console.print(findings)


def _render_asset_summary(console: Console, report: AssetReport) -> None:
    _line(
        console,
        f"{report.tracked} tracked path(s), {len(report.rules)} rule(s), "
        f"{len(report.findings)} finding(s).",
    )


def _render_plan(console: Console, source: Path, plan: CarryPlan) -> None:
    _line(console, f"Carry preview — into a parent carved from {source}")
    _line(console, plan.summary())
    for group in _PREVIEW_GROUPS:
        entries = getattr(plan, group)
        if not entries:
            continue
        _line(console, f"{group.replace('_', ' ')} ({len(entries)}):")
        for entry in entries[:_PREVIEW_LIMIT]:
            _line(console, f"  {entry if isinstance(entry, str) else ' <-> '.join(entry)}")
        if len(entries) > _PREVIEW_LIMIT:
            _line(console, f"  … +{len(entries) - _PREVIEW_LIMIT} more")


def _cmd_promote_assets(args: argparse.Namespace) -> int:
    framework_root = resolve_framework_root(args.framework_root)
    report = check_assets(framework_root)
    source = plan = None
    if args.source is not None and not report.has_findings:
        # Before anything prints: a preview that cannot be made leaves stdout empty.
        source = _source_path(args.source, framework_root)
        plan = plan_carry(
            framework_root,
            report.rules,
            tracked_paths(framework_root),
            source,
            carved_paths(source),
            other_file=carved_file(source),
        )

    console = Console()
    _render_asset_tables(console, report)
    if plan is not None:
        _render_plan(console, source, plan)
    _render_asset_summary(console, report)
    if report.has_findings:
        _line(console, "assets FAILED")
        return 2
    _line(console, "assets PASSED")
    return 0


def _render_dangling(console: Console, references: list[Reference]) -> None:
    """One row for each dangling target, the most cited first."""
    cited: dict[tuple[str, str], list[str]] = {}
    for reference in references:
        site = f"{reference.source_file}:{reference.lineno}"
        cited.setdefault((reference.kind, reference.target), []).append(site)

    table = _table("Kind", "Target", "Citations", "Cited from")
    for (kind, target), sites in sorted(cited.items(), key=lambda row: (-len(row[1]), row[0])):
        # Each site is named once; `+n more` counts citations past the third, as `Citations` does.
        shown = ", ".join(list(dict.fromkeys(sites))[:_SITES_SHOWN])
        if len(sites) > _SITES_SHOWN:
            shown += f", +{len(sites) - _SITES_SHOWN} more"
        table.add_row(Text(kind), Text(target), Text(str(len(sites))), Text(shown))
    console.print(table)


def _render_memory_links(console: Console, references: list[Reference]) -> None:
    """One row for each file holding memory links, the fullest first."""
    counts: dict[str, int] = {}
    for reference in references:
        counts[reference.source_file] = counts.get(reference.source_file, 0) + 1

    table = _table(Text("File with memory [[links]]"), "Count")
    for source_file, count in sorted(counts.items(), key=lambda row: (-row[1], row[0])):
        table.add_row(Text(source_file), Text(str(count)))
    console.print(table)


def _cmd_promote_refs(args: argparse.Namespace) -> int:
    report = find_dangling(resolve_framework_root(args.framework_root))
    console = Console()
    dangling = report.of_kind("path", "name", "link")
    if dangling:
        _render_dangling(console, dangling)
    memory = report.of_kind("memory")
    if memory:
        _render_memory_links(console, memory)
    _line(console, report.summary())
    return 0  # a report: nothing it finds gates


def _render_same_name(console: Console, report: SameNameReport) -> None:
    _line(console, f"Same-named tests — {report.parent_root} against {report.build_root}")
    if report.differing:
        table = _table("File", "Test", "Parent line", "Build line")
        for test in report.differing:
            table.add_row(
                Text(test.path),
                Text(test.name),
                Text(str(test.parent_line)),
                Text(str(test.build_line)),
            )
        console.print(table)
    for path in report.unparsed:
        _line(console, f"not parsed: {path}")
    _line(console, report.summary())


def _cmd_promote_tests(args: argparse.Namespace) -> int:
    parent_root = resolve_framework_root(args.framework_root)
    report = find_same_name_tests(parent_root, parent_root / "data" / args.build)
    _render_same_name(Console(), report)
    return 0  # a report: nothing it finds gates


def register(registry: CommandRegistry) -> None:
    group = registry.group("promote", help=_GROUP_HELP)
    gaps = group.command(
        "gaps",
        help="report promotion gaps between parent source and directive prose ($0)",
        handler=_cmd_promote_gaps,
    )
    check = group.command(
        "check", help="verify zero unreviewed promotion gaps ($0)", handler=_cmd_promote_check
    )
    for leaf in (gaps, check):
        leaf.add_argument("--build", default=None, help="scan data/<build> (default: the root)")
        leaf.add_argument(
            "--tier2", action="store_true", default=False, help="also list symbol leads"
        )

    build = group.command(
        "build", help="promote a build into a new parent framework", handler=_cmd_promote_build
    )
    build.add_argument(
        "--from", dest="source", required=True, help="a build name under data/, or a path"
    )
    build.add_argument("--to", dest="dest", required=True, help="the new framework's directory")
    build.add_argument("--dry-run", action="store_true", default=False, help="change nothing")
    build.add_argument("--stop-after", default=None, help="stop after this step or phase")
    build.add_argument("--resume-from", default=None, help="start at this step or phase")

    assets = group.command(
        "assets",
        help="check hard-asset classification against hard-assets.toml ($0)",
        handler=_cmd_promote_assets,
    )
    assets.add_argument(
        "--from",
        dest="source",
        default=None,
        help="preview the carry for this build: a name under data/, or a path",
    )

    group.command(
        "refs", help="report dangling citations and memory links ($0)", handler=_cmd_promote_refs
    )

    tests = group.command(
        "tests",
        help="report same-named tests whose body differs in a build ($0)",
        handler=_cmd_promote_tests,
    )
    tests.add_argument("--build", required=True, help="the build under data/ to compare")
