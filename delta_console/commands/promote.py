"""DeltaConsolePromote's commands: the `promote` group, its leaves, handlers and renderers (§4.1).

`promote gaps` reports the promotion gaps the detector (`delta_console.promotion`) finds;
`promote check` renders the same report and gates on it. `promote build` runs the promotion
executor (`delta_console.promote_build`), rendering each step as it ends. `promote assets` checks
the parent's hard-asset manifest (`delta_console.assets`) and, with `--from <build>`, previews the
carry into a parent carved from that build. `promote refs` lists the tree's dangling documentation
citations and memory links (`delta_console.references`); it is report-only. `promote tests` lists the
same-named tests whose body a build changed (`delta_console.same_name_tests`); it is report-only
too, and always exits 0. Every data value reaches
Rich as a `Text`, so a bracket in a path or a literal is never read as markup (§5.4).
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from rich.console import Console
from rich.table import Table
from rich.text import Text

from delta_console.assets import (
    PUBLISH_PLAN,
    AssetReport,
    CarryPlan,
    check_assets,
    load_manifest,
    plan_carry,
    tracked_paths,
)
from delta_console.cli import resolve_framework_root
from delta_console.promote_build import carved_file, carved_paths, promote
from delta_console.promotion import PromotionGapReport, build_report
from delta_console.references import ReferenceReport, find_dangling
from delta_console.same_name_tests import SameNameReport, find_same_name_tests
from delta_console.steps import FAIL, PASS, PLANNED, SKIP, StepResult

_GROUP_HELP = (
    "promotion: the gap report and gate, the executor, and the hard-asset, reference and "
    "same-named test reports ($0)"
)
_VERDICT_STYLES = {"GAP": "red", "PARTIAL": "yellow", "COVERED": "green"}
_STEP_STYLES = {PASS: "green", FAIL: "red", SKIP: "dim", PLANNED: "cyan"}
_PREVIEW_LIMIT = 20
_CITED_FROM_LIMIT = 3
_MEMORY_HEADER = "File with memory [[links]]"


# --------------------------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------------------------


def _heading(report: PromotionGapReport) -> Text:
    heading = Text("promotion gaps — ")
    heading.append(str(report.tree_root))
    if report.prose_root is not None and report.prose_root != report.tree_root:
        heading.append(" (directives and promotion-gaps.toml from ")
        heading.append(str(report.prose_root))
        heading.append(")")
    return heading


def _render_report(console: Console, report: PromotionGapReport, *, tier2: bool) -> None:
    rows = [gap for gap in report.constants if gap.verdict in ("GAP", "PARTIAL")]
    console.print(_heading(report), soft_wrap=True)  # its own line: a table title wraps at the table's width
    table = Table()
    for column in ("Constant / Scope", "File:Line", "Kind", "Verdict", "Missing literal(s)"):
        table.add_column(column)
    for gap in rows:
        verdict = gap.verdict
        label = f"{verdict} (suppressed)" if gap.suppressed else verdict
        table.add_row(
            Text(gap.name),
            Text(f"{gap.source_file}:{gap.lineno}"),
            Text(gap.kind),
            Text(label, style=_VERDICT_STYLES[verdict]),
            Text("\n".join(gap.missing)),
        )
    console.print(table)
    suppressed = sum(1 for gap in rows if gap.suppressed)
    console.print(Text(f"{len(report.gaps)} gating finding(s), {suppressed} suppressed."))

    if tier2:
        console.print(Text("Tier 2 — symbol leads"))
        leads = Table()
        for column in ("Symbol", "File:Line", "Kind"):
            leads.add_column(column)
        for lead in report.symbols:
            leads.add_row(
                Text(lead.name), Text(f"{lead.source_file}:{lead.lineno}"), Text(lead.kind)
            )
        console.print(leads)


def _report(args: argparse.Namespace, console: Console) -> PromotionGapReport:
    root = resolve_framework_root(getattr(args, "framework_root", None))
    report = build_report(root, build=args.build)
    _render_report(console, report, tier2=args.tier2)
    return report


def _render_step(console: Console, step: StepResult) -> None:
    line = Text(f"{step.status:<7}", style=_STEP_STYLES.get(step.status, ""))
    line.append(f" {step.name}")
    if step.detail:
        line.append(" — ")
        line.append(step.detail)
    console.print(line, soft_wrap=True)


def _publish_cell(publish: bool | str | None) -> str:
    if publish is True:
        return "yes"
    if publish is False:
        return "no"
    if publish == PUBLISH_PLAN:
        return PUBLISH_PLAN
    return "—"


def _render_asset_tables(console: Console, report: AssetReport) -> None:
    heading = Text("hard assets — ")
    heading.append(str(report.tree_root))
    console.print(heading, soft_wrap=True)
    rules = Table()
    for column in ("#", "Paths", "Promote", "Source", "Publish", "Matched", "Reason"):
        rules.add_column(column)
    for rule in report.rules:
        rules.add_row(
            Text(str(rule.index)),
            Text("\n".join(rule.paths)),
            Text(rule.promote),
            Text(rule.source),
            Text(_publish_cell(rule.publish)),
            Text(str(len(report.matches[rule.index]))),
            Text(rule.reason),
        )
    console.print(rules)
    if report.has_findings:
        findings = Table()
        for column in ("Finding", "Subject", "Detail"):
            findings.add_column(column)
        for finding in report.findings:
            findings.add_row(
                Text(finding.kind, style="red"), Text(finding.subject), Text(finding.detail)
            )
        console.print(findings)


def _render_asset_summary(console: Console, report: AssetReport) -> None:
    console.print(
        Text(
            f"{report.tracked} tracked path(s), {len(report.rules)} rule(s), "
            f"{len(report.findings)} finding(s)."
        )
    )


def _render_assets(console: Console, report: AssetReport) -> None:
    _render_asset_tables(console, report)
    _render_asset_summary(console, report)


def _render_preview(console: Console, source: Path, plan: CarryPlan) -> None:
    heading = Text("Carry preview — into a parent carved from ")
    heading.append(str(source))
    console.print(heading, soft_wrap=True)
    console.print(Text(plan.summary()), soft_wrap=True)
    groups = [
        ("carry", plan.carry),
        ("archive", plan.archive),
        ("drop", plan.drop),
        ("exclude", plan.exclude),
        ("remove", plan.remove),
        ("parent wins", plan.parent_wins),
        ("build kept", plan.build_kept),
        ("case collisions", [f"{path} ↔ {other}" for path, other in plan.case_collisions]),
    ]
    for name, items in groups:
        if not items:
            continue
        console.print(Text(f"{name} ({len(items)}):"))
        for item in items[:_PREVIEW_LIMIT]:
            console.print(Text(f"  {item}"), soft_wrap=True)
        if len(items) > _PREVIEW_LIMIT:
            console.print(Text(f"  … +{len(items) - _PREVIEW_LIMIT} more"))


def _render_dangling(console: Console, report: ReferenceReport) -> None:
    groups: dict[tuple[str, str], list[str]] = {}
    for ref in report.of_kind("path", "name", "link"):
        groups.setdefault((ref.kind, ref.target), []).append(f"{ref.source_file}:{ref.lineno}")
    if not groups:
        return
    table = Table()
    for column in ("Kind", "Target", "Citations", "Cited from"):
        table.add_column(column)
    for (kind, target), sites in sorted(groups.items(), key=lambda item: (-len(item[1]), item[0])):
        shown = sites[:_CITED_FROM_LIMIT]
        if len(sites) > _CITED_FROM_LIMIT:
            shown = [*shown, f"+{len(sites) - _CITED_FROM_LIMIT} more"]
        table.add_row(Text(kind), Text(target), Text(str(len(sites))), Text(", ".join(shown)))
    console.print(table)


def _render_memory(console: Console, report: ReferenceReport) -> None:
    counts: dict[str, int] = {}
    for ref in report.of_kind("memory"):
        counts[ref.source_file] = counts.get(ref.source_file, 0) + 1
    if not counts:
        return
    console.print(Text(_MEMORY_HEADER))
    table = Table()
    for column in ("File", "Links"):
        table.add_column(column)
    for source_file, count in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
        table.add_row(Text(source_file), Text(str(count)))
    console.print(table)


def _render_references(console: Console, report: ReferenceReport) -> None:
    _render_dangling(console, report)
    _render_memory(console, report)
    console.print(Text(report.summary()))


def _render_same_name(console: Console, report: SameNameReport) -> None:
    heading = Text("Same-named tests — ")
    heading.append(str(report.parent_root))
    heading.append(" against ")
    heading.append(str(report.build_root))
    console.print(heading, soft_wrap=True)
    if report.differing:
        table = Table()
        for column in ("File", "Test", "Parent line", "Build line"):
            table.add_column(column)
        for test in report.differing:
            table.add_row(
                Text(test.path),
                Text(test.name),
                Text(str(test.parent_line)),
                Text(str(test.build_line)),
            )
        console.print(table)
    for path in report.unparsed:
        notice = Text("not parsed: ")
        notice.append(path)
        console.print(notice, soft_wrap=True)
    console.print(Text(report.summary()), soft_wrap=True)


# --------------------------------------------------------------------------------------------
# Handlers
# --------------------------------------------------------------------------------------------


def _cmd_promote_gaps(args: argparse.Namespace) -> int:
    _report(args, Console(highlight=False))
    return 0


def _cmd_promote_check(args: argparse.Namespace) -> int:
    console = Console(highlight=False)
    report = _report(args, console)
    if report.has_findings:
        console.print(
            Text(
                f"check FAILED — {len(report.gaps)} unreviewed promotion gap(s). State each "
                "literal in the directives, or allowlist its name in promotion-gaps.toml with "
                "the reason it was reviewed.",
                style="red",
            )
        )
        return 2
    console.print(Text("check PASSED — no unreviewed promotion gaps.", style="green"))
    return 0


def _build_source(framework_root: Path, raw: str) -> Path:
    """A `--from` holding a separator, `~` or an absolute path is a path; else `data/<name>`."""
    if "/" in raw or raw.startswith("~") or os.path.isabs(raw):
        return Path(raw).expanduser()
    return framework_root / "data" / raw


def _cmd_promote_build(args: argparse.Namespace) -> int:
    console = Console(highlight=False)
    framework_root = resolve_framework_root(getattr(args, "framework_root", None))
    source = _build_source(framework_root, vars(args)["from"])
    dest = Path(args.to).expanduser()

    heading = Text("promote build — ")
    heading.append(str(source))
    heading.append(" → ")
    heading.append(str(dest))
    if args.dry_run:
        heading.append(" (dry run)")
    console.print(heading, soft_wrap=True)

    result = promote(
        source,
        dest,
        dry_run=args.dry_run,
        stop_after=args.stop_after,
        resume_from=args.resume_from,
        on_step=lambda step: _render_step(console, step),
        parent=framework_root,
    )
    if not result.success:
        failed = next(step for step in result.steps if step.status == FAIL)
        message = Text(f"promote FAILED at {failed.name}: ", style="red")
        message.append(failed.detail)
        console.print(message, soft_wrap=True)
        console.print(
            Text(f"fix the cause, then re-enter with --resume-from {failed.name}"),
            soft_wrap=True,
        )
        return 2
    if args.dry_run:
        console.print(Text("dry run complete — nothing written.", style="cyan"))
    else:
        done = Text("promoted — ", style="green")
        done.append(str(dest))
        console.print(done, soft_wrap=True)
    return 0


def _cmd_promote_assets(args: argparse.Namespace) -> int:
    console = Console(highlight=False)
    framework_root = resolve_framework_root(getattr(args, "framework_root", None))
    raw_from = vars(args).get("from")
    report = check_assets(framework_root)
    if raw_from is None or report.has_findings:
        _render_assets(console, report)
        if report.has_findings:
            console.print(Text("assets FAILED", style="red"))
            return 2
        console.print(Text("assets PASSED", style="green"))
        return 0

    # The plan comes first: a preview that raises reaches `main`, with nothing printed.
    source = _build_source(framework_root, raw_from).expanduser().resolve()
    plan = plan_carry(
        framework_root,
        load_manifest(framework_root),
        tracked_paths(framework_root),
        source,
        carved_paths(source),
        other_file=carved_file(source),
    )
    _render_asset_tables(console, report)
    _render_preview(console, source, plan)
    _render_asset_summary(console, report)
    console.print(Text("assets PASSED", style="green"))
    return 0


def _cmd_promote_refs(args: argparse.Namespace) -> int:
    console = Console(highlight=False)
    root = resolve_framework_root(getattr(args, "framework_root", None))
    report = find_dangling(root)
    _render_references(console, report)
    return 0


def _cmd_promote_tests(args: argparse.Namespace) -> int:
    console = Console(highlight=False)
    framework_root = resolve_framework_root(getattr(args, "framework_root", None))
    report = find_same_name_tests(framework_root, framework_root / "data" / args.build)
    _render_same_name(console, report)
    return 0


# --------------------------------------------------------------------------------------------
# Registration
# --------------------------------------------------------------------------------------------


def _add_report_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--build", default=None, help="the build under data/ to scan (default: the framework root)"
    )
    parser.add_argument(
        "--tier2", action="store_true", default=False, help="also list Tier 2 symbol leads"
    )


def register(registry) -> None:
    group = registry.group("promote", help=_GROUP_HELP)
    gaps = group.command("gaps", help="inspect promotion gaps ($0)", handler=_cmd_promote_gaps)
    _add_report_flags(gaps)
    check = group.command(
        "check", help="gate on unreviewed promotion gaps ($0)", handler=_cmd_promote_check
    )
    _add_report_flags(check)
    build = group.command(
        "build",
        help="promote a completed build into a new parent ($0)",
        handler=_cmd_promote_build,
    )
    build.add_argument(
        "--from", required=True, metavar="<build>", help="the build: a name under data/, or a path"
    )
    build.add_argument("--to", required=True, metavar="<dest>", help="the new parent's path")
    build.add_argument(
        "--dry-run", action="store_true", default=False, help="plan; run only read-only steps"
    )
    build.add_argument(
        "--stop-after", type=str, default=None, metavar="<s>", help="the last step or phase to run"
    )
    build.add_argument(
        "--resume-from", type=str, default=None, metavar="<s>", help="the first step or phase to run"
    )
    assets = group.command(
        "assets", help="check the parent's hard-asset manifest ($0)", handler=_cmd_promote_assets
    )
    assets.add_argument(
        "--from",
        default=None,
        metavar="<build>",
        help="preview the carry into a parent carved from this build: a name under data/, or a path",
    )
    group.command(
        "refs",
        help="list dangling documentation citations and memory links ($0)",
        handler=_cmd_promote_refs,
    )
    tests = group.command(
        "tests",
        help="list same-named tests whose body a build changed ($0)",
        handler=_cmd_promote_tests,
    )
    tests.add_argument(
        "--build", default=None, metavar="<name>", help="the build under data/ (required)"
    )
    tests.set_defaults(build_required=True)  # `main` refuses a missing --build, as for every leaf
