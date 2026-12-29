"""The release commands: `promote satellite`, `promote records`, `promote release` and `promote
publish` for a satellite, and `promote framework` for a framework repository.

Only `promote framework` installs or runs a container, nothing runs a suite, and only `promote
publish` pushes.
"""

import argparse
import subprocess
import sys
from pathlib import Path

from rich.console import Console
from rich.text import Text

from delta_console.cli import CommandRegistry, resolve_framework_root
from delta_console.inplace import plan_framework_promotion, promote_framework
from delta_console.satellite import (
    PLAN_SOURCE_TRAILER,
    BuildRecords,
    DocsRelease,
    Publish,
    Release,
    SatellitePromotion,
    apply_docs_release,
    apply_promotion,
    apply_publish,
    apply_records,
    apply_release,
    load_satellite_manifest,
    plan_docs_release,
    plan_promotion,
    plan_publish,
    plan_records_commit,
    plan_release,
)
from delta_console.steps import FAIL, PASS, StepResult

_GIT_TIMEOUT = 60
_DRY_RUN = "dry run — nothing written"


def _satellite_repo(repo: Path | None) -> Path:
    """`--repo`, else the top level of the repository holding the current directory."""
    if repo is not None:
        return Path(repo).resolve()
    result = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT,
    )
    if result.returncode != 0:
        raise ValueError(f"no --repo, and not inside a git repository: {result.stderr.strip()}")
    return Path(result.stdout.rstrip("\n")).resolve()


def _line(text: str) -> None:
    # Text is never read as markup, and a soft-wrapped line is never broken.
    Console().print(Text(text), soft_wrap=True)


def _render_records(records: BuildRecords) -> None:
    _line(f"Records: {records.summary()}")
    for file in records.added:
        _line(f"  record {file.path}")


def _render_promotion(plan: SatellitePromotion, branch: str) -> None:
    _line(f"Build: {plan.build}")
    _line(f"Repository: {plan.repo}")
    _line(f"Branch: {branch}")
    _line(f"Threshold: {plan.threshold} (the Operator's call)")
    _line(f"Build HEAD: {plan.build_head}")
    _line(f"Close packet: {plan.close_packet}")
    if plan.plan_source is not None:
        _line(f"plan source {plan.plan_source} ({PLAN_SOURCE_TRAILER})")
    else:
        _line(
            f"no {PLAN_SOURCE_TRAILER}: {plan.plan_source_why}; a release publishes the "
            'publish = "plan" paths as the promotion holds them'
        )
    triage = plan.triage()
    _line(f"Triage: {len(triage)} file(s) the carry deletes or replaces under build-owned paths")
    for line in triage:
        _line(line)
    if plan.untracked:
        _line(
            f"{len(plan.untracked)} untracked file(s) under repository-owned paths, never staged:"
        )
        for path in plan.untracked:
            _line(f"left untracked {path}")
    _line(f"carry: {plan.summary()}")
    if plan.records is not None:
        _render_records(plan.records)


def _confirm(plan: SatellitePromotion) -> None:
    if not sys.stdin.isatty():
        raise ValueError("Refusing to promote in a non-interactive environment without -y/--yes")
    try:
        answer = input(f"Promote {plan.build} into {plan.repo}? [y/N] ")
    except EOFError:
        answer = ""
    if answer.strip().lower() not in ("y", "yes"):
        raise ValueError("Aborted by user")


def handle_promote_satellite(args: argparse.Namespace) -> int:
    repo = _satellite_repo(args.repo)
    framework_root = resolve_framework_root(args.framework_root)
    plan = plan_promotion(framework_root, args.build, repo)
    _render_promotion(plan, load_satellite_manifest(repo).branch)
    if args.dry_run:
        _line(_DRY_RUN)
        return 0
    if not args.yes:
        _confirm(plan)
    _line(f"Committed: {apply_promotion(plan)}")
    _line(
        "Next: the satellite's own check on the promoted tree (its persona names it), then "
        f"deltactl promote release --tag <tag> --repo {repo}"
    )
    return 0


