"""The `promote` command group: `gaps` and `check`, and the renderer of the promotion-gap report.

Every dynamic value (a path, a scope, a constant, a missing literal, a reason) reaches `rich` as
`Text`, never inside a markup string.
"""

import argparse
import os
from pathlib import Path

from rich.console import Console
from rich.table import Table
from rich.text import Text

from delta_console.assets import PUBLISH_PLAN, AssetReport, CarryPlan, check_assets, plan_carry, tracked_paths
from delta_console.cli import CommandRegistry, resolve_framework_root
from delta_console.promotion import PromotionGapReport, build_report
from delta_console.promote_build import carved_file, carved_paths, promote
from delta_console.references import ReferenceReport, find_dangling
from delta_console.same_name_tests import find_same_name_tests
from delta_console.steps import FAIL, PASS, PLANNED, SKIP, StepResult

_GROUP_HELP = (
    "promotion: the gap report and gate, the executor, and the hard-asset, reference and "
    "same-named test reports ($0)"
)
_VERDICT_STYLE = {"COVERED": "green", "GAP": "red", "PARTIAL": "yellow"}
_STATUS_STYLE = {PASS: "green", FAIL: "red", SKIP: "dim", PLANNED: "cyan"}


def _console() -> Console:
    return Console(emoji=False, highlight=False)


def _render_header(console: Console, report: PromotionGapReport) -> None:
    console.print(Text(f"Promotion gaps — scanned {report.tree_root}"), soft_wrap=True)
    if report.prose_root is not None and report.prose_root != report.tree_root:
        console.print(
            Text(f"directives and promotion-gaps.toml from {report.prose_root}"), soft_wrap=True
        )


def _render_findings(console: Console, report: PromotionGapReport) -> None:
    table = Table()
    table.add_column("Constant / Scope", overflow="fold")
    table.add_column("File:Line", overflow="fold")
    table.add_column("Kind", no_wrap=True)
    table.add_column("Verdict", no_wrap=True)
    table.add_column("Missing literal(s)", overflow="fold")
    suppressed = 0
    for gap in report.constants:
        verdict = gap.verdict
        if verdict == "COVERED":
            continue
        label = verdict
        if gap.suppressed:
            label = f"{verdict} (suppressed)"
            suppressed += 1
        table.add_row(
            Text(gap.name),
            Text(f"{gap.source_file}:{gap.lineno}"),
            Text(gap.kind),
            Text(label, style=_VERDICT_STYLE[verdict]),
            Text("\n".join(gap.missing)),
        )
    console.print(table)
    console.print(Text(f"{len(report.gaps)} gating finding(s), {suppressed} suppressed."))


def _render_symbols(console: Console, report: PromotionGapReport) -> None:
    console.print(Text("Tier 2 — symbol leads", style="bold"))
    console.print(
        Text("A lead generator: a symbol the directives never name. It never gates."), soft_wrap=True
    )
    table = Table()
    table.add_column("Symbol")
    table.add_column("File:Line")
    table.add_column("Kind", no_wrap=True)
    for lead in report.symbols:
        table.add_row(Text(lead.name), Text(f"{lead.source_file}:{lead.lineno}"), Text(lead.kind))
    console.print(table)


def _render(report: PromotionGapReport, *, tier2: bool) -> Console:
    console = _console()
    _render_header(console, report)
    _render_findings(console, report)
    if tier2:
        _render_symbols(console, report)
    return console


