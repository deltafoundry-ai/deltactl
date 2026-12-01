"""`promote framework`: a closed factory build promoted in place into its framework (DeltaConsoleRelease §4.5).

The framework root IS the repository: its build lives under `<root>/data/<build>`, and the root's
`hard-assets.toml` holds a `[satellite]` table. `plan_framework_promotion` runs every refusal, in
order, before any write, and plans the carry through the satellite seam (`plan_carry_into`) over
the carve's bytes: Promote's carved names, the namespace rename for a `delta.*` build only, and the
three text rewrites for the root's name and path. The steps then write the carry, sweep the
namespace over the tree's own files, run Promote's wire in the root, and seal ONE commit.

The root's `.env` is repository-owned and ignored: it is never read or written, and a `.env` the
build tracks is never planned or staged. This module is `rich`-free.
"""

from __future__ import annotations

import dataclasses
import os
import stat
import subprocess
from pathlib import Path
from typing import Callable

from delta_console.assets import classify
from delta_console.build_records import CLOSE_PACKET_TRAILER, satellite_root
from delta_console.promote_build import is_app_native, is_rename_target, apply_namespace_rename
from delta_console.promote_build import verify_namespace
from delta_console.promote_build import PYPROJECT_PATHS, rewrite_pyproject_text, rewrite_compose_text, rewrite_gitignore_text, validate_source
from delta_console.promote_build import carved_paths, carved_file
from delta_console.promote_build import MODULES
from delta_console.promote_build import host_poetry_install, docker_rebuild, container_poetry_install, verify_host_import, verify_container_import
from delta_console.satellite import (
    CarryFile,
    SatellitePromotion,
    _gates,
    _plan_commits,
    build_dir_of,
    build_owned,
    load_satellite_manifest,
    plan_carry_into,
    plan_source,
    read_plan_source,
    write_carry,
)
from delta_console.steps import RunResult, Step, StepResult, run_steps

LOCKFILES = ("poetry.lock", *(f"modules/{m}/poetry.lock" for m in MODULES))

_ENV = ".env"
_COMPOSE = "docker-compose.yml"
_GITIGNORE = ".gitignore"
_GIT_TIMEOUT = 120
_SHOWN = 8
_MODE_FILE = stat.S_IFREG | 0o644
_MODE_EXEC = stat.S_IFREG | 0o755
_MODE_LINK = stat.S_IFLNK
_NOT_RECORDED = "not recorded"


# --------------------------------------------------------------------------------------------
# git
# --------------------------------------------------------------------------------------------


def _run_git(cwd: Path, args: list[str], *, input: bytes | None = None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            ["git", *args],
            cwd=cwd,
            input=input,
            stdin=None if input is not None else subprocess.DEVNULL,
            capture_output=True,
            timeout=_GIT_TIMEOUT,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"git {' '.join(args)} timed out after {_GIT_TIMEOUT}s in {cwd}") from exc
    except OSError as exc:
        raise RuntimeError(f"git {' '.join(args)} could not run in {cwd}: {exc}") from exc


def _git(cwd: Path, *args: str, input: bytes | None = None) -> str:
    result = _run_git(Path(cwd), list(args), input=input)
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git {' '.join(args)} failed in {cwd} (exit {result.returncode}): {stderr}")
    return result.stdout.decode("utf-8", errors="surrogateescape")


def _nul_list(output: str) -> list[str]:
    return [item for item in output.split("\0") if item]


def _is_ancestor(repo: Path, ancestor: str, descendant: str) -> bool:
    return _run_git(Path(repo), ["merge-base", "--is-ancestor", ancestor, descendant]).returncode == 0


# --------------------------------------------------------------------------------------------
# The carve's bytes
# --------------------------------------------------------------------------------------------


def _root_name(framework_root: Path, name: str) -> str:
    return name if name else Path(framework_root).name


