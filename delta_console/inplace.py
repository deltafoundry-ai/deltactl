"""The in-place promotion of a closed framework build into the framework root, which is its own
repository: Release's carry seam over Promote's carve, then Promote's wire, then one commit.

A promotion is planned whole, every refusal and every carried byte, before anything is written.
Nothing is committed before `seal:commit`, which stages build-owned paths alone. The root's `.env`
is never read, written, planned or staged.
"""

import json
import os
import re
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import Any

from delta_console.assets import classify
from delta_console.promote_build import is_app_native, is_rename_target, apply_namespace_rename
from delta_console.promote_build import verify_namespace
from delta_console.promote_build import (
    PYPROJECT_PATHS,
    rewrite_pyproject_text,
    rewrite_compose_text,
    rewrite_gitignore_text,
    validate_source,
)
from delta_console.promote_build import carved_paths, carved_file
from delta_console.promote_build import MODULES
from delta_console.promote_build import (
    host_poetry_install,
    docker_rebuild,
    container_poetry_install,
    verify_host_import,
    verify_container_import,
)
from delta_console.satellite import (
    _MAX_FINDINGS_SHOWN,
    _STAGE_ARGS,
    CarryFile,
    SatelliteManifest,
    SatellitePromotion,
    _close_packet,
    _file_at,
    _gate_reports,
    _git,
    _git_text,
    _head,
    _literal,
    _plan_commits,
    _planned_from,
    _respelled,
    _run_git,
    build_dir_of,
    build_owned,
    load_satellite_manifest,
    plan_carry_into,
    promotion_message,
    read_plan_source,
    write_carry,
)
from delta_console.steps import RunResult, Step, run_steps

LOCKFILES = ("poetry.lock", "modules/core/poetry.lock", "modules/orchestrator/poetry.lock")

_PROJECT_HEADER_RE = re.compile(r"^\[project\][ \t]*$", re.M)
_TABLE_HEADER_RE = re.compile(r"^\[", re.M)
_LICENSE_LINE_RE = re.compile(r"^license[ \t]*=.*$", re.M)

_ENV = ".env"
_ROOT_PYPROJECT = "pyproject.toml"
_COMPOSE_FILE = "docker-compose.yml"
_GITIGNORE = ".gitignore"
_LINK_MODE = 0o120000


# --- The carved bytes ----------------------------------------------------------------------------


def write_license(text: str, license_str: str) -> str:
    """`text` with `license_str` as the `license` of its `[project]` table, and of no other."""
    header = _PROJECT_HEADER_RE.search(text)
    if header is None:
        raise ValueError(
            "[satellite] license is set, but the build's pyproject.toml has no [project] table to "
            "write it in"
        )
    following = _TABLE_HEADER_RE.search(text, header.end())
    end = len(text) if following is None else following.start()
    line = f"license = {json.dumps(license_str, ensure_ascii=False)}"
    table, found = _LICENSE_LINE_RE.subn(lambda _: line, text[header.end() : end], count=1)
    if not found:
        table = f"\n{line}{table}"
    return text[: header.end()] + table + text[end:]


def _universal(text: str) -> str:
    """The newlines Promote's carve reads a `pyproject.toml` and a compose file with."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _carved_reader(
    framework_root: Path, build: str, build_dir: Path, manifest: SatelliteManifest
) -> Callable[[str], CarryFile]:
    """The bytes Promote's carve would leave at a carved path of the build, rewritten for the root."""
    locate = carved_file(build_dir)
    native = is_app_native(build_dir)
    root_name = manifest.name or framework_root.name

    def rewrite(path: str, text: str) -> str:
        if not native and is_rename_target(path):
            text = apply_namespace_rename(text)
        if path in PYPROJECT_PATHS:
            text = rewrite_pyproject_text(_universal(text), build, root_name)
            if path == _ROOT_PYPROJECT and manifest.license:
                text = write_license(text, manifest.license)
        elif path == _COMPOSE_FILE:
            text = rewrite_compose_text(_universal(text), build_dir, framework_root, root_name)[0]
        elif path == _GITIGNORE:
            text = rewrite_gitignore_text(text)
        return text

    def rewritten(path: str) -> bool:
        return (
            (not native and is_rename_target(path))
            or path in PYPROJECT_PATHS
            or path in (_COMPOSE_FILE, _GITIGNORE)
        )

    def read(path: str) -> CarryFile:
        source = locate(path)
        file = _file_at(source.parent, source.name)
        if file is None:
            raise ValueError(f"the build's {path} is not a file or a link")
        data = file.data
        if file.mode != _LINK_MODE and rewritten(path):
            # As the carve reads and writes it: a byte that is no UTF-8 is kept.
            text = data.decode("utf-8", "surrogateescape")
            data = rewrite(path, text).encode("utf-8", "surrogateescape")
        return replace(file, path=path, data=data)

    return read


