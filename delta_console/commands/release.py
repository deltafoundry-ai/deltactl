"""`promote satellite`, `records`, `release`, `publish` and `framework`: a repository's promotion, its build's records, its release and its publication.

Every dynamic value (a build, a path, a threshold, a branch) reaches `rich` as `Text`, never inside a
markup string, so a glob class or a style tag renders as given. Each handler imports what it needs
before it plans, so nothing is imported once `apply_promotion` has begun writing.
"""

import argparse
import subprocess
import sys
from pathlib import Path

from rich.console import Console
from rich.text import Text

from delta_console.cli import CommandRegistry, resolve_framework_root

_DRY_RUN_LINE = "dry run — nothing written"


def _console() -> Console:
    return Console(emoji=False, highlight=False)


def _say(console: Console, line: str) -> None:
    console.print(Text(line), soft_wrap=True)


def _satellite_repo(repo: Path | None) -> Path:
    """`--repo`, or the git top level of the current directory; never the current directory itself."""
    if repo is not None:
        return Path(repo).resolve()
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"could not run git to find the repository: {exc}") from exc
    top = result.stdout.strip()
    if result.returncode != 0 or not top:
        raise ValueError("not inside a git repository: pass --repo")
    return Path(top).resolve()


def _print_plan(console: Console, plan, place: str) -> None:
    """The plan both promotions show before they write; `place` labels the repository's line."""
    _say(console, f"Build: {plan.build}")
    _say(console, f"{place}: {plan.repo}")
    _say(console, f"Working branch: {plan.manifest.branch}")
    _say(console, f"Threshold: {plan.manifest.threshold} (the Operator's call)")
    _say(console, f"Build HEAD: {plan.build_head}")
    _say(console, f"Close packet: {plan.close_packet}")
    if plan.plan_source is not None:
        _say(console, f"plan source {plan.plan_source} (Plan-Source)")
    else:
        _say(
            console,
            f"no Plan-Source: {plan.plan_source_why}; a release publishes the "
            'publish = "plan" paths as the promotion holds them',
        )
    triage = plan.triage()
    _say(console, f"Triage: {len(triage)} file(s) the carry deletes or replaces under build-owned paths")
    for line in triage:
        _say(console, line)
    if plan.untracked:
        _say(console, f"{len(plan.untracked)} untracked file(s) under repository-owned paths, never staged:")
        for path in plan.untracked:
            _say(console, f"left untracked {path}")
    _say(console, f"carry: {plan.summary()}")


def _confirm(question: str, yes: bool, refusal: str) -> None:
    """Without `-y`: `refusal` off a terminal, and on one a prompt that only `y`/`yes` passes."""
    if yes:
        return
    if not sys.stdin.isatty():
        raise ValueError(refusal)
    if input(f"{question} [y/N] ").strip().lower() not in ("y", "yes"):
        raise ValueError("Aborted by user")


def _cmd_promote_satellite(args: argparse.Namespace) -> int:
    from delta_console.satellite import apply_promotion, plan_promotion

    framework_root = resolve_framework_root(args.framework_root)
    repo = _satellite_repo(args.repo)
    plan = plan_promotion(framework_root, args.build, repo)
    console = _console()
    _print_plan(console, plan, "Repository")
    if plan.records is not None:
        _say(console, f"Records: {plan.records.summary()}")
        for file in plan.records.added:
            _say(console, f"  record {file.path}")
    if args.dry_run:
        _say(console, _DRY_RUN_LINE)
        return 0
    _confirm(
        f"Promote {plan.build} into {plan.repo}?",
        args.yes,
        "Refusing to promote in a non-interactive environment without -y/--yes",
    )
    commit_sha = apply_promotion(plan)
    _say(console, commit_sha)
    _say(
        console,
        "Next: the satellite's own check on the promoted tree (its persona names it), then "
        f"deltactl promote release --tag <tag> --repo {repo}",
    )
    return 0


