"""`promote framework`: a closed framework build promoted in place into the framework root.

`rich`-free: git and file work only. The carry is the seam of `delta_console.satellite`; the carve,
the wire and the namespace sweep are `delta_console.promote_build`'s. Every refusal of
`plan_framework_promotion` comes before any write, and nothing is committed before `seal:commit`.
"""

import dataclasses
import json
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from delta_console.assets import classify
from delta_console.build_records import CLOSE_PACKET_TRAILER, accepted_fail, gate_result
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
    _MODE_LINK,
    CarryFile,
    SatelliteManifest,
    SatellitePromotion,
    _git,
    _is_ancestor,
    _plan_commits,
    _read_build_file,
    _run,
    build_dir_of,
    build_owned,
    load_satellite_manifest,
    plan_carry_into,
    plan_source,
    promotion_message,
    read_plan_source,
    write_carry,
)
from delta_console.steps import RunResult, Step, run_steps

# The root's lockfile, then exactly one per Promote module.
LOCKFILES = ("poetry.lock", "modules/core/poetry.lock", "modules/orchestrator/poetry.lock")

_PROJECT_HEADER_RE = re.compile(r"^\[project\][ \t]*$", re.M)
_TABLE_HEADER_RE = re.compile(r"^\[", re.M)
_LICENSE_LINE_RE = re.compile(r"^license[ \t]*=.*$", re.M)

_ENV_FILE = ".env"  # the root's own: never read, written, planned or staged
_ROOT_PYPROJECT = "pyproject.toml"
_FINDINGS_SHOWN = 8


# ---- the licence --------------------------------------------------------------------------------


def write_license(text: str, license: str) -> str:
    """`license = "<license>"` in the `[project]` table of `text`, and in no other table."""
    header = _PROJECT_HEADER_RE.search(text)
    if header is None:
        raise ValueError(
            "[satellite] license is set, but the build's pyproject.toml has no [project] table "
            "to write it in"
        )
    following = _TABLE_HEADER_RE.search(text, header.end())
    end = following.start() if following else len(text)
    line = f"license = {json.dumps(license, ensure_ascii=False)}"
    table = text[header.end() : end]
    match = _LICENSE_LINE_RE.search(table)
    if match is None:
        table = f"\n{line}{table}"
    else:
        table = table[: match.start()] + line + table[match.end() :]
    return text[: header.end()] + table + text[end:]


# ---- planning -----------------------------------------------------------------------------------


def _framework_gates(build_dir: Path) -> tuple[tuple[str, str], ...]:
    """The build's own gate reports; the satellite's `GATE_<stem>_<build>.md` is never read."""
    gates: list[tuple[str, str]] = []
    reports = build_dir / ".ai" / "reports"
    for report in sorted(reports.glob("GATE_*_OPERATOR_PASS.md"), key=lambda path: path.name):
        if not report.is_file():
            continue
        text = report.read_text(encoding="utf-8", errors="replace")
        result = gate_result(text)
        if result == "FAIL":
            reason = accepted_fail(text)
            if reason is not None:
                result = f"FAIL (accepted by the Operator: {reason})"
        gates.append((report.name, result))
    return tuple(gates)


def _carve_reader(
    build: str, root: Path, build_dir: Path, manifest: SatelliteManifest
) -> Callable[[str], CarryFile]:
    """A carved path's file as the root will hold it: the carve's name, rename and rewrites."""
    locate = carved_file(build_dir)
    native = is_app_native(build_dir)
    root_name = manifest.name or root.name

    def rewrite(path: str, text: str) -> str:
        if not native and is_rename_target(path):
            text = apply_namespace_rename(text)
        if path in PYPROJECT_PATHS:
            text = rewrite_pyproject_text(text, build, root_name)
            if path == _ROOT_PYPROJECT and manifest.license:
                text = write_license(text, manifest.license)
        if path == "docker-compose.yml":
            text = rewrite_compose_text(text, build_dir, root, root_name)[0]
        if path == ".gitignore":
            text = rewrite_gitignore_text(text)
        return text

    def read(path: str) -> CarryFile:
        file = _read_build_file(build_dir, locate(path).relative_to(build_dir).as_posix())
        if file.mode == _MODE_LINK:
            return dataclasses.replace(file, path=path)
        text = file.data.decode("utf-8", errors="surrogateescape")
        data = rewrite(path, text).encode("utf-8", errors="surrogateescape")
        return dataclasses.replace(file, path=path, data=data)

    return read


def plan_framework_promotion(framework_root: Path, build: str) -> SatellitePromotion:
    root = Path(framework_root).resolve()
    build_dir = build_dir_of(root, build)
    if (build_dir / ".ai" / "source_root").exists():
        raise ValueError(
            f"{build} is a satellite build (it holds .ai/source_root): promote it with promote satellite"
        )
    if not (root / ".git").exists():
        raise ValueError(f"{root} is not a git repository")
    validate_source(build_dir)
    manifest = load_satellite_manifest(root)
    build_paths = [path for path in carved_paths(build_dir) if path != _ENV_FILE]
    reader = _carve_reader(build, root, build_dir, manifest)
    plan = plan_carry_into(build, root, build_dir, manifest, build_paths, reader)
    plan.deleted = tuple(path for path in plan.deleted if path != _ENV_FILE)
    source, why = read_plan_source(root, build_dir)
    plan.planned_from = tuple(_plan_commits(build_dir)[0])
    plan.plan_source = source
    plan.plan_source_why = why
    plan.gates = _framework_gates(build_dir)
    return plan