def _build_gates(build_dir: Path) -> list[tuple[str, str]]:
    # Release's reader globs `GATE_?*_<suffix>.md`: a build's own reports end `_OPERATOR_PASS`.
    return _gate_reports(build_dir, "OPERATOR_PASS")


# --- The plan ------------------------------------------------------------------------------------


def plan_framework_promotion(framework_root: Path, build: str) -> SatellitePromotion:
    """The whole promotion, or the first of its refusals. Nothing is written."""
    root = Path(framework_root).resolve()
    build_dir = build_dir_of(root, build)
    if (build_dir / ".ai" / "source_root").exists():
        raise ValueError(f"{build} is a satellite build: promote it with promote satellite")
    if not (root / ".git").exists():
        raise ValueError(f"{root} is not a git repository of its own (it has no .git)")
    validate_source(build_dir)
    manifest = load_satellite_manifest(root)

    build_paths = [path for path in carved_paths(build_dir) if path != _ENV]
    read = _carved_reader(root, build, build_dir, manifest)
    plan = plan_carry_into(build, root, build_dir, manifest, build_paths, read)
    # A `.env` the root tracks is absent from `build_paths`, which the seam reads as a deletion.
    plan.deleted = [path for path in plan.deleted if path != _ENV]

    plan.plan_source, plan.plan_source_why = read_plan_source(root, build_dir)
    plan.gates = _build_gates(build_dir)
    return plan


# --- The steps -----------------------------------------------------------------------------------


def _listing(repo: Path, *args: str) -> list[str]:
    """The fields of a `git -z` command."""
    return [field for field in _git_text(repo, *args).split("\0") if field]


def _write(plan: SatellitePromotion | None) -> str:
    if plan is None:
        raise ValueError(
            "carve:write needs the plan: a resumed run has none; restore the root and run again "
            "without --resume-from"
        )
    return f"{len(write_carry(plan))} path(s) written or deleted"