def _carve_reader(
    build: str, build_dir: Path, framework_root: Path, root_name: str
) -> Callable[[str], CarryFile]:
    """The carve's bytes of each carved path: renamed for a `delta.*` build, rewritten for the root."""
    locate = carved_file(build_dir)
    native = is_app_native(build_dir)

    def read(rel: str) -> CarryFile:
        source = locate(rel)
        info = os.lstat(source)
        if stat.S_ISLNK(info.st_mode):
            return CarryFile(rel, os.fsencode(os.readlink(source)), _MODE_LINK)
        mode = _MODE_EXEC if info.st_mode & stat.S_IXUSR else _MODE_FILE
        data = source.read_bytes()
        rename = not native and is_rename_target(rel)
        if rename or rel in PYPROJECT_PATHS or rel in (_COMPOSE, _GITIGNORE):
            text = data.decode("utf-8", errors="surrogateescape")
            if rename:
                text = apply_namespace_rename(text)
            if rel in PYPROJECT_PATHS:
                text = rewrite_pyproject_text(text, build, root_name)
            if rel == _COMPOSE:
                text = rewrite_compose_text(text, build_dir, framework_root, root_name)[0]
            if rel == _GITIGNORE:
                text = rewrite_gitignore_text(text)
            data = text.encode("utf-8", errors="surrogateescape")
        return CarryFile(rel, data, mode)

    return read


# --------------------------------------------------------------------------------------------
# The plan
# --------------------------------------------------------------------------------------------


def plan_framework_promotion(framework_root: Path, build: str) -> SatellitePromotion:
    """Every refusal, in §4.5's order, before any write; then the plan of the carry into the root."""
    framework_root = Path(framework_root).resolve()
    build_dir = build_dir_of(framework_root, build)
    source_root = satellite_root(build_dir)
    if source_root is not None:
        raise ValueError(
            f"{build} is a satellite build (made from {source_root}): promote it with promote satellite"
        )
    if not (framework_root / ".git").exists():
        raise ValueError(f"{framework_root} is not a git repository (no .git)")
    validate_source(build_dir)
    manifest = load_satellite_manifest(framework_root)
    root_name = _root_name(framework_root, manifest.name)
    build_paths = [path for path in carved_paths(build_dir) if path != _ENV]
    plan = plan_carry_into(
        build,
        framework_root,
        build_dir,
        manifest,
        build_paths,
        _carve_reader(build, build_dir, framework_root, root_name),
    )
    plan.plan_source, plan.plan_source_why = read_plan_source(framework_root, build_dir)
    return plan


# --------------------------------------------------------------------------------------------
# The steps
# --------------------------------------------------------------------------------------------


def _sweep_paths(repo: Path) -> list[str]:
    """The tree's own regular files: tracked, and untracked but not ignored; never a walk."""
    listed = _nul_list(_git(repo, "ls-files", "-z", "--cached", "--others", "--exclude-standard"))
    paths: list[str] = []
    for rel in sorted(set(listed)):
        path = repo / rel
        if not path.is_symlink() and path.is_file():
            paths.append(rel)
    return paths


def _close_packet_at_head(repo: Path, build: str) -> str:
    """The newest `Close-Packet: <build>` commit reachable from HEAD, never refusing."""
    output = _git(repo, "log", f"--format=%x1e%H%x1f%(trailers:key={CLOSE_PACKET_TRAILER},valueonly)", "HEAD", "--")
    for record in output.split("\x1e"):
        fields = record.split("\x1f")
        if len(fields) != 2:
            continue
        names = [value.strip() for value in fields[1].splitlines() if value.strip()]
        if build in names:
            return fields[0].strip()
    return _NOT_RECORDED


def _reconstructed(repo: Path, build: str) -> SatellitePromotion:
    """A resumed seal's message metadata, read from the build and the root, with no refusal."""
    manifest = load_satellite_manifest(repo)
    build_dir = repo / "data" / build
    build_head = _NOT_RECORDED
    synthesis: list[tuple[str, str | None]] = []
    hand_edits: list[tuple[str, str]] = []
    if (build_dir / ".git").exists():
        build_head = _git(build_dir, "rev-parse", "HEAD").strip()
        synthesis, hand_edits = _plan_commits(build_dir)
    source, why = plan_source(
        synthesis, tuple(hand_edits), lambda older, newer: _is_ancestor(repo, older, newer)
    )
    return SatellitePromotion(
        build=build,
        build_head=build_head,
        repo=repo,
        branch=manifest.branch,
        close_packet=_close_packet_at_head(repo, build),
        threshold=manifest.threshold,
        planned_from=synthesis,
        plan_source=source,
        plan_source_why=why,
        gates=_gates(repo, build, [stem for stem, _ in synthesis]),
    )


