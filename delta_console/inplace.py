"""`promote framework`: a closed factory build promoted IN PLACE into the framework repository.

`rich`-free: git, subprocess and file work only. The carve, the three text rewrites, the namespace
rename and the wire are Promote's (`delta_console.promote_build`), imported and never copied; the
carry plan, the plan source and the message are `delta_console.satellite`'s seam.

Every refusal of `plan_framework_promotion` comes before any write. Nothing is committed before
`seal:commit`, which stages ONLY paths a build-owned rule classifies and makes one commit.
"""

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from delta_console.assets import classify
from delta_console.build_records import accepted_fail, gate_result, satellite_root
from delta_console.promote_build import (
    MODULES,
    PYPROJECT_PATHS,
    apply_namespace_rename,
    carved_file,
    carved_paths,
    container_poetry_install,
    docker_rebuild,
    host_poetry_install,
    is_app_native,
    is_rename_target,
    rewrite_compose_text,
    rewrite_gitignore_text,
    rewrite_pyproject_text,
    validate_source,
    verify_container_import,
    verify_host_import,
    verify_namespace,
)
from delta_console.satellite import (
    CarryFile,
    SatelliteManifest,
    SatellitePromotion,
    _close_packet,
    _plan_commits,
    _planned_from,
    _source_of,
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

_GIT_TIMEOUT = 120
_LISTED_FINDINGS = 8
_ENV = ".env"
_REGULAR = 0o100644
_EXECUTABLE = 0o100755
_SYMLINK = 0o120000


# ---------------------------------------------------------------------------------------------
# The licence
# ---------------------------------------------------------------------------------------------


def write_license(text: str, license: str) -> str:
    """Set `license = "<license>"` in the `[project]` table alone; every other line is untouched."""
    header = _PROJECT_HEADER_RE.search(text)
    if header is None:
        raise ValueError(
            "[satellite] license is set, but the build's pyproject.toml has no [project] table "
            "to write it in"
        )
    following = _TABLE_HEADER_RE.search(text, header.end())
    table_end = following.start() if following is not None else len(text)
    line = f"license = {json.dumps(license)}"
    existing = _LICENSE_LINE_RE.search(text, header.end(), table_end)
    if existing is not None:
        return text[: existing.start()] + line + text[existing.end() :]
    newline = text.find("\n", header.end())
    if newline == -1:
        return text + "\n" + line + "\n"
    return text[: newline + 1] + line + "\n" + text[newline + 1 :]


# ---------------------------------------------------------------------------------------------
# git
# ---------------------------------------------------------------------------------------------


def _git(
    repo: Path, args: list[str], *, data: bytes | None = None, check: bool = True
) -> subprocess.CompletedProcess:
    done = subprocess.run(
        ["git", *args],
        cwd=repo,
        input=data,
        stdin=None if data is not None else subprocess.DEVNULL,
        capture_output=True,
        timeout=_GIT_TIMEOUT,
    )
    if check and done.returncode != 0:
        stderr = done.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git {' '.join(args[:2])} failed in {repo}: {stderr}")
    return done


def _git_text(repo: Path, *args: str) -> str:
    return _git(repo, list(args)).stdout.decode("utf-8", errors="replace").strip()


def _nul_list(raw: bytes) -> list[str]:
    return [p.decode("utf-8", errors="surrogateescape") for p in raw.split(b"\0") if p]


# ---------------------------------------------------------------------------------------------
# The plan
# ---------------------------------------------------------------------------------------------


def _root_name(framework_root: Path, manifest: SatelliteManifest) -> str:
    return manifest.name if manifest.name else Path(framework_root).name


def _transform(
    path: str,
    data: bytes,
    *,
    rename: bool,
    build: str,
    build_dir: Path,
    framework_root: Path,
    manifest: SatelliteManifest,
    root_name: str,
) -> bytes:
    """The carve's three text rewrites, the rename and the licence, for a path that needs one."""
    wanted = (
        (rename and is_rename_target(path))
        or path in PYPROJECT_PATHS
        or path in ("docker-compose.yml", ".gitignore")
    )
    if not wanted:
        return data
    text = data.decode("utf-8", errors="surrogateescape")
    if rename and is_rename_target(path):
        text = apply_namespace_rename(text)
    if path in PYPROJECT_PATHS:
        text = rewrite_pyproject_text(text, build, root_name)
        if path == "pyproject.toml" and manifest.license:
            text = write_license(text, manifest.license)
    if path == "docker-compose.yml":
        text = rewrite_compose_text(text, build_dir, framework_root, root_name)[0]
    if path == ".gitignore":
        text = rewrite_gitignore_text(text)
    return text.encode("utf-8", errors="surrogateescape")


def _reader(build: str, build_dir: Path, framework_root: Path, manifest: SatelliteManifest):
    locate = carved_file(build_dir)
    rename = not is_app_native(build_dir)
    root_name = _root_name(framework_root, manifest)

    def read(path: str) -> CarryFile:
        source = locate(path)
        if source.is_symlink():
            return CarryFile(path, os.readlink(source), _SYMLINK)
        mode = _EXECUTABLE if source.stat().st_mode & 0o100 else _REGULAR
        data = _transform(
            path,
            source.read_bytes(),
            rename=rename,
            build=build,
            build_dir=build_dir,
            framework_root=framework_root,
            manifest=manifest,
            root_name=root_name,
        )
        return CarryFile(path, data, mode)

    return read


def _build_gates(build_dir: Path) -> list[tuple[str, str]]:
    """`GATE_<id>_OPERATOR_PASS.md` of the BUILD's own `.ai/reports/`, by file name."""
    reports = Path(build_dir) / ".ai" / "reports"
    gates: list[tuple[str, str]] = []
    if not reports.is_dir():
        return gates
    for report in sorted(reports.glob("GATE_*_OPERATOR_PASS.md"), key=lambda p: p.name):
        if not report.is_file():
            continue
        text = report.read_text(encoding="utf-8", errors="replace")
        result = gate_result(text)
        if result == "FAIL":
            reason = accepted_fail(text)
            if reason is not None:
                result = f"FAIL (accepted by the Operator: {reason})"
        gates.append((report.name, result))
    return gates


def plan_framework_promotion(framework_root: Path, build: str) -> SatellitePromotion:
    framework_root = Path(framework_root)
    build_dir = build_dir_of(framework_root, build)  # refusal 1
    recorded = satellite_root(build_dir)
    if recorded is not None:  # refusal 2
        raise ValueError(
            f"{build} is a satellite build (source {recorded}): promote it with promote satellite"
        )
    if not (framework_root / ".git").exists():  # refusal 3
        raise ValueError(f"{framework_root} is not a git repository")
    validate_source(build_dir)  # refusal 4
    manifest = load_satellite_manifest(framework_root)  # refusal 5
    reader = _reader(build, build_dir, framework_root, manifest)
    build_paths = [path for path in carved_paths(build_dir) if path != _ENV]
    plan = plan_carry_into(build, framework_root, build_dir, manifest, build_paths, reader)  # 6
    source, why = read_plan_source(framework_root, build_dir)  # 7
    plan.plan_source = source
    plan.plan_source_why = why
    plan.gates = _build_gates(build_dir)
    plan.deleted = [path for path in plan.deleted if path != _ENV]
    plan.unchanged = [path for path in plan.unchanged if path != _ENV]
    plan.untracked = [path for path in plan.untracked if path != _ENV]
    return plan


# ---------------------------------------------------------------------------------------------
# The steps
# ---------------------------------------------------------------------------------------------


def _carve_write(repo: Path, plan: SatellitePromotion | None) -> str:
    if plan is None:
        raise ValueError(
            "carve:write needs the plan: --resume-from carries no plan, so a window that reaches "
            "carve:write cannot write the carry; run again without --resume-from"
        )
    touched = write_carry(plan)
    return f"{len(touched)} path(s) written"


def _verify_namespace_step(repo: Path) -> str:
    raw = _git(repo, ["ls-files", "-z", "--cached", "--others", "--exclude-standard"]).stdout
    paths = _nul_list(raw)
    findings = verify_namespace(repo, paths)
    if findings:
        shown = "; ".join(findings[:_LISTED_FINDINGS])
        if len(findings) > _LISTED_FINDINGS:
            shown += f"; … {len(findings) - _LISTED_FINDINGS} more"
        raise ValueError(f"{len(findings)} surviving `delta` reference(s): {shown}")
    return "no surviving delta reference"


def _head_paths(repo: Path) -> list[str]:
    return _nul_list(_git(repo, ["ls-tree", "-r", "-z", "--name-only", "HEAD"]).stdout)


def _ignored(repo: Path, paths: list[str]) -> set[str]:
    if not paths:
        return set()
    done = _git(
        repo,
        ["check-ignore", "-z", "--stdin"],
        data=("\0".join(paths) + "\0").encode("utf-8", errors="surrogateescape"),
        check=False,
    )
    return set(_nul_list(done.stdout))


def _literal(path: str) -> str:
    return f":(literal){path}"


def _metadata(repo: Path, build: str, plan: SatellitePromotion | None) -> dict[str, Any]:
    """What the message and the staged set need: the plan's, or re-read from the root and build."""
    if plan is not None and plan.manifest is not None:
        carried = [item.path for item in [*plan.added, *plan.replaced]] + list(plan.unchanged)
        return {
            "manifest": plan.manifest,
            "close_packet": plan.close_packet,
            "build_head": plan.build_head,
            "planned_from": plan.planned_from,
            "gates": plan.gates,
            "source": plan.plan_source,
            "carved": carried,
        }
    manifest = load_satellite_manifest(repo)
    build_dir = build_dir_of(repo, build)
    synthesis, edits = _plan_commits(build_dir)
    source, _why = _source_of(repo, synthesis, edits)  # refusal 8 is the plan's, never a resume's
    return {
        "manifest": manifest,
        "close_packet": _close_packet(repo, build, manifest.branch),
        "build_head": _git_text(build_dir, "rev-parse", "HEAD"),
        "planned_from": _planned_from(synthesis),
        "gates": _build_gates(build_dir),
        "source": source,
        "carved": [path for path in carved_paths(build_dir) if path != _ENV],
    }


def _seal_commit(repo: Path, build: str, plan: SatellitePromotion | None) -> str:
    meta = _metadata(repo, build, plan)
    manifest: SatelliteManifest = meta["manifest"]
    carved = set(meta["carved"])
    # A carved path is staged even where the root ignores it: the plan listed it. A lockfile the
    # root ignores and does not track is the wire's, never the carry's.
    ignored_locks = _ignored(repo, [path for path in LOCKFILES if path not in carved])
    candidates = sorted({*_head_paths(repo), *carved, *LOCKFILES} - {_ENV} - ignored_locks)
    classified = classify(candidates, manifest.rules)
    owned = [path for path in candidates if build_owned(classified[path])]
    # A deletion already staged is in neither the index nor the tree: `git add` would match nothing.
    in_index = set(_nul_list(_git(repo, ["ls-files", "-z"]).stdout))
    stage = [path for path in owned if path in in_index or os.path.lexists(repo / path)]

    if stage:
        _git(
            repo,
            ["add", "-A", "-f", "--pathspec-from-file=-", "--pathspec-file-nul"],
            data="\0".join(_literal(path) for path in stage).encode("utf-8", errors="surrogateescape"),
        )
    staged = _nul_list(_git(repo, ["diff", "--cached", "--name-only", "--no-renames", "-z"]).stdout)
    foreign = sorted(set(staged) - set(owned))
    if foreign:
        raise ValueError(
            "staged path(s) that no build-owned rule stages, committing nothing: "
            + ", ".join(foreign)
        )

    tokens = _nul_list(
        _git(repo, ["diff", "--cached", "--name-status", "--no-renames", "-z"]).stdout
    )
    added = replaced = deleted = 0
    for status, _path in zip(tokens[0::2], tokens[1::2]):
        letter = status[:1]
        if letter == "A":
            added += 1
        elif letter in ("M", "T"):
            replaced += 1
        elif letter == "D":
            deleted += 1
    remaining = sum(1 for path in stage if os.path.lexists(repo / path))
    unchanged = max(remaining - added - replaced, 0)
    summary = f"{added} added, {replaced} replaced, {deleted} deleted, {unchanged} unchanged"

    message = promotion_message(
        build,
        meta["build_head"],
        meta["planned_from"],
        meta["gates"],
        meta["close_packet"],
        manifest.threshold,
        summary,
        meta["source"],
    )
    _git(repo, ["commit", "--allow-empty", "-F", "-"], data=message.encode("utf-8"))
    return _git_text(repo, "rev-parse", "HEAD")


def framework_steps(repo: Path, build: str, plan: SatellitePromotion | None) -> list[Step]:
    repo = Path(repo)
    steps = [
        Step("carve:write", lambda: _carve_write(repo, plan)),
        Step("carve:verify_namespace", lambda: _verify_namespace_step(repo)),
        Step("wire:host_poetry_install", lambda: host_poetry_install(repo)),
        Step("wire:docker_rebuild", lambda: docker_rebuild(repo)),
    ]
    for module in MODULES:
        steps.append(
            Step(
                f"wire:container_poetry_{module}",
                lambda module=module: container_poetry_install(repo, module),
            )
        )
    steps += [
        Step("wire:verify_host_import", lambda: verify_host_import(repo)),
        Step("wire:verify_container_import", lambda: verify_container_import(repo)),
        Step("seal:commit", lambda: _seal_commit(repo, build, plan)),
    ]
    return steps


def promote_framework(
    framework_root: Path,
    build: str,
    plan: SatellitePromotion | None = None,
    *,
    dry_run: bool = False,
    stop_after: str | None = None,
    resume_from: str | None = None,
    on_step: Any | None = None,
) -> RunResult:
    if plan is None and resume_from is None:
        plan = plan_framework_promotion(framework_root, build)
    steps = framework_steps(framework_root, build, plan)
    return run_steps(
        steps,
        dry_run=dry_run,
        stop_after=stop_after,
        resume_from=resume_from,
        on_step=on_step,
    )