def _handle_promote_framework(args: argparse.Namespace) -> int:
    from delta_console.inplace import plan_framework_promotion, promote_framework
    from delta_console.steps import FAIL, PASS

    framework_root = resolve_framework_root(args.framework_root)
    console = _console()
    plan = None
    if args.resume_from is None:
        plan = plan_framework_promotion(framework_root, args.build)
        _print_plan(console, plan, "Root")
    else:
        _say(console, f"resuming at {args.resume_from}: the plan and the refusals are not re-read")
    if not args.dry_run:
        _confirm(
            f"Promote {args.build} into {framework_root}?",
            args.yes,
            "Refusing to promote in a non-interactive environment without -y",
        )

    def render_step(step) -> None:
        detail = f"  {step.detail}" if step.detail else ""
        _say(console, f"{step.status:<8}{step.name}{detail}")

    result = promote_framework(
        framework_root,
        args.build,
        plan,
        dry_run=args.dry_run,
        stop_after=args.stop_after,
        resume_from=args.resume_from,
        on_step=render_step,
    )
    if not result.success:
        failed = next(step.name for step in result.steps if step.status == FAIL)
        _say(
            console,
            f"promote FAILED at {failed}. Nothing is committed until seal:commit. Fix the cause, "
            f"then re-enter with --resume-from {failed}",
        )
        if failed == "carve:write":
            _say(
                console,
                "carve:write cannot resume without the plan: restore the root's working tree, then "
                "run without --resume-from",
            )
        return 2
    if args.dry_run:
        _say(console, _DRY_RUN_LINE)
        return 0
    if result.status_of("seal:commit") == PASS:
        _say(console, f"promoted {args.build} into {framework_root} (trailer Promoted-Build: {args.build})")
        _say(
            console,
            "Next: the framework's own check on the promoted tree, then "
            f"deltactl promote release --tag <tag> --repo {framework_root}",
        )
    return 0


def _cmd_promote_records(args: argparse.Namespace) -> int:
    from delta_console.satellite import apply_records, plan_records_commit

    framework_root = resolve_framework_root(args.framework_root)
    repo = _satellite_repo(args.repo)
    plan = plan_records_commit(framework_root, args.build, repo)
    console = _console()
    _say(console, f"Build: {plan.records.build}")
    _say(console, f"Repository: {plan.records.repo}")
    _say(console, f"Working branch: {plan.branch}")
    _say(console, f"Close packet: {plan.close_packet}")
    _say(console, f"Records: {plan.records.summary()}")
    for file in plan.records.added:
        _say(console, f"  record {file.path}")
    if args.dry_run:
        _say(console, _DRY_RUN_LINE)
        return 0
    commit_sha = apply_records(plan)
    _say(console, f"Committed: {commit_sha}")
    return 0


def _print_claims(console: Console, unread: list[str], claims: list, summary: str) -> None:
    _say(console, "Claims:")
    for line in unread:
        _say(console, line)
    for claim in claims:
        _say(console, claim.render())
    _say(console, summary)


def _release_tag(args: argparse.Namespace, repo: Path) -> int:
    from delta_console.satellite import apply_release, plan_release

    plan = plan_release(repo, args.tag, commit=args.commit)
    console = _console()
    _say(console, f"Repository: {plan.repo}")
    _say(console, f"Tag: {plan.tag}")
    _say(console, f"Working branch: {plan.branch}")
    _say(console, f"Release branch: {plan.release}")
    _say(console, f"Commit: {plan.commit}")
    _say(console, f"Promotion: {plan.promotion} ({plan.build})")
    _say(console, f"Published: {len(plan.entries)} path(s)")
    _say(console, f"Release tip: {plan.tip if plan.tip is not None else 'none: the first release'}")
    if plan.plan_source:
        _say(
            console,
            f"{plan.plan_entries} of them from Plan-Source {plan.plan_source}, "
            "the commit the build was planned from",
        )
    if plan.plan_note:
        _say(console, plan.plan_note)
    _print_claims(console, plan.claims_unread, plan.claims, plan.claims_summary())
    if args.dry_run:
        _say(console, _DRY_RUN_LINE)
        return 0
    sha = apply_release(plan)
    _say(console, f"released {plan.tag} as {sha} on {plan.release}; nothing pushed")
    return 0


def _release_docs(args: argparse.Namespace, repo: Path) -> int:
    from delta_console.satellite import apply_docs_release, plan_docs_release

    plan = plan_docs_release(repo, commit=args.commit)
    console = _console()
    _say(console, f"Repository: {plan.repo}")
    _say(console, "Tag: none: a docs release")
    _say(console, f"Working branch: {plan.branch}")
    _say(console, f"Release branch: {plan.release}")
    _say(console, f"Commit: {plan.commit}")
    _say(console, f"Release tip: {plan.tip}")
    _say(console, f"Docs paths changed: {len(plan.changes)}")
    for change in plan.changes:
        _say(console, f"  {change.render()}")
    _say(console, f"Held for the next release: {len(plan.held)}")
    for path in plan.held or ["none"]:
        _say(console, f"  {path}")
    _print_claims(console, plan.claims_unread, [], "no references outside the published tree")
    if args.dry_run:
        _say(console, _DRY_RUN_LINE)
        return 0
    sha = apply_docs_release(plan)
    _say(
        console,
        f"released the docs of {plan.commit[:12]} as {sha} on {plan.release}; no tag; nothing pushed",
    )
    return 0


