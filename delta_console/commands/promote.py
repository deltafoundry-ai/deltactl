"""The `promote` group: the promotion-gap report and gate (`gaps`, `check`) and the executor
(`build`).

Each later promotion command adds its leaf, handler and renderer to this module.
"""

import argparse
from pathlib import Path

from rich.console import Console
from rich.table import Table
from rich.text import Text

from delta_console.assets import AssetReport, CarryPlan, check_assets, load_manifest, plan_carry, tracked_paths
from delta_console.cli import CommandRegistry, resolve_framework_root
from delta_console.promote_build import carved_file, carved_paths, promote
from delta_console.promotion import ConstantGap, PromotionGapReport, build_report
from delta_console.references import ReferenceReport, find_dangling
from delta_console.same_name_tests import SameNameReport, find_same_name_tests
from delta_console.steps import FAIL, PASS, PLANNED, SKIP, StepResult

_PROMOTE_HELP = (
    "promotion: the gap report and gate, the executor, and the hard-asset, reference and "
    "same-named test reports ($0)"
)

_VERDICT_STYLES = {"GAP": "red", "PARTIAL": "yellow", "COVERED": "green"}
_CARRY_PREVIEW_LIMIT = 20
_STEP_STYLES = {PASS: "green", FAIL: "red", SKIP: "dim", PLANNED: "cyan"}


# ---------------------------------------------------------------------------------------------
# Rendering: every data value is a literal `Text`, never markup
# ---------------------------------------------------------------------------------------------


def _verdict_cell(gap: ConstantGap) -> Text:
    verdict = gap.verdict
    label = f"{verdict} (suppressed)" if gap.suppressed else verdict
    return Text(label, style=_VERDICT_STYLES[verdict])


def _render_findings(console: Console, report: PromotionGapReport) -> None:
    console.print(Text(f"Promotion gaps — scanned {report.tree_root}"), soft_wrap=True)
    if report.prose_root is not None and report.prose_root != report.tree_root:
        console.print(
            Text(f"directives and promotion-gaps.toml from {report.prose_root}"), soft_wrap=True
        )

    table = Table()
    for column in ("Constant / Scope", "File:Line", "Kind", "Verdict", "Missing literal(s)"):
        table.add_column(column)
    for gap in report.constants:
        if gap.verdict == "COVERED":
            continue
        table.add_row(
            Text(gap.name),
            Text(f"{gap.source_file}:{gap.lineno}"),
            Text(gap.kind),
            _verdict_cell(gap),
            Text("\n".join(gap.missing)),
        )
    console.print(table)

    suppressed = sum(1 for c in report.constants if c.suppressed and c.verdict != "COVERED")
    console.print(Text(f"{len(report.gaps)} gating finding(s), {suppressed} suppressed."))


def _render_symbols(console: Console, report: PromotionGapReport) -> None:
    console.print(
        Text("Tier 2 — symbol leads (informational: a lead generator, never a gate)"),
        soft_wrap=True,
    )
    table = Table()
    for column in ("Symbol", "File:Line", "Kind"):
        table.add_column(column)
    for lead in report.symbols:
        table.add_row(
            Text(lead.name), Text(f"{lead.source_file}:{lead.lineno}"), Text(lead.kind)
        )
    console.print(table)


def _render(report: PromotionGapReport, *, tier2: bool) -> None:
    console = Console()
    _render_findings(console, report)
    if tier2:
        _render_symbols(console, report)


# ---------------------------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------------------------