def _cmd_promote_gaps(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    report = build_report(root, build=args.build)
    _render(report, tier2=args.tier2)
    return 0


def _cmd_promote_check(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    report = build_report(root, build=args.build)
    console = _render(report, tier2=args.tier2)
    if report.has_findings:
        console.print(
            Text(
                f"check FAILED — {len(report.gaps)} unreviewed promotion gap(s). Cover each "
                "literal in a directive, or allow it with a reason in promotion-gaps.toml.",
                style="red",
            ),
            soft_wrap=True,
        )
        return 2
    console.print(Text("check PASSED — no unreviewed promotion gaps.", style="green"))
    return 0


def _resolve_source(value: str, root: Path) -> Path:
    """A value with a separator, a `~` or an absolute path is a path; a bare name is `data/<name>`."""
    if "/" in value or value.startswith("~") or os.path.isabs(value):
        return Path(value).expanduser()
    return root / "data" / value


def _cmd_promote_build(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    source = _resolve_source(args.from_, root)
    dest = Path(args.to).expanduser()
    console = _console()

    def render_step(step: StepResult) -> None:
        line = Text(f"{step.status:<8}", style=_STATUS_STYLE.get(step.status, ""))
        line.append(step.name)
        if step.detail:
            line.append(f"  {step.detail}")
        console.print(line, soft_wrap=True)

    mode = " (dry run)" if args.dry_run else ""
    console.print(Text(f"promote build{mode}: {source} -> {dest}"), soft_wrap=True)
    result = promote(
        source,
        dest,
        dry_run=args.dry_run,
        stop_after=args.stop_after,
        resume_from=args.resume_from,
        on_step=render_step,
        parent=root,
    )
    if result.success:
        return 0
    failed = next(s.name for s in result.steps if s.status == FAIL)
    console.print(
        Text(
            f"promote build FAILED at {failed}. Fix the cause, then re-enter with "
            f"--resume-from {failed}",
            style="red",
        ),
        soft_wrap=True,
    )
    return 2


def _publish_label(publish: bool | str | None) -> str:
    if publish is True:
        return "yes"
    if publish is False:
        return "no"
    if publish == PUBLISH_PLAN:
        return '"plan"'
    return "—"


def _render_asset_tables(console: Console, report: AssetReport) -> None:
    rules = Table()
    for name in ("#", "Paths", "Promote", "Source", "Publish", "Matched", "Reason"):
        rules.add_column(name, overflow="fold")
    for rule in report.rules:
        rules.add_row(
            Text(str(rule.index)),
            Text("\n".join(rule.paths)),
            Text(rule.promote),
            Text(rule.source),
            Text(_publish_label(rule.publish)),
            Text(str(len(report.matches[rule.index]))),
            Text(rule.reason),
        )
    console.print(rules)
    if report.has_findings:
        findings = Table()
        for name in ("Finding", "Subject", "Detail"):
            findings.add_column(name, overflow="fold")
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


def _render_assets(console: Console, report: AssetReport) -> None:
    _render_asset_tables(console, report)
    _render_asset_summary(console, report)


_PREVIEW_BUCKETS = (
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


def _render_preview(console: Console, source: Path, plan: CarryPlan) -> None:
    console.print(Text(f"Carry preview — into a parent carved from {source}"), soft_wrap=True)
    console.print(Text(plan.summary()), soft_wrap=True)
    for name in _PREVIEW_BUCKETS:
        items = getattr(plan, name)
        if not items:
            continue
        console.print(Text(f"{name}: {len(items)}"), soft_wrap=True)
        for item in items[:_PREVIEW_LIMIT]:
            label = " vs ".join(item) if isinstance(item, tuple) else item
            console.print(Text(f"  - {label}"), soft_wrap=True)
        if len(items) > _PREVIEW_LIMIT:
            console.print(Text(f"  … +{len(items) - _PREVIEW_LIMIT} more"), soft_wrap=True)


def _cmd_promote_assets(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    report = check_assets(root)
    console = _console()
    source = None
    plan = None
    if args.from_ is not None and not report.has_findings:
        # Computed before anything prints: a preview that raises reaches `main`'s boundary alone.
        source = _resolve_source(args.from_, root)
        plan = plan_carry(
            root,
            report.rules,
            tracked_paths(root),
            source,
            carved_paths(source),
            other_file=carved_file(source),
        )
    _render_asset_tables(console, report)
    if plan is not None:
        _render_preview(console, source, plan)
    _render_asset_summary(console, report)
    if report.has_findings:
        console.print(Text("assets FAILED", style="red"))
        return 2
    console.print(Text("assets PASSED", style="green"))
    return 0


_CITED_FROM_LIMIT = 3


def _render_references(console: Console, report: ReferenceReport) -> None:
    sites: dict[tuple[str, str], list[str]] = {}
    for ref in report.of_kind("path", "name", "link"):
        sites.setdefault((ref.kind, ref.target), []).append(f"{ref.source_file}:{ref.lineno}")
    if sites:
        table = Table()
        table.add_column("Kind", no_wrap=True)
        table.add_column("Target", overflow="fold")
        table.add_column("Citations", no_wrap=True)
        table.add_column("Cited from", overflow="fold")
        for (kind, target), cited in sorted(sites.items(), key=lambda item: (-len(item[1]), item[0])):
            shown = cited[:_CITED_FROM_LIMIT]
            if len(cited) > _CITED_FROM_LIMIT:
                shown.append(f"+{len(cited) - _CITED_FROM_LIMIT} more")
            table.add_row(Text(kind), Text(target), Text(str(len(cited))), Text("\n".join(shown)))
        console.print(table)
    links: dict[str, int] = {}
    for ref in report.of_kind("memory"):
        links[ref.source_file] = links.get(ref.source_file, 0) + 1
    if links:
        table = Table()
        table.add_column(Text("File with memory [[links]]"), overflow="fold")
        table.add_column("Links", no_wrap=True)
        for file, count in sorted(links.items(), key=lambda item: (-item[1], item[0])):
            table.add_row(Text(file), Text(str(count)))
        console.print(table)
    console.print(Text(report.summary()), soft_wrap=True)


def _cmd_promote_refs(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    _render_references(_console(), find_dangling(root))
    return 0


def _cmd_promote_tests(args: argparse.Namespace) -> int:
    framework_root = resolve_framework_root(args.framework_root)
    parent_root = framework_root
    build_root = framework_root / "data" / args.build
    report = find_same_name_tests(parent_root, build_root)
    console = _console()
    console.print(Text(f"Same-named tests — {parent_root} against {build_root}"), soft_wrap=True)
    if report.differing:
        table = Table()
        table.add_column("File", overflow="fold")
        table.add_column("Test", overflow="fold")
        table.add_column("Parent line", no_wrap=True)
        table.add_column("Build line", no_wrap=True)
        for row in report.differing:
            table.add_row(
                Text(row.path), Text(row.name), Text(str(row.parent_line)), Text(str(row.build_line))
            )
        console.print(table)
    for path in report.unparsed:
        console.print(Text(f"not parsed: {path}"), soft_wrap=True)
    console.print(Text(report.summary()), soft_wrap=True)
    return 0


def _add_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--build", type=str, default=None, help="build name under data/")
    parser.add_argument(
        "--tier2", action="store_true", default=False, help="also list the Tier 2 symbol leads"
    )


def register(registry: CommandRegistry) -> None:
    group = registry.group("promote", help=_GROUP_HELP)
    group.command(
        "refs",
        help="report dangling documentation citations and memory wikilinks ($0)",
        handler=_cmd_promote_refs,
    )
    gaps = group.command(
        "gaps", help="report the promotion gaps ($0, always exit 0)", handler=_cmd_promote_gaps
    )
    _add_options(gaps)
    check = group.command(
        "check", help="gate: exit 2 on an unreviewed promotion gap ($0)", handler=_cmd_promote_check
    )
    _add_options(check)
    build_cmd = group.command(
        "build",
        help="carve a completed build into a new parent framework ($0)",
        handler=_cmd_promote_build,
    )
    build_cmd.add_argument("--from", dest="from_", required=True, type=str, help="the build: a name under data/, or a path")
    build_cmd.add_argument("--to", required=True, type=str, help="the new parent's directory")
    build_cmd.add_argument(
        "--dry-run", action="store_true", default=False, help="plan the steps; run the read-only ones"
    )
    build_cmd.add_argument("--stop-after", type=str, default=None, help="last step or phase to run")
    build_cmd.add_argument("--resume-from", type=str, default=None, help="first step or phase to run")
    assets_cmd = group.command(
        "assets", help="check hard-asset manifest coverage ($0)", handler=_cmd_promote_assets
    )
    assets_cmd.add_argument(
        "--from",
        dest="from_",
        type=str,
        default=None,
        help="preview carry into a parent carved from <build>",
    )
    tests_cmd = group.command(
        "tests",
        help="report-only comparison of same-named tests whose bodies differ ($0)",
        handler=_cmd_promote_tests,
    )
    tests_cmd.add_argument("--build", required=True, type=str, help="build name under data/")
