"""`promote satellite`, `promote records`, `promote release`, `promote publish` and `promote
framework`: a closed build's build-owned paths and records carried into a satellite repository, or
a closed factory build promoted in place into the framework repository ($0: git and file work only;
only `promote publish` pushes).

Every data value renders as a literal `Text`, never markup.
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
    apply_docs_release,
    apply_promotion,
    apply_publish,
    apply_records,
    apply_release,
    plan_docs_release,
    plan_promotion,
    plan_publish,
    plan_records_commit,
    plan_release,
)
from delta_console.steps import FAIL, PASS, StepResult

_GIT_TIMEOUT = 60
_DRY_RUN_NOTE = "dry run — nothing written"


def _satellite_repo(repo: Path | None) -> Path:
    """`--repo`, or the git top level of the current directory; never the directory itself."""
    if repo is not None:
        return Path(repo).resolve()
    done = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=_GIT_TIMEOUT,
    )
    top = done.stdout.strip()
    if done.returncode != 0 or not top:
        raise ValueError(
            "not inside a git repository: run from the satellite's working tree or pass --repo"
        )
    return Path(top).resolve()


def _say(console: Console, text: str) -> None:
    console.print(Text(text), soft_wrap=True)


def _say_plan_source(console: Console, plan) -> None:
    if plan.plan_source is not None:
        _say(console, f"plan source {plan.plan_source} (Plan-Source)")
    else:
        _say(
            console,
            f"no Plan-Source: {plan.plan_source_why}; a release publishes the "
            'publish = "plan" paths as the promotion holds them',
        )


def _render_records(console: Console, records, *, label: bool) -> None:
    if label:
        _say(console, f"Records: {records.summary()}")
    else:
        _say(console, records.summary())
    for item in records.added:
        _say(console, f"  record {item.path}")


def handle_promote_satellite(args: argparse.Namespace) -> int:
    framework_root = resolve_framework_root(args.framework_root)
    repo = _satellite_repo(args.repo)
    plan = plan_promotion(framework_root, args.build, repo)
    console = Console()

    manifest = plan.manifest
    _say(console, f"Build: {plan.build}")
    _say(console, f"Repository: {repo}")
    _say(console, f"Working branch: {manifest.branch}")
    _say(console, f"Threshold: {manifest.threshold} (the Operator's call)")
    _say(console, f"Build HEAD: {plan.build_head}")
    _say(console, f"Close packet: {plan.close_packet}")
    _say_plan_source(console, plan)
    triage = plan.triage()
    _say(console, f"Triage: {len(triage)} file(s) the carry deletes or replaces under build-owned paths")
    for line in triage:
        _say(console, line)
    if plan.untracked:
        _say(
            console,
            f"{len(plan.untracked)} untracked file(s) under repository-owned paths, never staged:",
        )
        for path in plan.untracked:
            _say(console, f"left untracked {path}")
    _say(console, f"carry: {plan.summary()}")
    if plan.records is not None:
        _render_records(console, plan.records, label=True)

    if args.dry_run:
        _say(console, _DRY_RUN_NOTE)
        return 0

    if not args.yes:
        if not sys.stdin.isatty():
            raise ValueError("Refusing to promote in a non-interactive environment without -y/--yes")
        answer = input(f"Promote {plan.build} into {repo}? [y/N] ")
        if answer.strip().lower() not in ("y", "yes"):
            raise ValueError("Aborted by user")

    sha = apply_promotion(plan)
    _say(console, sha)
    _say(
        console,
        "Next: the satellite's own check on the promoted tree (its persona names it), "
        f"then deltactl promote release --tag <tag> --repo {repo}",
    )
    return 0


def handle_promote_records(args: argparse.Namespace) -> int:
    framework_root = resolve_framework_root(args.framework_root)
    repo = _satellite_repo(args.repo)
    plan = plan_records_commit(framework_root, args.build, repo)
    console = Console()

    _say(console, f"Build: {plan.records.build}")
    _say(console, f"Repository: {repo}")
    _say(console, f"Working branch: {plan.branch}")
    _say(console, f"Close packet: {plan.close_packet}")
    _render_records(console, plan.records, label=True)

    if args.dry_run:
        _say(console, _DRY_RUN_NOTE)
        return 0

    sha = apply_records(plan)
    _say(console, f"Committed: {sha}")
    return 0


def _handle_docs_release(args: argparse.Namespace, repo: Path) -> int:
    plan = plan_docs_release(repo, args.commit)
    console = Console()
    _say(console, f"Repository: {repo}")
    _say(console, "Tag: none: a docs release")
    _say(console, f"Branch: {plan.branch}")
    _say(console, f"Release branch: {plan.release}")
    _say(console, f"Commit: {plan.commit}")
    _say(console, f"Release tip: {plan.tip}")
    _say(console, f"Docs paths changed: {len(plan.changes)}")
    for change in plan.changes:
        _say(console, f"  {change.render()}")
    _say(console, f"Held for the next release: {len(plan.held)}")
    for path in plan.held or ["none"]:
        _say(console, f"  {path}")
    _say(console, "Claims:")
    for line in plan.claims_unread:
        _say(console, line)
    _say(console, "no references outside the published tree")
    if args.dry_run:
        _say(console, _DRY_RUN_NOTE)
        return 0
    sha = apply_docs_release(plan)
    _say(
        console,
        f"released the docs of {plan.commit[:12]} as {sha} on {plan.release}; no tag; nothing pushed",
    )
    return 0


def _handle_release(args: argparse.Namespace) -> int:
    repo = _satellite_repo(args.repo)
    if args.docs:
        return _handle_docs_release(args, repo)
    plan = plan_release(repo, args.tag, args.commit)
    console = Console()
    _say(console, f"Repository: {repo}")
    _say(console, f"Tag: {plan.tag}")
    _say(console, f"Branch: {plan.branch}")
    _say(console, f"Release branch: {plan.release}")
    _say(console, f"Commit: {plan.commit}")
    _say(console, f"Promotion: {plan.promotion} ({plan.build})")
    _say(console, f"Published: {len(plan.entries)} path(s)")
    if plan.plan_source:
        _say(
            console,
            f"{plan.plan_entries} of them from Plan-Source {plan.plan_source}, "
            "the commit the build was planned from",
        )
    elif plan.plan_note:
        _say(console, plan.plan_note)
    _say(console, f"Release tip: {plan.tip if plan.tip is not None else 'none'}")
    _say(console, "Claims:")
    for line in plan.claims_unread:
        _say(console, line)
    for claim in plan.claims:
        _say(console, claim.render())
    _say(console, plan.claims_summary())
    if args.dry_run:
        _say(console, _DRY_RUN_NOTE)
        return 0
    sha = apply_release(plan)
    _say(console, f"released {plan.tag} as {sha} on {plan.release}; nothing pushed")
    return 0


def _handle_publish(args: argparse.Namespace) -> int:
    repo = _satellite_repo(args.repo)
    plan = plan_publish(repo=repo, tag=args.tag, remote=args.remote)
    console = Console()
    _say(console, f"Repository: {plan.repo}")
    if plan.tag is None:
        _say(console, "Tag: none: the release branch alone")
    _say(console, f"Remote: {plan.remote} ({plan.remote_url})")
    _say(console, f"{plan.release} tip: {plan.tip}, remote branch: now {plan.remote_branch or 'absent'}")
    if plan.tag is not None:
        _say(console, f"Tag: {plan.tag} ({plan.tag_object}), remote tag: now {plan.remote_tag or 'absent'}")
    if plan.published:
        if plan.tag is None:
            _say(console, f"already published: {plan.remote} holds the release branch; nothing pushed")
        else:
            _say(console, f"already published: {plan.remote} holds both refs; nothing pushed")
        return 0
    _say(console, f"push: {' '.join(plan.argv())}")
    if args.dry_run:
        _say(console, "dry run — nothing pushed")
        return 0
    changes = apply_publish(plan)
    for ref, old, new in changes:
        _say(console, f"{ref}: {old} → {new}")
    if plan.tag is None:
        _say(console, f"published {plan.published_branch} to {plan.remote}; no tag")
    else:
        _say(console, f"published {plan.tag} to {plan.remote}")
    return 0


def _step_line(result: StepResult) -> str:
    line = f"{result.status:<8}{result.name}"
    return f"{line}  {result.detail}" if result.detail else line


def _handle_promote_framework(args: argparse.Namespace) -> int:
    framework_root = resolve_framework_root(args.framework_root)
    console = Console()
    plan = None
    if not args.resume_from:
        plan = plan_framework_promotion(framework_root, args.build)
        manifest = plan.manifest
        _say(console, f"Build: {plan.build}")
        _say(console, f"Root: {framework_root}")
        _say(console, f"Working branch: {manifest.branch}")
        _say(console, f"Threshold: {manifest.threshold} (the Operator's call)")
        _say(console, f"Build HEAD: {plan.build_head}")
        _say(console, f"Close packet: {plan.close_packet}")
        _say_plan_source(console, plan)
        triage = plan.triage()
        _say(console, f"Triage: {len(triage)} file(s) the carry deletes or replaces under build-owned paths")
        for line in triage:
            _say(console, line)
        if plan.untracked:
            _say(
                console,
                f"{len(plan.untracked)} untracked file(s) under repository-owned paths, never staged:",
            )
            for path in plan.untracked:
                _say(console, f"left untracked {path}")
        _say(console, f"carry: {plan.summary()}")
    else:
        _say(console, "resuming: the plan and its refusals are not re-read")

    if not args.dry_run and not (args.yes or getattr(args, "y", False)):
        if not sys.stdin.isatty():
            raise ValueError("Refusing to promote in a non-interactive environment without -y")
        answer = input(f"Promote {args.build} into {framework_root}? [y/N] ")
        if answer.strip().lower() not in ("y", "yes"):
            raise ValueError("Aborted by user")

    def show(result: StepResult) -> None:
        _say(console, _step_line(result))

    result = promote_framework(
        framework_root,
        args.build,
        plan,
        dry_run=args.dry_run,
        stop_after=args.stop_after,
        resume_from=args.resume_from,
        on_step=show,
    )
    if not result.success:
        failed = next(step.name for step in result.steps if step.status == FAIL)
        _say(console, "promote FAILED")
        _say(console, "nothing is committed until seal:commit passes")
        _say(console, f"re-enter with --resume-from {failed}")
        return 2
    if args.dry_run:
        _say(console, _DRY_RUN_NOTE)
        return 0
    if result.status_of("seal:commit") == PASS:
        _say(console, f"promoted {args.build} into {framework_root} (trailer Promoted-Build: {args.build})")
        _say(
            console,
            "Next: the framework's own check on the promoted tree, "
            f"then deltactl promote release --tag <tag> --repo {framework_root}",
        )
    else:
        _say(console, "nothing committed: seal:commit did not run")
    return 0


def register(registry: CommandRegistry) -> None:
    group = registry.group("promote")
    satellite = group.command(
        "satellite",
        help="carry a closed build's build-owned paths into its satellite repository ($0)",
        handler=handle_promote_satellite,
    )
    satellite.add_argument("--build", required=True, type=str, help="the build under data/")
    satellite.add_argument(
        "--repo", type=Path, default=None, help="the satellite (default: the git top level)"
    )
    satellite.add_argument(
        "--dry-run", action="store_true", default=False, help="plan and print, write nothing"
    )
    satellite.add_argument(
        "-y", "--yes", dest="yes", action="store_true", default=False, help="do not prompt"
    )
    records = group.command(
        "records",
        help="commit a closed build's milestones and retrospective alone ($0)",
        handler=handle_promote_records,
    )
    records.add_argument("--build", required=True, type=str, help="the build under data/")
    records.add_argument(
        "--repo", type=Path, default=None, help="the satellite (default: the git top level)"
    )
    records.add_argument(
        "--dry-run", action="store_true", default=False, help="plan and print, write nothing"
    )
    release = group.command(
        "release",
        help="release a promoted satellite's published paths on its release branch ($0, no push)",
        handler=_handle_release,
    )
    mode = release.add_mutually_exclusive_group(required=True)
    mode.add_argument("--tag", type=str, default=None, help="release the published paths under this tag")
    mode.add_argument(
        "--docs", action="store_true", default=False, help="release the docs paths alone, with no tag"
    )
    release.add_argument(
        "--repo", type=Path, default=None, help="the satellite (default: the git top level)"
    )
    release.add_argument(
        "--commit", type=str, default=None, help="the commit to release (default: the working branch's tip)"
    )
    release.add_argument(
        "--dry-run", action="store_true", default=False, help="plan and print, write nothing"
    )
    publish = group.command(
        "publish",
        help="push a released satellite's release branch and tag to its remote, atomically",
        handler=_handle_publish,
    )
    publish.add_argument(
        "--tag", type=str, default=None, help="the release's tag (default: the release branch alone)"
    )
    publish.add_argument("--remote", required=True, type=str, help="the remote to publish to")
    publish.add_argument(
        "--repo", type=Path, default=None, help="the satellite (default: the git top level)"
    )
    publish.add_argument(
        "--dry-run", action="store_true", default=False, help="plan and print, push nothing"
    )
    framework = group.command(
        "framework",
        help="promote a closed framework build in place into the framework root and commit it once",
        handler=_handle_promote_framework,
    )
    framework.add_argument("--build", required=True, type=str, metavar="<b>", help="the build under data/")
    framework.add_argument(
        "--dry-run", action="store_true", default=False, help="plan and print, write nothing"
    )
    framework.add_argument(
        "-y", "--yes", dest="yes", action="store_true", default=False, help="do not prompt"
    )
    framework.add_argument(
        "--stop-after", type=str, default=None, metavar="<s>", help="stop after this step or phase (the last match)"
    )
    framework.add_argument(
        "--resume-from", type=str, default=None, metavar="<s>", help="start at this step or phase (the first match)"
    )
