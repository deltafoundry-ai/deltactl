"""DeltaConsoleRelease's commands under the `promote` group: `promote satellite` (§4.2),
`promote release` (§4.3), `promote publish` (§4.4) and `promote framework` (§4.5).

`promote satellite` plans a build's carry into the satellite it was made from
(`delta_console.satellite`), renders the plan, and, unless `--dry-run`, commits it.
`promote release` plans a release of the working branch's published paths, prints it with its
claims list, and, unless `--dry-run`, writes the release commit, its ref and its tag; it never
pushes and never reads the framework root. `promote publish` is the console's one push: the
release branch and the tag, atomically, to a remote the Operator added. Every data value reaches Rich as a `Text`, so a
bracket in a path or a literal is never read as markup (§5.4).
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from rich.console import Console
from rich.text import Text

from delta_console.cli import CommandRegistry, resolve_framework_root
from delta_console.inplace import plan_framework_promotion, promote_framework
from delta_console.satellite import SatellitePromotion, apply_promotion, plan_promotion
from delta_console.satellite import Release, apply_release, plan_release
from delta_console.satellite import Publish, apply_publish, plan_publish
from delta_console.steps import FAIL, PASS, StepResult

_GIT_TIMEOUT = 30
_NO_PLAN_SOURCE_TAIL = '; a release publishes the publish = "plan" paths as the promotion holds them'


# --------------------------------------------------------------------------------------------
# The repository
# --------------------------------------------------------------------------------------------


def _satellite_repo(repo: Path | None) -> Path:
    """`--repo`, resolved; without it, the git top level of the current directory."""
    if repo is not None:
        return Path(repo).expanduser().resolve()
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"no --repo, and git could not find the repository: {exc}") from exc
    top = result.stdout.strip()
    if result.returncode != 0 or not top:
        raise ValueError(
            f"no --repo, and {Path.cwd()} is not inside a git repository: pass --repo <path>"
        )
    return Path(top).resolve()


# --------------------------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------------------------


def _line(console: Console, label: str, value: str) -> None:
    text = Text(label)
    text.append(value)
    console.print(text, soft_wrap=True)


def _render_plan(console: Console, plan: SatellitePromotion) -> None:
    _line(console, "Build: ", plan.build)
    _line(console, "Repository: ", str(plan.repo))
    _line(console, "Working branch: ", plan.branch)
    _line(console, "Threshold: ", f"{plan.threshold} (the Operator's call)")
    _line(console, "Build HEAD: ", plan.build_head)
    _line(console, "Close packet: ", plan.close_packet)
    if plan.plan_source is not None:
        _line(console, "plan source ", f"{plan.plan_source} (Plan-Source)")
    else:
        _line(console, "no Plan-Source: ", plan.plan_source_why + _NO_PLAN_SOURCE_TAIL)
    triage = plan.triage()
    console.print(
        Text(f"Triage: {len(triage)} file(s) the carry deletes or replaces under build-owned paths"),
        soft_wrap=True,
    )
    for entry in triage:
        _line(console, "  ", entry)
    if plan.untracked:
        console.print(
            Text(
                f"{len(plan.untracked)} untracked file(s) under repository-owned paths, "
                "never staged:"
            ),
            soft_wrap=True,
        )
        for path in plan.untracked:
            _line(console, "  left untracked ", path)
    _line(console, "carry: ", plan.summary())


def _confirm(build: str, repo: Path, flag: str = "-y/--yes") -> None:
    if not sys.stdin.isatty():
        raise ValueError(f"Refusing to promote in a non-interactive environment without {flag}")
    answer = input(f"Promote {build} into {repo}? [y/N] ")
    if answer.strip().lower() not in ("y", "yes"):
        raise ValueError("Aborted by user")


# --------------------------------------------------------------------------------------------
# Handlers
# --------------------------------------------------------------------------------------------


def _cmd_promote_satellite(args: argparse.Namespace) -> int:
    console = Console(highlight=False)
    framework_root = resolve_framework_root(getattr(args, "framework_root", None))
    repo = _satellite_repo(args.repo)
    plan = plan_promotion(framework_root, args.build, repo)
    _render_plan(console, plan)
    if args.dry_run:
        console.print(Text("dry run — nothing written"), soft_wrap=True)
        return 0
    if not args.yes:
        _confirm(plan.build, plan.repo)
    # Every module this handler needs is imported above: from here on, the carry may replace
    # the console's own files under the running process.
    commit = apply_promotion(plan)
    _line(console, "Promoted: ", commit)
    _line(
        console,
        "Next: ",
        "the satellite's own check on the promoted tree (its persona names it), then "
        f"deltactl promote release --tag <tag> --repo {plan.repo}",
    )
    return 0


def _render_release(console: Console, plan: Release) -> None:
    _line(console, "Repository: ", str(plan.repo))
    _line(console, "Tag: ", plan.tag)
    _line(console, "Working branch: ", plan.branch)
    _line(console, "Release branch: ", plan.release)
    _line(console, "Commit: ", plan.commit)
    _line(console, "Promotion: ", f"{plan.promotion} ({plan.build})")
    _line(console, "Published paths: ", str(len(plan.entries)))
    if plan.plan_entries and plan.plan_source is not None:
        console.print(
            Text(
                f"{plan.plan_entries} of them from Plan-Source {plan.plan_source}, "
                "the commit the build was planned from"
            ),
            soft_wrap=True,
        )
    elif plan.plan_note:
        console.print(Text(plan.plan_note), soft_wrap=True)
    if plan.tip is not None:
        _line(console, "Release tip: ", plan.tip)
    else:
        console.print(
            Text(f"Release tip: none; the first release is a root commit on {plan.release}"),
            soft_wrap=True,
        )
    console.print(Text("Claims:"), soft_wrap=True)
    for line in plan.claims_unread:
        _line(console, "  ", line)
    for claim in plan.claims:
        _line(console, "  ", claim.render())
    _line(console, "  ", plan.claims_summary())


def _handle_release(args: argparse.Namespace) -> int:
    # `--framework-root` is the registry's, carried and never resolved: a release reads no framework.
    console = Console(highlight=False)
    repo = _satellite_repo(args.repo)
    plan = plan_release(repo, args.tag, commit=args.commit)
    _render_release(console, plan)
    if args.dry_run:
        console.print(Text("dry run — nothing written"), soft_wrap=True)
        return 0
    sha = apply_release(plan)
    console.print(Text(f"released {plan.tag} as {sha} on {plan.release}; nothing pushed"), soft_wrap=True)
    return 0


def _render_publish(console: Console, plan: Publish) -> None:
    _line(console, "Tag: ", plan.tag)
    _line(console, "Repository: ", str(plan.repo))
    _line(console, "Remote: ", plan.remote)
    _line(console, "Release tip: ", f"{plan.release} at {plan.tip}")
    _line(
        console,
        "Published branch: ",
        f"{plan.remote} {plan.published_branch} now {plan.remote_branch or 'absent'}",
    )
    _line(console, "Tag object: ", plan.tag_object)
    _line(console, "Remote tag: ", f"{plan.remote} {plan.tag} now {plan.remote_tag or 'absent'}")


def _handle_publish(args: argparse.Namespace) -> int:
    # `--framework-root` is the registry's, carried and never resolved: a publish reads no framework.
    console = Console(highlight=False)
    repo = _satellite_repo(args.repo)
    plan = plan_publish(repo, args.tag, args.remote)
    _render_publish(console, plan)
    if plan.published:
        console.print(
            Text(f"already published: {plan.remote} holds both refs; nothing pushed"), soft_wrap=True
        )
        return 0
    _line(console, "push: ", " ".join(plan.argv()))
    if args.dry_run:
        console.print(Text("dry run — nothing pushed"), soft_wrap=True)
        return 0
    for ref, old, new in apply_publish(plan):
        _line(console, f"{ref}: ", f"{old or '(none)'} → {new}")
    console.print(Text(f"published {plan.tag} to {plan.remote}"), soft_wrap=True)
    return 0


def _render_step(console: Console, step: StepResult) -> None:
    line = Text(f"{step.status:<7} {step.name}")
    if step.detail:
        line.append(f"  {step.detail}")
    console.print(line, soft_wrap=True)


def _handle_framework(args: argparse.Namespace) -> int:
    console = Console(highlight=False)
    root = resolve_framework_root(getattr(args, "framework_root", None))
    plan = None
    if args.resume_from is None:
        plan = plan_framework_promotion(root, args.build)
        _render_plan(console, plan)
    else:
        console.print(
            Text(
                f"--resume-from {args.resume_from}: the plan and its refusals are not re-read; "
                f"the steps run against {root} as it stands"
            ),
            soft_wrap=True,
        )
    if not args.dry_run and not args.yes:
        _confirm(args.build, root, "-y")
    result = promote_framework(
        root,
        args.build,
        plan,
        dry_run=args.dry_run,
        stop_after=args.stop_after,
        resume_from=args.resume_from,
        on_step=lambda step: _render_step(console, step),
    )
    if not result.success:
        failed = next(step for step in result.steps if step.status == FAIL)
        message = Text(f"promote FAILED at {failed.name}: ")
        message.append(failed.detail)
        console.print(message, soft_wrap=True)
        console.print(
            Text("nothing is committed until seal:commit"), soft_wrap=True
        )
        console.print(
            Text(f"fix the cause, then re-enter with --resume-from {failed.name}"), soft_wrap=True
        )
        return 2
    if args.dry_run:
        console.print(Text("dry run — nothing written"), soft_wrap=True)
        return 0
    if result.status_of("seal:commit") != PASS:
        console.print(
            Text(f"stopped after {args.stop_after}: nothing committed until seal:commit"),
            soft_wrap=True,
        )
        return 0
    console.print(
        Text(
            f"promoted {args.build} into {root} "
            f"(trailer Promoted-Build: {args.build})"
        ),
        soft_wrap=True,
    )
    _line(
        console,
        "Next: ",
        f"the framework's own check on the promoted tree, then "
        f"deltactl promote release --tag <tag> --repo {root}",
    )
    return 0


# --------------------------------------------------------------------------------------------
# Registration
# --------------------------------------------------------------------------------------------


def register(registry: CommandRegistry) -> None:
    group = registry.group("promote")
    satellite = group.command(
        "satellite",
        help="carry a closed build's build-owned paths into its satellite and commit them",
        handler=_cmd_promote_satellite,
    )
    satellite.add_argument(
        "--build", default=None, metavar="<name>", help="the build under data/ (required)"
    )
    satellite.set_defaults(build_required=True)  # `main` refuses a missing --build, as for every leaf
    satellite.add_argument(
        "--repo",
        type=Path,
        default=None,
        metavar="<path>",
        help="the satellite repository (default: the git top level of the current directory)",
    )
    satellite.add_argument(
        "--dry-run", action="store_true", default=False, help="plan and print; write nothing"
    )
    satellite.add_argument(
        "-y", "--yes", action="store_true", default=False, help="promote without asking"
    )
    release = group.command(
        "release",
        help="release the working branch's published paths as a commit on the release branch, tagged",
        handler=_handle_release,
    )
    release.add_argument("--tag", required=True, metavar="<tag>", help="the release's tag (required)")
    release.add_argument(
        "--repo",
        type=Path,
        default=None,
        metavar="<path>",
        help="the satellite repository (default: the git top level of the current directory)",
    )
    release.add_argument(
        "--commit",
        default=None,
        metavar="<commit>",
        help="the commit to release (default: the working branch's tip, never HEAD)",
    )
    release.add_argument(
        "--dry-run", action="store_true", default=False, help="plan and print; write nothing"
    )
    publish = group.command(
        "publish",
        help="push the release branch and its tag, atomically, to a remote the Operator added",
        handler=_handle_publish,
    )
    publish.add_argument("--tag", required=True, metavar="<tag>", help="the release's tag (required)")
    publish.add_argument(
        "--remote", required=True, metavar="<remote>", help="the remote to publish to (required)"
    )
    publish.add_argument(
        "--repo",
        type=Path,
        default=None,
        metavar="<path>",
        help="the satellite repository (default: the git top level of the current directory)",
    )
    publish.add_argument(
        "--dry-run", action="store_true", default=False, help="plan and print; push nothing"
    )
    framework = group.command(
        "framework",
        help="promote a closed factory build in place into the framework root and commit it once",
        handler=_handle_framework,
    )
    framework.add_argument(
        "--build", default=None, metavar="<name>", help="the build under data/ (required)"
    )
    framework.set_defaults(build_required=True)  # `main` refuses a missing --build, as for every leaf
    framework.add_argument(
        "--dry-run", action="store_true", default=False, help="plan and print every step; write nothing"
    )
    framework.add_argument(
        "-y", dest="yes", action="store_true", default=False, help="promote without asking"
    )
    framework.add_argument(
        "--stop-after", type=str, default=None, metavar="<s>", help="the last step or phase to run"
    )
    framework.add_argument(
        "--resume-from",
        type=str,
        default=None,
        metavar="<s>",
        help="the first step or phase to run; the plan and its refusals are not re-read",
    )