def handle_promote_records(args: argparse.Namespace) -> int:
    repo = _satellite_repo(args.repo)
    framework_root = resolve_framework_root(args.framework_root)
    plan = plan_records_commit(framework_root, args.build, repo)
    _line(f"Build: {plan.records.build}")
    _line(f"Repository: {repo}")
    _line(f"Working branch: {plan.branch}")
    _line(f"Close packet: {plan.close_packet}")
    _render_records(plan.records)
    if args.dry_run:
        _line(_DRY_RUN)
        return 0
    _line(f"Committed: {apply_records(plan)}")
    return 0


def _render_release(plan: Release) -> None:
    _line(f"Repository: {plan.repo}")
    _line(f"Tag: {plan.tag}")
    _line(f"Working branch: {plan.branch}")
    _line(f"Release branch: {plan.release}")
    _line(f"Commit: {plan.commit}")
    _line(f"Promotion commit: {plan.promotion} (build {plan.build})")
    _line(f"Published entries: {len(plan.entries)}")
    if plan.plan_source is not None:
        _line(
            f"{plan.plan_entries} of them from {PLAN_SOURCE_TRAILER} {plan.plan_source}, the "
            "commit the build was planned from"
        )
    if plan.plan_note:
        _line(plan.plan_note)
    _line(f"Release tip: {plan.tip or 'none: the first release'}")
    _line("Claims:")
    for line in plan.claims_unread:
        _line(line)
    for claim in plan.claims:
        _line(claim.render())
    _line(plan.claims_summary())


def _render_docs_release(plan: DocsRelease) -> None:
    _line(f"Repository: {plan.repo}")
    _line("Tag: none: a docs release")
    _line(f"Working branch: {plan.branch}")
    _line(f"Release branch: {plan.release}")
    _line(f"Commit: {plan.commit}")
    _line(f"Release tip: {plan.tip}")
    _line(f"Docs paths changed: {len(plan.changes)}")
    for change in plan.changes:
        _line(f"  {change.render()}")
    _line(f"Held for the next release: {len(plan.held) or 'none'}")
    for path in plan.held:
        _line(f"  {path}")
    _line("Claims:")
    for line in plan.claims_unread:
        _line(line)
    # A docs release with a claim is refused by the plan.
    _line("no references outside the published tree")


def handle_release(args: argparse.Namespace) -> int:
    repo = _satellite_repo(args.repo)
    if args.docs:
        docs = plan_docs_release(repo, commit=args.commit)
        _render_docs_release(docs)
        if args.dry_run:
            _line(_DRY_RUN)
            return 0
        sha = apply_docs_release(docs)
        _line(
            f"released the docs of {docs.commit[:12]} as {sha} on {docs.release}; no tag; "
            "nothing pushed"
        )
        return 0
    plan = plan_release(repo, tag=args.tag, commit=args.commit)
    _render_release(plan)
    if args.dry_run:
        _line(_DRY_RUN)
        return 0
    sha = apply_release(plan)
    _line(f"released {plan.tag} as {sha} on {plan.release}; nothing pushed")
    return 0


def _render_publish(plan: Publish) -> None:
    _line(f"Repository: {plan.repo}")
    _line(f"Remote: {plan.remote} ({plan.remote_url})")
    _line("Tag: none: the release branch alone" if plan.tag is None else f"Tag: {plan.tag}")
    _line(f"Release tip: {plan.tip}")
    _line(f"Remote branch {plan.published_branch}: now {plan.remote_branch or 'absent'}")
    if plan.tag is not None:
        _line(f"Tag object: {plan.tag_object}")
        _line(f"Remote tag: {plan.remote_tag or 'absent'}")


def _handle_publish(args: argparse.Namespace) -> int:
    repo = _satellite_repo(Path(args.repo) if args.repo else None)
    plan = plan_publish(repo, args.tag, args.remote)
    _render_publish(plan)
    if plan.published:
        held = "the release branch" if plan.tag is None else "both refs"
        _line(f"already published: {plan.remote} holds {held}; nothing pushed")
        return 0
    _line(f"push: {' '.join(plan.argv())}")
    if args.dry_run:
        _line("dry run — nothing pushed")
        return 0
    for ref, old, new in apply_publish(plan):
        _line(f"{ref}: {old or '(none)'} → {new}")
    if plan.tag is None:
        _line(f"published {plan.published_branch} to {plan.remote}; no tag")
    else:
        _line(f"published {plan.tag} to {plan.remote}")
    return 0