def _verify_tree(repo: Path) -> str:
    listed = _listing(repo, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    paths = [
        path for path in listed if not (repo / path).is_symlink() and (repo / path).is_file()
    ]
    findings = verify_namespace(repo, paths)
    if findings:
        shown = "; ".join(findings[:_MAX_FINDINGS_SHOWN])
        raise ValueError(f"{len(findings)} namespace finding(s): {shown}")
    return "no namespace findings"


def _beyond_link(repo: Path, path: str) -> bool:
    return any((repo / parent).is_symlink() for parent in list(PurePosixPath(path).parents)[:-1])


def _owned_paths(
    repo: Path, build_dir: Path, manifest: SatelliteManifest, index: set[str]
) -> set[str]:
    """The paths of HEAD, the carved build and the lockfiles that a build-owned rule classifies."""
    held = set(_listing(repo, "ls-tree", "-r", "-z", "--name-only", "--full-tree", "HEAD"))
    carved = set(carved_paths(build_dir))
    candidates = sorted((held | carved | set(LOCKFILES)) - {_ENV})
    owned = {path for path, rule in classify(candidates, manifest.rules).items() if build_owned(rule)}
    ignored = {
        path
        for path in LOCKFILES
        if path not in held | carved | index
        and _run_git(repo, ["check-ignore", "-q", "--", path]).returncode == 0
    }
    return owned - ignored


def _stage_owned(repo: Path, owned: set[str], index: set[str]) -> None:
    # A file that is now a directory, lies beyond a link, or is now spelled in another case is
    # dropped from the index by name: `add -f` would take the directory's ignored files, refuses a
    # path beyond a link, and on a case-blind disk keeps the old spelling.
    blocked = {
        path
        for path in owned & index
        if _beyond_link(repo, path)
        or ((repo / path).is_dir() and not (repo / path).is_symlink())
        or _respelled(repo, path)
    }
    if blocked:
        names = "".join(f"{path}\0" for path in sorted(blocked))
        _git(repo, "update-index", "--force-remove", "-z", "--stdin", data=os.fsencode(names))

    def on_disk(path: str) -> bool:
        full = repo / path
        if _beyond_link(repo, path) or _respelled(repo, path):
            return False
        return full.is_symlink() or full.is_file()

    paths = sorted(path for path in owned - blocked if path in index or on_disk(path))
    if paths:  # with none, git is not run: an empty list stages the whole tree
        data = os.fsencode("\0".join(_literal(paths)))
        _git(repo, *_STAGE_ARGS, "-f", data=data)


def _facts(
    repo: Path,
    build: str,
    build_dir: Path,
    manifest: SatelliteManifest,
    plan: SatellitePromotion | None,
) -> tuple:
    """What the commit message says besides its counts, in `promotion_message`'s order."""
    if plan is not None:
        return (
            plan.build_head,
            plan.planned_from,
            plan.gates,
            plan.close_packet,
            plan.threshold,
            plan.plan_source,
        )
    # A resumed run reads the facts again and none of the refusals.
    try:
        source = read_plan_source(repo, build_dir)[0]
    except ValueError:  # a recorded commit the root does not hold: no source to name
        source = None
    return (
        _head(build_dir),
        _planned_from(_plan_commits(build_dir)),
        _build_gates(build_dir),
        _close_packet(repo, manifest.branch, build),
        manifest.threshold,
        source,
    )


def _seal(repo: Path, build: str, plan: SatellitePromotion | None) -> str:
    build_dir = build_dir_of(repo, build)
    manifest = load_satellite_manifest(repo)
    index = set(_listing(repo, "ls-files", "-z", "--cached"))
    owned = _owned_paths(repo, build_dir, manifest, index)
    head, planned_from, gates, close_packet, threshold, source = _facts(
        repo, build, build_dir, manifest, plan
    )

    # Stage, then check the index: a refused seal leaves the build's own changes staged, deletions
    # included (the directive's case 23(a)), though the milestone lists the check first.
    _stage_owned(repo, owned, index)
    staged = _listing(repo, "diff", "--cached", "--name-only", "--no-renames", "-z")
    outside = sorted(set(staged) - owned)
    if outside:
        raise ValueError(
            f"staged outside the build-owned paths, nothing committed: {', '.join(outside)}"
        )

    statuses = _listing(repo, "diff", "--cached", "--name-status", "--no-renames", "-z")[::2]
    added = statuses.count("A")
    replaced = statuses.count("M") + statuses.count("T")
    remaining = owned & set(_listing(repo, "ls-files", "-z", "--cached"))
    summary = (
        f"{added} added, {replaced} replaced, {statuses.count('D')} deleted, "
        f"{len(remaining) - added - replaced} unchanged"
    )
    message = promotion_message(
        build, head, planned_from, gates, close_packet, threshold, summary, source
    )
    _git(repo, "commit", "--allow-empty", "-F", "-", data=os.fsencode(message))
    return f"committed {_head(repo)}: {summary}"


def framework_steps(repo: Path, build: str, plan: SatellitePromotion | None) -> list[Step]:
    """The steps that carry `plan` into `repo`, wire it and seal it; no `plan` on a resumed run."""
    repo = Path(repo).resolve()
    return [
        Step("carve:write", lambda: _write(plan)),
        Step("carve:verify_namespace", lambda: _verify_tree(repo)),
        Step("wire:host_poetry_install", lambda: host_poetry_install(repo)),
        Step("wire:docker_rebuild", lambda: docker_rebuild(repo)),
        *(
            Step(
                f"wire:container_poetry_{module}",
                lambda module=module: container_poetry_install(repo, module),
            )
            for module in MODULES
        ),
        Step("wire:verify_host_import", lambda: verify_host_import(repo)),
        Step("wire:verify_container_import", lambda: verify_container_import(repo)),
        Step("seal:commit", lambda: _seal(repo, build, plan)),
    ]


def promote_framework(
    framework_root: Path,
    build: str,
    plan: SatellitePromotion | None,
    *,
    dry_run: bool = False,
    stop_after: str | None = None,
    resume_from: str | None = None,
    on_step: Any = None,
) -> RunResult:
    """Run the promotion of `build`, planning it first unless given a plan or resumed."""
    root = Path(framework_root).resolve()
    if plan is None and resume_from is None:
        plan = plan_framework_promotion(root, build)
    return run_steps(
        framework_steps(root, build, plan),
        dry_run=dry_run,
        stop_after=stop_after,
        resume_from=resume_from,
        on_step=on_step,
    )