def _seal(repo: Path, build: str, plan: SatellitePromotion | None) -> str:
    """Stage only build-owned paths, refuse a staged path this step did not stage, commit once."""
    manifest = load_satellite_manifest(repo)
    head_paths = set(_nul_list(_git(repo, "ls-tree", "-r", "-z", "--name-only", "HEAD")))
    if plan is not None:
        build_paths = {*plan.added, *plan.replaced, *plan.unchanged}
    else:
        build_paths = set(carved_paths(repo / "data" / build))
    lockfiles = {path for path in LOCKFILES if os.path.lexists(repo / path) or path in head_paths}
    candidates = sorted((head_paths | build_paths | lockfiles) - {_ENV})
    rules = classify(candidates, manifest.rules)
    stage = [
        path
        for path in candidates
        if build_owned(rules[path]) and (os.path.lexists(repo / path) or path in head_paths)
    ]

    if stage:
        spec = b"\0".join(os.fsencode(f":(literal){path}") for path in stage)
        _git(repo, "add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul", input=spec)
    staged = _nul_list(_git(repo, "diff", "--cached", "--name-only", "-z"))
    foreign = sorted(set(staged) - set(stage))
    if foreign:
        raise ValueError(
            f"staged path(s) seal:commit did not stage, never committed: {', '.join(foreign)}"
        )

    fields = _nul_list(_git(repo, "diff", "--cached", "--name-status", "--no-renames", "-z"))
    added: list[str] = []
    replaced: list[str] = []
    deleted: list[str] = []
    for code, path in zip(fields[0::2], fields[1::2]):
        if code == "A":
            added.append(path)
        elif code in ("M", "T"):
            replaced.append(path)
        elif code == "D":
            deleted.append(path)
    changed = set(added) | set(replaced)
    unchanged = [path for path in stage if os.path.lexists(repo / path) and path not in changed]

    meta = plan if plan is not None else _reconstructed(repo, build)
    record = dataclasses.replace(
        meta,
        added=added,
        replaced=replaced,
        deleted=deleted,
        unchanged=unchanged,
        carry_files=[],
    )
    _git(repo, "commit", "--allow-empty", "-q", "-F", "-", input=record.message().encode("utf-8"))
    commit = _git(repo, "rev-parse", "HEAD").strip()
    return f"{commit[:12]}: {record.summary()}"


def framework_steps(repo: Path, build: str, plan: SatellitePromotion | None) -> list[Step]:
    """`carve:write`, `carve:verify_namespace`, Promote's wire in the root, and `seal:commit`."""
    repo = Path(repo)

    def carve_write() -> str:
        if plan is None:
            raise ValueError(
                "carve:write needs the plan: run without --resume-from to plan the promotion, "
                "or resume from a step after carve:write"
            )
        touched = write_carry(plan)
        return f"{len(touched)} path(s) written or deleted ({plan.summary()})"

    def carve_verify_namespace() -> str:
        paths = _sweep_paths(repo)
        findings = verify_namespace(repo, paths)
        if findings:
            shown = "; ".join(findings[:_SHOWN])
            if len(findings) > _SHOWN:
                shown += f"; … {len(findings) - _SHOWN} more"
            raise ValueError(f"{len(findings)} `delta` namespace reference(s) survive: {shown}")
        return f"{len(paths)} file(s) swept: no `delta` reference"

    steps = [
        Step("carve:write", carve_write),
        Step("carve:verify_namespace", carve_verify_namespace),
        Step("wire:host_poetry_install", lambda: host_poetry_install(repo)),
        Step("wire:docker_rebuild", lambda: docker_rebuild(repo)),
    ]
    for module in MODULES:
        steps.append(
            Step(f"wire:container_poetry_{module}", lambda m=module: container_poetry_install(repo, m))
        )
    steps += [
        Step("wire:verify_host_import", lambda: verify_host_import(repo)),
        Step("wire:verify_container_import", lambda: verify_container_import(repo)),
        Step("seal:commit", lambda: _seal(repo, build, plan)),
    ]
    return steps


def promote_framework(
    framework_root: Path,
    build: str,
    plan: SatellitePromotion | None,
    *,
    dry_run: bool = False,
    stop_after: str | None = None,
    resume_from: str | None = None,
    on_step: Callable[[StepResult], None] | None = None,
) -> RunResult:
    """Run the steps: the given plan as it is, else a fresh plan, else (resuming) none at all."""
    framework_root = Path(framework_root).resolve()
    if plan is None and resume_from is None:
        plan = plan_framework_promotion(framework_root, build)
    return run_steps(
        framework_steps(framework_root, build, plan),
        dry_run=dry_run,
        stop_after=stop_after,
        resume_from=resume_from,
        on_step=on_step,
    )