def _confirm_framework(build: str, root: Path) -> None:
    if not sys.stdin.isatty():
        raise ValueError("Refusing to promote in a non-interactive environment without -y")
    try:
        answer = input(f"Promote {build} into {root}? [y/N] ")
    except EOFError:
        answer = ""
    if answer.strip() not in ("y", "Y"):
        raise ValueError("Aborted by user")


def _render_step(step: StepResult) -> None:
    _line(f"{step.status} {step.name}  {step.detail}".rstrip())


def handle_promote_framework(args: argparse.Namespace) -> int:
    root = resolve_framework_root(args.framework_root)
    plan = None
    if args.resume_from is None:
        plan = plan_framework_promotion(root, args.build)
        _render_promotion(plan, load_satellite_manifest(root).branch)
    else:
        _line(f"resuming from {args.resume_from}: the plan and the refusals are not read again")
    if not (args.dry_run or args.yes):
        _confirm_framework(args.build, root)
    result = promote_framework(
        root,
        args.build,
        plan,
        dry_run=args.dry_run,
        stop_after=args.stop_after,
        resume_from=args.resume_from,
        on_step=_render_step,
    )
    if not result.success:
        failed = next(step.name for step in result.steps if step.status == FAIL)
        _line("promote FAILED: nothing is committed until seal:commit")
        if failed == "carve:write":
            _line(
                "--resume-from carve:write has no plan: restore the root (git status), then run "
                "again without it"
            )
        else:
            _line(f"fix the cause, then run again with --resume-from {failed}")
        return 2
    if args.dry_run:
        _line(_DRY_RUN)
    elif result.status_of("seal:commit") == PASS:
        _line(f"promoted {args.build} into {root} (trailer Promoted-Build: {args.build})")
        _line(
            "Next: the framework's own check on the promoted tree, then deltactl promote release "
            f"--tag <tag> --repo {root}"
        )
    else:
        _line(f"stopped after {args.stop_after}: nothing committed yet")
    return 0


def register(registry: CommandRegistry) -> None:
    group = registry.group("promote")
    satellite = group.command(
        "satellite",
        help="carry a closed build's build-owned paths into its satellite, as one commit ($0)",
        handler=handle_promote_satellite,
    )
    records = group.command(
        "records",
        help="commit a build's milestones and retrospective into its satellite ($0)",
        handler=handle_promote_records,
    )
    for leaf in (satellite, records):
        leaf.add_argument("--build", required=True, help="the build under data/")
        leaf.add_argument(
            "--repo", type=Path, default=None, help="the satellite (default: this repository)"
        )
        leaf.add_argument("--dry-run", action="store_true", help="change nothing")
    satellite.add_argument("-y", "--yes", action="store_true", help="promote without asking")
    release = group.command(
        "release",
        help="commit the published tree on the release branch and tag it ($0, never pushes)",
        handler=handle_release,
    )
    mode = release.add_mutually_exclusive_group(required=True)
    mode.add_argument("--tag", help="the annotated tag of a release")
    mode.add_argument("--docs", action="store_true", help="release the docs paths alone, untagged")
    release.add_argument(
        "--repo", type=Path, default=None, help="the satellite (default: this repository)"
    )
    release.add_argument(
        "--commit", default=None, help="the commit to release (default: the working branch's tip)"
    )
    release.add_argument("--dry-run", action="store_true", help="change nothing")
    publish = group.command(
        "publish",
        help="push the release branch and its tag to a remote, atomically, never forced ($0)",
        handler=_handle_publish,
    )
    publish.add_argument(
        "--tag", default=None, help="the release's tag (without it: docs releases, branch alone)"
    )
    publish.add_argument("--remote", required=True, help="the remote to publish to")
    publish.add_argument("--repo", default=None, help="the satellite (default: this repository)")
    publish.add_argument("--dry-run", action="store_true", help="push nothing")
    framework = group.command(
        "framework",
        help="promote a closed framework build in place into the framework root and commit it once",
        handler=handle_promote_framework,
    )
    framework.add_argument("--build", required=True, help="the build under data/")
    framework.add_argument("--dry-run", action="store_true", help="change nothing")
    framework.add_argument("-y", "--yes", action="store_true", help="promote without asking")
    framework.add_argument("--stop-after", default=None, help="stop after this step or phase")
    framework.add_argument("--resume-from", default=None, help="start at this step or phase")