def _cmd_promote_release(args: argparse.Namespace) -> int:
    repo = _satellite_repo(args.repo)
    if args.docs:
        return _release_docs(args, repo)
    return _release_tag(args, repo)


def publish_handler(args: argparse.Namespace) -> int:
    from delta_console.satellite import apply_publish, plan_publish

    # `--framework-root` is carried by the registry and never resolved here.
    repo = _satellite_repo(args.repo)
    plan = plan_publish(repo, args.tag, args.remote)
    console = _console()
    if plan.tag is not None:
        _say(console, f"Tag: {plan.tag}")
    else:
        _say(console, "Tag: none: the release branch alone")
    _say(console, f"Repository: {plan.repo}")
    _say(console, f"Remote: {plan.remote} ({plan.remote_url})")
    _say(console, f"Release tip: {plan.tip}")
    _say(console, f"Remote branch: now {plan.remote_branch or 'absent'}")
    if plan.tag is not None:
        _say(console, f"Tag object: {plan.tag_object}")
        _say(console, f"Remote tag: {plan.remote_tag or 'absent'}")
    if plan.published:
        if plan.tag is not None:
            _say(console, f"already published: {plan.remote} holds both refs; nothing pushed")
        else:
            _say(console, f"already published: {plan.remote} holds the release branch; nothing pushed")
        return 0
    _say(console, f"push: {' '.join(plan.argv())}")
    if args.dry_run:
        _say(console, "dry run — nothing pushed")
        return 0
    changes = apply_publish(plan)
    for ref, old, new in changes:
        _say(console, f"{ref}: {old if old else '(none)'} → {new}")
    if plan.tag is not None:
        _say(console, f"published {plan.tag} to {plan.remote}")
    else:
        _say(console, f"published {plan.published_branch} to {plan.remote}; no tag")
    return 0


def register(registry: CommandRegistry) -> None:
    group = registry.group("promote")
    satellite = group.command(
        "satellite",
        help="promote a closed build's build-owned paths into the satellite repository ($0, no push)",
        handler=_cmd_promote_satellite,
    )
    satellite.add_argument("--build", required=True, type=str, help="build name under data/")
    satellite.add_argument(
        "--repo", type=Path, default=None, help="the satellite repository (default: the git top level)"
    )
    satellite.add_argument(
        "--dry-run", action="store_true", default=False, help="plan and print; write nothing"
    )
    satellite.add_argument(
        "-y", "--yes", action="store_true", default=False, help="promote without the prompt"
    )
    records = group.command(
        "records",
        help="commit a closed build's milestones and retrospective alone ($0, no push)",
        handler=_cmd_promote_records,
    )
    records.add_argument("--build", required=True, type=str, help="build name under data/")
    records.add_argument(
        "--repo", type=Path, default=None, help="the satellite repository (default: the git top level)"
    )
    records.add_argument(
        "--dry-run", action="store_true", default=False, help="plan and print; write nothing"
    )
    release = group.command(
        "release",
        help="release the published paths of a promotion on the release branch ($0, no push)",
        handler=_cmd_promote_release,
    )
    kind = release.add_mutually_exclusive_group(required=True)
    kind.add_argument("--tag", type=str, default=None, help="release under this tag")
    kind.add_argument(
        "--docs", action="store_true", default=False, help="release the docs paths alone, with no tag"
    )
    release.add_argument(
        "--repo", type=Path, default=None, help="the satellite repository (default: the git top level)"
    )
    release.add_argument(
        "--commit", type=str, default=None, help="the commit to release (default: the working branch's tip)"
    )
    release.add_argument(
        "--dry-run", action="store_true", default=False, help="plan and print; write nothing"
    )
    publish = group.command(
        "publish",
        help="push the release branch and, with --tag, its release tag to the release remote",
        handler=publish_handler,
    )
    publish.add_argument("--tag", type=str, default=None, help="publish this release tag with the branch")
    publish.add_argument("--remote", required=True, type=str, help="the remote to push to")
    publish.add_argument(
        "--repo", type=Path, default=None, help="the satellite repository (default: the git top level)"
    )
    publish.add_argument(
        "--dry-run", action="store_true", default=False, help="plan and print; push nothing"
    )
    framework = group.command(
        "framework",
        help="promote a closed framework build in place into the framework root and commit it once",
        handler=_handle_promote_framework,
    )
    framework.add_argument("--build", required=True, type=str, help="build name under data/")
    framework.add_argument(
        "--dry-run", action="store_true", default=False, help="plan and print; write nothing"
    )
    framework.add_argument(
        "-y", "--yes", action="store_true", default=False, help="promote without the prompt"
    )
    framework.add_argument("--stop-after", type=str, default=None, help="stop after this step or phase")
    framework.add_argument("--resume-from", type=str, default=None, help="resume at this step or phase")