def _cmd_promote_gaps(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    report = build_report(root, build=args.build)
    _render(report, tier2=args.tier2)
    return 0


def _cmd_promote_check(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    report = build_report(root, build=args.build)
    _render(report, tier2=args.tier2)
    console = Console()
    if report.has_findings:
        console.print(
            Text(
                f"check FAILED — {len(report.gaps)} unreviewed promotion gap(s). "
                "State each missing literal in a directive, or list the constant under [allow] "
                "in promotion-gaps.toml with a reason."
            ),
            soft_wrap=True,
        )
        return 2
    console.print(Text("check PASSED — no unreviewed promotion gaps."))
    return 0


def _resolve_from(raw: str, framework_root: Path) -> Path:
    """A value holding a separator, a leading `~` or an absolute path is a path; any other is a
    build's name under `<framework root>/data/`."""
    if "/" in raw or raw.startswith("~") or Path(raw).is_absolute():
        return Path(raw).expanduser()
    return framework_root / "data" / raw


def _step_line(result: StepResult) -> Text:
    line = Text()
    line.append(f"{result.status:<8}", style=_STEP_STYLES.get(result.status, ""))
    line.append(result.name)
    if result.detail:
        line.append(f"  {result.detail}")
    return line


def _cmd_promote_build(args: argparse.Namespace) -> int:
    framework_root = resolve_framework_root(args.framework_root)
    source = _resolve_from(args.source, framework_root)
    dest = Path(args.dest).expanduser()
    console = Console()
    console.print(
        Text(f"Promoting {source} -> {dest}{' (dry run)' if args.dry_run else ''}"),
        soft_wrap=True,
    )

    def show(result: StepResult) -> None:
        console.print(_step_line(result), soft_wrap=True)

    result = promote(
        source,
        dest,
        dry_run=args.dry_run,
        stop_after=args.stop_after,
        resume_from=args.resume_from,
        on_step=show,
        parent=framework_root,
    )
    if result.success:
        label = "dry run complete" if result.dry_run else "promotion complete"
        console.print(Text(f"{label} — {dest}"), soft_wrap=True)
        return 0
    failed = next(s.name for s in result.steps if s.status == FAIL)
    console.print(Text(f"promotion FAILED at {failed}", style="red"), soft_wrap=True)
    console.print(Text(f"re-enter with --resume-from {failed}"), soft_wrap=True)
    return 2


def _publish_cell(publish: bool | str | None) -> Text:
    if publish is True:
        return Text("yes")
    if publish is False:
        return Text("no")
    if publish is None:
        return Text("—")
    return Text(f'"{publish}"')


def _render_asset_tables(console: Console, report: AssetReport) -> None:
    rules = Table()
    for column in ("#", "Paths", "Promote", "Source", "Publish", "Matched", "Reason"):
        rules.add_column(column)
    for rule in report.rules:
        rules.add_row(
            Text(str(rule.index)),
            Text("\n".join(rule.paths)),
            Text(rule.promote),
            Text(rule.source),
            _publish_cell(rule.publish),
            Text(str(len(report.matches[rule.index]))),
            Text(rule.reason),
        )
    console.print(rules)

    if report.has_findings:
        findings = Table()
        for column in ("Finding", "Subject", "Detail"):
            findings.add_column(column)
        for finding in report.findings:
            findings.add_row(Text(finding.kind), Text(finding.subject), Text(finding.detail))
        console.print(findings)


def _render_asset_summary(console: Console, report: AssetReport) -> None:
    console.print(
        Text(
            f"{report.tracked} tracked path(s), {len(report.rules)} rule(s), "
            f"{len(report.findings)} finding(s)."
        ),
        soft_wrap=True,
    )


def _render_carry_group(console: Console, label: str, paths: list[str]) -> None:
    if not paths:
        return
    console.print(Text(f"{label} ({len(paths)})"), soft_wrap=True)
    for path in paths[:_CARRY_PREVIEW_LIMIT]:
        console.print(Text(f"  {path}"), soft_wrap=True)
    if len(paths) > _CARRY_PREVIEW_LIMIT:
        console.print(Text(f"  … +{len(paths) - _CARRY_PREVIEW_LIMIT} more"), soft_wrap=True)


def _render_carry(console: Console, plan: CarryPlan, source: Path) -> None:
    console.print(Text(f"Carry preview — into a parent carved from {source}"), soft_wrap=True)
    console.print(Text(plan.summary()), soft_wrap=True)
    groups = (
        ("carry", plan.carry),
        ("archive", plan.archive),
        ("drop", plan.drop),
        ("exclude", plan.exclude),
        ("remove", plan.remove),
        ("parent wins", plan.parent_wins),
        ("build kept", plan.build_kept),
        ("case collisions", [f"{p} / {o}" for p, o in plan.case_collisions]),
    )
    for label, paths in groups:
        _render_carry_group(console, label, paths)


def _cmd_promote_assets(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    report = check_assets(root)
    console = Console()
    raw_source = getattr(args, "source", None)
    if report.has_findings:
        _render_asset_tables(console, report)
        _render_asset_summary(console, report)
        console.print(Text("assets FAILED", style="red"))
        return 2
    plan = None
    if raw_source is not None:
        # Planned before anything prints: an error here reaches `main` with nothing on stdout.
        source = _resolve_from(raw_source, root)
        plan = plan_carry(
            root,
            load_manifest(root),
            tracked_paths(root),
            source,
            carved_paths(source),
            other_file=carved_file(source),
        )
    _render_asset_tables(console, report)
    if plan is not None:
        _render_carry(console, plan, source)
    _render_asset_summary(console, report)
    console.print(Text("assets PASSED", style="green"))
    return 0


_CITED_FROM_LIMIT = 3


def _cited_from(occurrences: list) -> Text:
    shown = [f"{r.source_file}:{r.lineno}" for r in occurrences[:_CITED_FROM_LIMIT]]
    if len(occurrences) > _CITED_FROM_LIMIT:
        shown.append(f"+{len(occurrences) - _CITED_FROM_LIMIT} more")
    return Text(", ".join(shown))


def _render_references(console: Console, report: ReferenceReport) -> None:
    grouped: dict[tuple[str, str], list] = {}
    for ref in report.of_kind("path", "name", "link"):
        grouped.setdefault((ref.kind, ref.target), []).append(ref)
    if grouped:
        table = Table()
        for column in ("Kind", "Target", "Citations", "Cited from"):
            table.add_column(column)
        for (kind, target), occurrences in sorted(
            grouped.items(), key=lambda item: (-len(item[1]), item[0])
        ):
            table.add_row(
                Text(kind), Text(target), Text(str(len(occurrences))), _cited_from(occurrences)
            )
        console.print(table)

    per_file: dict[str, int] = {}
    for ref in report.of_kind("memory"):
        per_file[ref.source_file] = per_file.get(ref.source_file, 0) + 1
    if per_file:
        memory = Table()
        memory.add_column(Text("File with memory [[links]]"))
        memory.add_column(Text("Citations"))
        for source_file, count in sorted(per_file.items(), key=lambda item: (-item[1], item[0])):
            memory.add_row(Text(source_file), Text(str(count)))
        console.print(memory)

    console.print(Text(report.summary()), soft_wrap=True)


def _cmd_promote_refs(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    report = find_dangling(root)  # a tree with no .git raises into `main`'s error boundary
    _render_references(Console(), report)
    return 0


def _render_same_name(console: Console, report: SameNameReport) -> None:
    console.print(
        Text(f"Same-named tests — {report.parent_root} against {report.build_root}"),
        soft_wrap=True,
    )
    if report.differing:
        table = Table()
        for column in ("File", "Test", "Parent line", "Build line"):
            table.add_column(column)
        for row in report.differing:
            table.add_row(
                Text(row.path, no_wrap=False),
                Text(row.name, no_wrap=False),
                Text(str(row.parent_line)),
                Text(str(row.build_line)),
            )
        console.print(table)
    for path in report.unparsed:
        console.print(Text(f"not parsed: {path}"), soft_wrap=True)
    console.print(Text(report.summary()), soft_wrap=True)


def _cmd_promote_tests(args: argparse.Namespace) -> int:
    parent_root = resolve_framework_root(args.framework_root)
    build_root = parent_root / "data" / args.build
    report = find_same_name_tests(parent_root, build_root)  # a missing build raises into `main`
    _render_same_name(Console(), report)
    return 0


# ---------------------------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------------------------


def _add_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--build", default=None, help="the build under data/ to scan (default: the framework root)"
    )
    parser.add_argument(
        "--tier2",
        action="store_true",
        default=False,
        help="also list Tier 2 symbol leads (informational)",
    )


def register(registry: CommandRegistry) -> None:
    group = registry.group("promote", help=_PROMOTE_HELP)
    gaps = group.command(
        "gaps",
        help="report parent-source literals the directives never state (always exits 0)",
        handler=_cmd_promote_gaps,
    )
    _add_flags(gaps)
    check = group.command(
        "check",
        help="the promotion gate: exit 2 when an unreviewed gap remains",
        handler=_cmd_promote_check,
    )
    _add_flags(check)
    build = group.command(
        "build",
        help="promote a build into a new parent framework ($0)",
        handler=_cmd_promote_build,
    )
    build.add_argument(
        "--from",
        dest="source",
        required=True,
        help="the build: a path, or a build's name under <framework root>/data/",
    )
    build.add_argument("--to", dest="dest", required=True, help="the destination path")
    build.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="run the read-only steps and list the rest as PLANNED",
    )
    build.add_argument(
        "--stop-after", default=None, help="stop after this step or phase (the last match)"
    )
    build.add_argument(
        "--resume-from", default=None, help="start at this step or phase (the first match)"
    )
    assets = group.command(
        "assets",
        help="check hard-asset manifest rules and coverage ($0)",
        handler=_cmd_promote_assets,
    )
    assets.add_argument(
        "--from",
        dest="source",
        default=None,
        help="preview the carry from this build: a path, or a build's name under "
        "<framework root>/data/",
    )
    group.command(
        "refs",
        help="report dangling Markdown citations and memory links ($0)",
        handler=_cmd_promote_refs,
    )
    tests = group.command(
        "tests",
        help="report same-named tests whose bodies differ ($0)",
        handler=_cmd_promote_tests,
    )
    tests.add_argument(
        "--build", required=True, type=str, help="the build under data/ to compare against"
    )