# ---- the steps ----------------------------------------------------------------------------------


def _write(plan: SatellitePromotion | None) -> str:
    if plan is None:
        raise ValueError(
            "carve:write needs the plan: --resume-from runs with none, so resume at a later step "
            "or run without --resume-from"
        )
    return f"{len(write_carry(plan))} path(s) written or deleted"


def _z_names(repo: Path, *args: str) -> list[str]:
    return [name for name in _git(repo, *args).split("\0") if name]


def _verify(root: Path) -> str:
    """The sweep reads the tree's own files, never a walk of `modules/`."""
    listed = _z_names(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    findings = verify_namespace(root, [path for path in listed if (root / path).is_file()])
    if findings:
        more = len(findings) - _FINDINGS_SHOWN
        shown = "; ".join(findings[:_FINDINGS_SHOWN]) + (f" (and {more} more)" if more > 0 else "")
        raise ValueError(f"{len(findings)} namespace finding(s): {shown}")
    return "no delta references remain"


def _newest_close_packet(root: Path, build: str) -> str:
    """The close packet named in the message of a run with no plan; no refusal is re-read."""
    out = _git(
        root, "log", f"--format=%x1e%H%x1f%(trailers:key={CLOSE_PACKET_TRAILER},valueonly)", "HEAD"
    )
    for record in out.split("\x1e"):
        commit, _, names = record.partition("\x1f")
        if build in [line.strip() for line in names.splitlines()]:
            return commit.strip()
    return "not recorded"


def _message_facts(
    root: Path, build: str, plan: SatellitePromotion | None, manifest: SatelliteManifest
) -> tuple:
    """Build HEAD, planned-from, gates, close packet, threshold and `Plan-Source`."""
    if plan is not None:
        return (
            plan.build_head,
            plan.planned_from,
            plan.gates,
            plan.close_packet,
            plan.manifest.threshold,
            plan.plan_source,
        )
    build_dir = root / "data" / build
    synthesis, hand_edits = _plan_commits(build_dir)
    source, _ = plan_source(synthesis, hand_edits, lambda older, newer: _is_ancestor(root, older, newer))
    return (
        _git(build_dir, "rev-parse", "HEAD").strip(),
        tuple(synthesis),
        _framework_gates(build_dir),
        _newest_close_packet(root, build),
        manifest.threshold,
        source,
    )


def _seal(root: Path, build: str, plan: SatellitePromotion | None) -> str:
    manifest = load_satellite_manifest(root)  # the working tree's
    rules = list(manifest.rules)

    def owned(paths: set[str]) -> list[str]:
        names = sorted(paths - {_ENV_FILE})
        verdicts = classify(names, rules)
        return [path for path in names if build_owned(verdicts[path])]

    in_head = set(_z_names(root, "ls-tree", "-r", "-z", "--name-only", "HEAD"))
    if plan is None:
        carved = set(carved_paths(root / "data" / build))
    else:
        carved = {file.path for file in (*plan.added, *plan.replaced)} | set(plan.unchanged)
    locks = {path for path in LOCKFILES if path in in_head or (root / path).is_file()}
    eligible = owned(in_head | carved | locks)

    # A deletion already staged is in neither the index nor the tree: `git add` would match nothing.
    index = set(_z_names(root, "ls-files", "-z"))
    present = [
        path for path in eligible if path in index or (root / path).is_symlink() or (root / path).is_file()
    ]
    if present:
        result = _run(
            root,
            ["add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul"],
            input="\0".join(f":(literal){path}" for path in present),
        )
        if result.returncode != 0:
            raise RuntimeError(f"git add failed in {root}: {result.stderr.strip()}")

    # `--no-renames`: a rename would list its new name alone, and hide the path it removed.
    staged = set(_z_names(root, "diff", "--cached", "--name-only", "--no-renames", "-z"))
    foreign = sorted(staged - set(eligible))
    if foreign:
        raise ValueError(
            f"staged path(s) this promotion did not stage, nothing committed: {', '.join(foreign)}"
        )

    fields = _z_names(root, "diff", "--cached", "--name-status", "--no-renames", "-z")
    codes = fields[0::2]
    added = codes.count("A")
    replaced = codes.count("M") + codes.count("T")
    deleted = codes.count("D")
    unchanged = len(owned(set(_z_names(root, "ls-files", "-z")))) - added - replaced
    summary = f"{added} added, {replaced} replaced, {deleted} deleted, {unchanged} unchanged"

    build_head, planned_from, gates, close_packet, threshold, source = _message_facts(
        root, build, plan, manifest
    )
    message = promotion_message(
        build, build_head, planned_from, gates, close_packet, threshold, summary, source
    )
    result = _run(root, ["commit", "--allow-empty", "-F", "-"], input=message)
    if result.returncode != 0:
        raise RuntimeError(f"git commit failed in {root}: {(result.stderr or result.stdout).strip()}")
    return f"committed {_git(root, 'rev-parse', 'HEAD').strip()}"


def framework_steps(repo: Path, build: str, plan: SatellitePromotion | None) -> list[Step]:
    """Two carve steps, the wire in the root, and one commit."""
    repo = Path(repo)
    return [
        Step("carve:write", lambda: _write(plan)),
        Step("carve:verify_namespace", lambda: _verify(repo)),
        Step("wire:host_poetry_install", lambda: host_poetry_install(repo)),
        Step("wire:docker_rebuild", lambda: docker_rebuild(repo)),
        *(
            Step(f"wire:container_poetry_{module}", lambda m=module: container_poetry_install(repo, m))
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
