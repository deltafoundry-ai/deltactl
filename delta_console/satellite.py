"""A satellite's manifest and `promote satellite`'s plan and carry (DeltaConsoleRelease §4.1, §4.2).

A satellite is a repository a build is made from (`.ai/source_root`), whose `hard-assets.toml`
holds a `[satellite]` table. Its rules follow the satellite profile: a build-owned path is
`drop`/`build`, a repository-owned one `carry`/`parent`, and every rule states `publish`.

`plan_promotion` runs every refusal, in order, before any write, and reads every byte the carry
writes. From `apply_promotion` on, nothing reads the build and no `delta_console` module is
imported: promoting the console replaces it under the running process.

`plan_publish` and `apply_publish` (§4.4) are the console's one push: exactly the release branch
and the tag, atomically, after reading the remote's two refs with `ls-remote`.

This module is `rich`-free; it does file and git work only.
"""

from __future__ import annotations

import os
import re
import stat
import subprocess
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from delta_console.assets import MANIFEST_FILENAME, PUBLISH_PLAN, AssetRule, parse_rules
from delta_console.assets import classify
from delta_console.assets import tracked_paths
from delta_console.build_records import (
    CLOSE_PACKET_TRAILER,
    SUPERSEDED_BY_TRAILER,
    accepted_fail,
    gate_result,
    satellite_root,
)
from delta_console.layout import read_layout
from delta_console.layout import read_contracts, tracked_files, coverage_violations, boundary_violations
from delta_console.promote_build import PROMOTED_BUILD_TRAILER, is_build_run_state
from delta_console.seed import carried_changes

SATELLITE_TABLE = "satellite"
_SATELLITE_KEYS = frozenset({"threshold", "branch", "release", "claims", "published_branch", "name"})
_DEFAULT_BRANCH = "main"
_DEFAULT_RELEASE = "release"
_DEFAULT_CLAIMS = ("README.md",)

CLAIM_PATH = "unpublished path"
CLAIM_TAG = "tag not on the release branch"
CLAIM_HOME = "home path"

PROMOTION_COMMIT_TRAILER = "Promotion-Commit"
RELEASE_SOURCE_TRAILER = "Release-Source"
SOURCE_COMMIT_TRAILER = "Source-Commit"
PLAN_SOURCE_TRAILER = "Plan-Source"

_GIT_TIMEOUT = 60
_PUSH_TIMEOUT = 300

_TOP_LEVEL_KEYS = ("rule", SATELLITE_TABLE)
_STRING_KEYS = ("threshold", "branch", "release", "published_branch", "name")
_PROFILE = frozenset({("drop", "build"), ("carry", "parent")})
_PLAN_PREFIX = "plan: "
_MODE_FILE = 0o100644
_MODE_EXEC = 0o100755
_MODE_LINK = 0o120000
_REPORTS_DIR = Path(".ai") / "reports"
_LAYOUT_SHOWN = 8


# --------------------------------------------------------------------------------------------
# git
# --------------------------------------------------------------------------------------------


def _run_git(
    cwd: Path, args: list[str], *, input: bytes | None = None, timeout: int = _GIT_TIMEOUT
) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            ["git", *args],
            cwd=cwd,
            input=input,
            stdin=None if input is not None else subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"git {' '.join(args)} timed out after {timeout}s in {cwd}") from exc
    except OSError as exc:
        raise RuntimeError(f"git {' '.join(args)} could not run in {cwd}: {exc}") from exc


def _git(cwd: Path, *args: str) -> str:
    result = _run_git(Path(cwd), list(args))
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(
            f"git {' '.join(args)} failed in {cwd} (exit {result.returncode}): {stderr}"
        )
    return result.stdout.decode("utf-8", errors="surrogateescape")


def _is_ancestor(repo: Path, ancestor: str, descendant: str) -> bool:
    result = _run_git(Path(repo), ["merge-base", "--is-ancestor", ancestor, descendant])
    return result.returncode == 0


# --------------------------------------------------------------------------------------------
# The manifest
# --------------------------------------------------------------------------------------------


@dataclass
class SatelliteManifest:
    """The rules of a satellite's `hard-assets.toml` and its `[satellite]` table."""

    rules: list[AssetRule]
    threshold: str
    branch: str = _DEFAULT_BRANCH
    release: str = _DEFAULT_RELEASE
    claims: tuple[str, ...] | None = None
    published_branch: str = ""
    name: str = ""

    def __post_init__(self) -> None:
        self.claims = tuple(_DEFAULT_CLAIMS if self.claims is None else self.claims)
        if not self.published_branch:
            self.published_branch = self.release


def _valid_claim(claim: object) -> bool:
    if not isinstance(claim, str) or not claim.strip():
        return False
    if claim.startswith("/") or os.path.isabs(claim):
        return False
    return ".." not in claim.split("/")


def parse_satellite_manifest(text: str) -> SatelliteManifest:
    """A satellite's manifest from its TOML text; ValueError on anything outside the profile."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"{MANIFEST_FILENAME} is not valid TOML: {exc}") from exc
    unknown = sorted(set(data) - set(_TOP_LEVEL_KEYS))
    if unknown:
        raise ValueError(
            f"{MANIFEST_FILENAME}: unknown top-level key(s) {', '.join(unknown)} "
            f"(only {', '.join(_TOP_LEVEL_KEYS)})"
        )
    table = data.get(SATELLITE_TABLE)
    if not isinstance(table, dict):
        raise ValueError(
            f"{MANIFEST_FILENAME} is not a satellite's manifest: it has no [{SATELLITE_TABLE}] table"
        )
    unknown = sorted(set(table) - _SATELLITE_KEYS)
    if unknown:
        raise ValueError(
            f"{MANIFEST_FILENAME}: unknown [{SATELLITE_TABLE}] key(s) {', '.join(unknown)} "
            f"(only {', '.join(sorted(_SATELLITE_KEYS))})"
        )
    for key in _STRING_KEYS:
        if key in table and (not isinstance(table[key], str) or not table[key].strip()):
            raise ValueError(f"{MANIFEST_FILENAME}: [{SATELLITE_TABLE}] {key} must be a non-blank string")
    if "threshold" not in table:
        raise ValueError(f"{MANIFEST_FILENAME}: [{SATELLITE_TABLE}] threshold is required")
    branch = table.get("branch", _DEFAULT_BRANCH)
    release = table.get("release", _DEFAULT_RELEASE)
    if branch == release:
        raise ValueError(
            f"{MANIFEST_FILENAME}: [{SATELLITE_TABLE}] branch and release are both {branch!r}: "
            "the working branch is never the release branch"
        )
    claims = table.get("claims")
    if claims is not None:
        if not isinstance(claims, list) or not claims or not all(_valid_claim(c) for c in claims):
            raise ValueError(
                f"{MANIFEST_FILENAME}: [{SATELLITE_TABLE}] claims must be a non-empty list of "
                "non-blank relative paths, none absolute and none holding a `..` segment"
            )

    raw_rules = data.get("rule", [])
    if not isinstance(raw_rules, list) or not all(isinstance(r, dict) for r in raw_rules):
        raise ValueError(f"{MANIFEST_FILENAME}: `rule` must be an array of tables ([[rule]])")
    rules = parse_rules(raw_rules)
    for raw, rule in zip(raw_rules, rules):
        if "publish" not in raw:
            raise ValueError(
                f"{MANIFEST_FILENAME}: rule {rule.index}: a satellite rule must state publish"
            )
        if (rule.promote, rule.source) not in _PROFILE or rule.publish not in (
            True,
            False,
            PUBLISH_PLAN,
        ):
            raise ValueError(
                f"{MANIFEST_FILENAME}: rule {rule.index}: promote = {rule.promote!r} with "
                f"source = {rule.source!r} is outside the satellite profile (build-owned "
                'drop/build or repository-owned carry/parent, publish true, false or "plan")'
            )

    return SatelliteManifest(
        rules=rules,
        threshold=table["threshold"],
        branch=branch,
        release=release,
        claims=tuple(claims) if claims is not None else None,
        published_branch=table.get("published_branch", ""),
        name=table.get("name", ""),
    )


def load_satellite_manifest(repo: Path) -> SatelliteManifest:
    """The manifest in `<repo>/hard-assets.toml`, the working tree's."""
    path = Path(repo) / MANIFEST_FILENAME
    if not path.is_file():
        raise FileNotFoundError(f"no {MANIFEST_FILENAME} in {repo}")
    return parse_satellite_manifest(path.read_text(encoding="utf-8"))


def manifest_at(repo: Path, commit: str) -> SatelliteManifest:
    """The manifest as `commit` holds it, read from git objects."""
    result = _run_git(Path(repo), ["show", f"{commit}:{MANIFEST_FILENAME}"])
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        raise FileNotFoundError(f"no {MANIFEST_FILENAME} at {commit} in {repo}: {stderr}")
    return parse_satellite_manifest(result.stdout.decode("utf-8"))


def build_owned(rule: AssetRule | None) -> bool:
    return rule is not None and rule.promote == "drop"


# --------------------------------------------------------------------------------------------
# The plan
# --------------------------------------------------------------------------------------------


@dataclass
class CarryFile:
    """A file the carry writes: its bytes (a link's target text) and its git mode."""

    path: str
    data: bytes | None = None
    mode: int = _MODE_FILE


def promotion_message(
    build: str,
    build_head: str,
    planned_from: list[tuple[str, str | None]],
    gates: list[tuple[str, str]],
    close_packet: str,
    threshold: str,
    summary: str,
    source: str | None,
) -> str:
    """The promotion commit's message: a title, a body, and the trailers in a paragraph of their own."""
    planned = (
        ", ".join(f"{stem} {sha or 'not recorded'}" for stem, sha in planned_from)
        if planned_from
        else "not recorded"
    )
    gate_text = "; ".join(f"{report} {result}" for report, result in gates) if gates else "none recorded"
    lines = [
        f"promote: {build}'s build-owned paths",
        "",
        f"Build: {build}, HEAD {build_head}.",
        f"Planned from: {planned}.",
        f"Gates: {gate_text}.",
        f"Close packet: {close_packet}.",
        f"Threshold: {threshold}.",
        f"Carried: {summary}.",
        "",
    ]
    if source is not None:
        lines.append(f"{PLAN_SOURCE_TRAILER}: {source}")
    lines.append(f"{PROMOTED_BUILD_TRAILER}: {build}")
    return "\n".join(lines) + "\n"


@dataclass
class SatellitePromotion:
    """Everything a promotion writes, read before the first write."""

    build: str
    build_head: str
    repo: Path
    branch: str
    close_packet: str
    threshold: str
    planned_from: list[tuple[str, str | None]] = field(default_factory=list)
    plan_source: str | None = None
    plan_source_why: str = ""
    gates: list[tuple[str, str]] = field(default_factory=list)
    untracked: list[str] = field(default_factory=list)
    added: list[str] = field(default_factory=list)
    replaced: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    carry_files: list[CarryFile] = field(default_factory=list)

    def triage(self) -> list[str]:
        """`delete  <path>` and `replace <path>`, ordered by path alone."""
        entries = [(path, f"delete  {path}") for path in self.deleted]
        entries += [(path, f"replace {path}") for path in self.replaced]
        return [line for _, line in sorted(entries, key=lambda entry: entry[0])]

    def summary(self) -> str:
        return (
            f"{len(self.added)} added, {len(self.replaced)} replaced, "
            f"{len(self.deleted)} deleted, {len(self.unchanged)} unchanged"
        )

    def message(self) -> str:
        return promotion_message(
            self.build,
            self.build_head,
            self.planned_from,
            self.gates,
            self.close_packet,
            self.threshold,
            self.summary(),
            self.plan_source,
        )


def build_dir_of(framework_root: Path, build: str) -> Path:
    """Refusal 1: `build` names a directory directly under `<framework_root>/data/`, never a path."""
    data = Path(framework_root) / "data"
    if build in ("", ".", "..") or "/" in build:
        raise ValueError(
            f"{build!r} is not a build name: a build is a directory name directly under {data}/"
        )
    build_dir = data / build
    if not build_dir.is_dir():
        raise ValueError(f"no build {build} under {data}/")
    return build_dir


# --------------------------------------------------------------------------------------------
# The plan source
# --------------------------------------------------------------------------------------------


def plan_source(
    planned_from: list[tuple[str, str | None]],
    hand_edits: tuple[tuple[str, str], ...] = (),
    is_ancestor: Callable[[str, str], bool] | None = None,
) -> tuple[str | None, str]:
    """The commit the plan read, moved along each hand-edit that descends from it; else why not."""
    if not planned_from:
        return None, "the build has no plan: commit"
    for stem, sha in planned_from:
        if sha is None:
            return None, f"{stem} records no {SOURCE_COMMIT_TRAILER}"
    recorded = {sha for _, sha in planned_from}
    if len(recorded) > 1:
        listed = ", ".join(f"{stem} {sha[:12]}" for stem, sha in planned_from)
        return None, f"the plan commits read different commits ({listed})"
    source = planned_from[0][1]
    for commit, sha in hand_edits:
        if is_ancestor is not None and not is_ancestor(source, sha):
            return None, (
                f"the hand-edit {commit} records {SOURCE_COMMIT_TRAILER}: {sha[:12]}, "
                f"which does not descend from {source[:12]}"
            )
        source = sha
    return source, ""


def _plan_commits(
    build_dir: Path,
) -> tuple[list[tuple[str, str | None]], list[tuple[str, str]]]:
    """The build's synthesis commits `(stem, Source-Commit)` and hand-edits, oldest first."""
    output = _git(
        Path(build_dir),
        "log",
        "--reverse",
        f"--format=%x1e%H%x1f%s%x1f%(trailers:key={SOURCE_COMMIT_TRAILER},valueonly)",
        "HEAD",
    )
    synthesis: list[tuple[str, str | None]] = []
    hand_edits: list[tuple[str, str]] = []
    for record in output.split("\x1e"):
        fields = record.split("\x1f")
        if len(fields) != 3:
            continue
        commit, subject, trailer = (part.strip() for part in fields)
        if not subject.startswith(_PLAN_PREFIX):
            continue
        rest = subject[len(_PLAN_PREFIX) :]
        if not rest.strip():
            continue
        values = [value.strip() for value in trailer.splitlines() if value.strip()]
        sha = values[0] if values else None
        if " " in rest:
            if sha is not None:
                hand_edits.append((commit[:12], sha))
        else:
            synthesis.append((rest, sha))
    return synthesis, hand_edits


def read_plan_source(repo: Path, build_dir: Path) -> tuple[str | None, str]:
    """`plan_source` over the build's own log; refusal 8 when a recorded commit is off `HEAD`."""
    repo = Path(repo)
    synthesis, hand_edits = _plan_commits(build_dir)
    recorded = [(stem, sha) for stem, sha in synthesis if sha is not None] + list(hand_edits)
    for label, sha in recorded:
        if not _is_ancestor(repo, sha, "HEAD"):
            raise ValueError(
                f"the plan commit {label} records {SOURCE_COMMIT_TRAILER}: {sha}, "
                f"which is not an ancestor of {repo}'s HEAD"
            )
    return plan_source(
        synthesis, tuple(hand_edits), lambda older, newer: _is_ancestor(repo, older, newer)
    )


# --------------------------------------------------------------------------------------------
# Refusals 4 to 7, and the carry plan
# --------------------------------------------------------------------------------------------


def _status_entries(output: str) -> list[tuple[str, str]]:
    """`(XY, path)` pairs of `git status --porcelain -z`; a rename's source is skipped."""
    fields = output.split("\0")
    entries: list[tuple[str, str]] = []
    index = 0
    while index < len(fields):
        item = fields[index]
        index += 1
        if len(item) < 4:
            continue
        code, path = item[:2], item[3:]
        entries.append((code, path))
        if code[0] in "RC" or code[1] in "RC":
            index += 1
    return entries


def _refuse_dirty_repo(repo: Path, manifest: SatelliteManifest) -> list[str]:
    """Refusal 4: on the working branch, clean but for untracked repository-owned files."""
    current = _git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
    if current != manifest.branch:
        raise ValueError(f"{repo} is on {current}, not its working branch {manifest.branch}")
    entries = _status_entries(_git(repo, "status", "--porcelain", "-z", "--untracked-files=all"))
    tracked = [f"{code} {path}" for code, path in entries if code != "??"]
    if tracked:
        raise ValueError(f"{repo} is not clean: {', '.join(tracked)}")
    untracked = sorted(path for code, path in entries if code == "??")
    first = classify(untracked, manifest.rules)
    under_build = [path for path in untracked if build_owned(first[path])]
    if under_build:
        raise ValueError(
            f"{repo} is not clean: untracked under build-owned paths: {', '.join(under_build)}"
        )
    unclassified = [path for path in untracked if first[path] is None]
    if unclassified:
        raise ValueError(
            f"{repo} is not clean: untracked, and no rule of {MANIFEST_FILENAME} classifies: "
            f"{', '.join(unclassified)}"
        )
    return untracked


def _close_packet(repo: Path, build: str, branch: str) -> str:
    """Refusal 5: the newest `Close-Packet: <build>` commit on the branch, not superseded."""
    output = _git(
        repo,
        "log",
        f"--format=%x1e%H%x1f%(trailers:key={CLOSE_PACKET_TRAILER},valueonly)"
        f"%x1f%(trailers:key={SUPERSEDED_BY_TRAILER},valueonly)",
        branch,
        "--",
    )
    for record in output.split("\x1e"):
        fields = record.split("\x1f")
        if len(fields) != 3:
            continue
        commit, packets, superseded = fields
        names = [value.strip() for value in packets.splitlines() if value.strip()]
        if build not in names:
            continue
        others = [value.strip() for value in superseded.splitlines() if value.strip()]
        if others:
            raise ValueError(
                f"{build}'s close packet {commit.strip()[:12]} is superseded: "
                f"{SUPERSEDED_BY_TRAILER}: {', '.join(others)}"
            )
        return commit.strip()
    raise ValueError(f"no {CLOSE_PACKET_TRAILER}: {build} commit on {repo}'s {branch}")


def _refuse_dirty_build(build: str, build_dir: Path) -> None:
    """Refusal 6: the build's tracked files are committed."""
    output = _git(build_dir, "status", "--porcelain", "--untracked-files=no")
    lines = [line for line in output.splitlines() if line.strip()]
    if lines:
        raise ValueError(
            f"the build {build} has uncommitted tracked changes: "
            f"{', '.join(line.strip() for line in lines)}"
        )


def _read_tree_file(root: Path, rel: str) -> CarryFile:
    """A file of a working tree as git sees it: bytes and executable bit, or a link's target."""
    path = Path(root) / rel
    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode):
        return CarryFile(rel, os.fsencode(os.readlink(path)), _MODE_LINK)
    mode = _MODE_EXEC if info.st_mode & stat.S_IXUSR else _MODE_FILE
    return CarryFile(rel, path.read_bytes(), mode)


def _gates(repo: Path, build: str, stems: list[str]) -> list[tuple[str, str]]:
    """Each planned stem's gate report in the repository, and its result, by report name."""
    gates: dict[str, str] = {}
    for stem in stems:
        name = f"GATE_{stem}_{build}.md"
        report = Path(repo) / _REPORTS_DIR / name
        if not report.is_file():
            continue
        text = report.read_text(encoding="utf-8")
        result = gate_result(text)
        reason = accepted_fail(text)
        if result == "FAIL" and reason is not None:
            result = f"FAIL (accepted by the Operator: {reason})"
        gates[name] = result
    return sorted(gates.items())


def plan_carry_into(
    build: str,
    repo: Path,
    build_dir: Path,
    manifest: SatelliteManifest,
    build_paths: list[str],
    read: Callable[[str], CarryFile],
) -> SatellitePromotion:
    """Refusals 4 to 7, then the build-owned paths sorted into added, replaced, deleted, unchanged."""
    repo, build_dir = Path(repo), Path(build_dir)
    untracked = _refuse_dirty_repo(repo, manifest)
    close_packet = _close_packet(repo, build, manifest.branch)
    _refuse_dirty_build(build, build_dir)

    repo_paths = tracked_paths(repo)
    carried = sorted({path for path in build_paths if not is_build_run_state(path)})
    repo_rules = classify(repo_paths, manifest.rules)
    build_rules = classify(carried, manifest.rules)
    unclassified = [f"{path} (repository)" for path in repo_paths if repo_rules[path] is None]
    unclassified += [f"{path} (build)" for path in carried if build_rules[path] is None]
    if unclassified:
        raise ValueError(
            f"no rule of {MANIFEST_FILENAME} classifies: {', '.join(unclassified)}"
        )

    plan = SatellitePromotion(
        build=build,
        build_head=_git(build_dir, "rev-parse", "HEAD").strip(),
        repo=repo,
        branch=manifest.branch,
        close_packet=close_packet,
        threshold=manifest.threshold,
        untracked=untracked,
    )
    synthesis, _ = _plan_commits(build_dir)
    plan.planned_from = synthesis
    plan.gates = _gates(repo, build, [stem for stem, _ in synthesis])

    in_repo = set(repo_paths)
    for path in carried:
        if not build_owned(build_rules[path]):
            continue
        theirs = read(path)
        if path not in in_repo:
            plan.added.append(path)
            plan.carry_files.append(theirs)
            continue
        ours = _read_tree_file(repo, path)
        if (ours.data, ours.mode) == (theirs.data, theirs.mode):
            plan.unchanged.append(path)
        else:
            plan.replaced.append(path)
            plan.carry_files.append(theirs)
    in_build = set(carried)
    plan.deleted = [
        path for path in repo_paths if build_owned(repo_rules[path]) and path not in in_build
    ]
    return plan


# --------------------------------------------------------------------------------------------
# Refusals 9 and 10, and plan_promotion
# --------------------------------------------------------------------------------------------


def _refuse_layout(build: str, build_dir: Path, repo: Path, source: str | None) -> None:
    """Refusal 9: Core's layout check over the build, against the directives at the plan source."""
    commit = source if source is not None else _git(repo, "rev-parse", "HEAD").strip()
    layout = read_layout(read_contracts(repo, commit))
    tracked = tracked_files(build_dir)
    findings = coverage_violations(layout, tracked) + boundary_violations(build_dir, layout, tracked)
    if not findings:
        return
    shown = "; ".join(findings[:_LAYOUT_SHOWN])
    if len(findings) > _LAYOUT_SHOWN:
        shown += f"; … {len(findings) - _LAYOUT_SHOWN} more"
    raise ValueError(
        f"the layout check fails for {build} against the directives at {commit[:12]} "
        f"({len(findings)} finding(s)): {shown}"
    )


def _refuse_carried(build: str, build_dir: Path) -> None:
    """Refusal 10: a seeded build's carried paths are as its seed made them."""
    changes = carried_changes(build_dir)
    if changes:
        raise ValueError(f"carried path(s) changed in {build} since its seed: {', '.join(changes)}")


def plan_promotion(framework_root: Path, build: str, repo: Path) -> SatellitePromotion:
    """Every refusal, in order, then the plan holding every byte the carry writes."""
    repo = Path(repo)
    build_dir = build_dir_of(framework_root, build)
    source_root = satellite_root(build_dir)
    if source_root is None:
        raise ValueError(f"{build} is not a satellite build: it has no .ai/source_root")
    if Path(source_root).expanduser().resolve() != repo.resolve():
        raise ValueError(f"{build} was built from {source_root}, not {repo}")
    manifest = load_satellite_manifest(repo)
    plan = plan_carry_into(
        build,
        repo,
        build_dir,
        manifest,
        tracked_paths(build_dir),
        lambda rel: _read_tree_file(build_dir, rel),
    )
    plan.plan_source, plan.plan_source_why = read_plan_source(repo, build_dir)
    _refuse_layout(build, build_dir, repo, plan.plan_source)
    _refuse_carried(build, build_dir)
    return plan


# --------------------------------------------------------------------------------------------
# The carry: no build read and no delta_console import from here on
# --------------------------------------------------------------------------------------------


def _remove_empty_parents(repo: Path, rel: str) -> None:
    parent = (Path(repo) / rel).parent
    root = Path(repo)
    while parent != root:
        try:
            parent.rmdir()
        except OSError:
            return
        parent = parent.parent


def write_carry(plan: SatellitePromotion) -> list[str]:
    """Delete the deleted paths, write the added and replaced ones; the touched paths, sorted."""
    repo = Path(plan.repo)
    touched: list[str] = []
    for rel in plan.deleted:
        target = repo / rel
        if os.path.lexists(target):
            os.unlink(target)
        _remove_empty_parents(repo, rel)
        touched.append(rel)
    for carry in plan.carry_files:
        target = repo / carry.path
        target.parent.mkdir(parents=True, exist_ok=True)
        if os.path.lexists(target):
            os.unlink(target)
        data = carry.data or b""
        if carry.mode == _MODE_LINK:
            os.symlink(os.fsdecode(data), target)
        else:
            target.write_bytes(data)
            os.chmod(target, 0o755 if carry.mode == _MODE_EXEC else 0o644)
        touched.append(carry.path)
    return sorted(touched)


def apply_promotion(plan: SatellitePromotion) -> str:
    """Write the carry, stage each touched path literally, commit `--allow-empty`; the new HEAD."""
    repo = Path(plan.repo)
    touched = write_carry(plan)
    if touched:
        spec = b"\0".join(os.fsencode(f":(literal){rel}") for rel in touched)
        added = _run_git(
            repo, ["add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul"], input=spec
        )
        if added.returncode != 0:
            raise RuntimeError(
                f"git add failed in {repo}: {added.stderr.decode('utf-8', errors='replace').strip()}"
            )
    committed = _run_git(
        repo, ["commit", "--allow-empty", "-F", "-"], input=plan.message().encode("utf-8")
    )
    if committed.returncode != 0:
        raise RuntimeError(
            f"git commit failed in {repo}: "
            f"{committed.stderr.decode('utf-8', errors='replace').strip()}"
        )
    return _git(repo, "rev-parse", "HEAD").strip()


# --------------------------------------------------------------------------------------------
# The claims list (§4.3)
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Claim:
    """A reference in a published claims file to something outside the published tree."""

    file: str
    line: int
    token: str
    kind: str

    def render(self) -> str:
        return f"{self.file}:{self.line}: {self.token} ({self.kind})"


_CODE_SPAN = re.compile(r"`([^`]+)`")
_INLINE_LINK = re.compile(r"\]\(\s*(<[^>]*>|[^)\s]+)")
_REFERENCE_DEF = re.compile(r"^\s{0,3}\[[^\]]+\]:\s*(<[^>]*>|\S+)")
_WORD = re.compile(r"\S+")
_HOME_STOP = frozenset(" \t\r\n\f\v`)\"'<>")
_HOME_TRAILING = ".,;:"


def _normalize_token(raw: str) -> str:
    """A token as a path: no URL, no `#fragment`, no leading `./`, no trailing `/`."""
    token = raw.strip()
    if token.startswith("<") and token.endswith(">"):
        token = token[1:-1].strip()
    if "://" in token or token.startswith("mailto:"):
        return ""
    token = token.split("#", 1)[0]
    while token.startswith("./"):
        token = token[2:]
    return token.rstrip("/")


def _claim_tokens_at(line: str) -> list[tuple[int, str]]:
    """`(position, token)` of each backtick-span word and link target, by position, once each."""
    found: list[tuple[int, str]] = []
    for span in _CODE_SPAN.finditer(line):
        for word in _WORD.finditer(span.group(1)):
            found.append((span.start(1) + word.start(), word.group(0)))
    for link in _INLINE_LINK.finditer(line):
        found.append((link.start(1), link.group(1)))
    definition = _REFERENCE_DEF.match(line)
    if definition is not None:
        found.append((definition.start(1), definition.group(1)))
    tokens: list[tuple[int, str]] = []
    seen: set[str] = set()
    for position, raw in sorted(found, key=lambda item: item[0]):
        token = _normalize_token(raw)
        if token and token not in seen:
            seen.add(token)
            tokens.append((position, token))
    return tokens


def claim_tokens(line: str) -> list[str]:
    """The candidate tokens of one line: backtick-span words and link targets, normalized."""
    return [token for _, token in _claim_tokens_at(line)]


def _home_paths_at(line: str, home: str) -> list[tuple[int, str]]:
    """`(position, path)` of each path under the real home, anywhere in the line."""
    found: list[tuple[int, str]] = []
    if not home or home == "/":
        return found
    start = line.find(home)
    while start != -1:
        after = start + len(home)
        following = line[after] if after < len(line) else ""
        if not (following and (following.isalnum() or following in "_.-")):
            end = after
            while end < len(line) and line[end] not in _HOME_STOP:
                end += 1
            found.append((start, line[start:end].rstrip(_HOME_TRAILING)))
            start = line.find(home, end if end > start else start + 1)
        else:
            start = line.find(home, start + 1)
    return found


# --------------------------------------------------------------------------------------------
# The release (§4.3)
# --------------------------------------------------------------------------------------------

_ZERO_SHA = "0" * 40


@dataclass
class Release:
    """Everything `apply_release` writes, read before the first write."""

    repo: Path
    tag: str
    branch: str
    release: str
    commit: str
    promotion: str
    build: str
    entries: list[tuple[str, str, str]]
    tip: str | None
    claims: list[Claim] = field(default_factory=list)
    claims_unread: list[str] = field(default_factory=list)
    plan_source: str | None = None
    plan_entries: int = 0
    plan_note: str = ""

    def claims_summary(self) -> str:
        if not self.claims:
            return "no references outside the published tree"
        return f"{len(self.claims)} reference(s) outside the published tree"

    def message(self) -> str:
        lines = [
            f"release: {self.tag}",
            "",
            f"The promotion of {self.build}, released from {self.commit[:12]}.",
            "",
            f"{PROMOTION_COMMIT_TRAILER}: {self.promotion}",
            f"{RELEASE_SOURCE_TRAILER}: {self.commit}",
        ]
        if self.plan_source is not None:
            lines.append(f"{PLAN_SOURCE_TRAILER}: {self.plan_source}")
        return "\n".join(lines) + "\n"


def _resolve(repo: Path, rev: str) -> str | None:
    result = _run_git(Path(repo), ["rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"])
    if result.returncode != 0:
        return None
    return result.stdout.decode("utf-8").strip() or None


def _trailer(repo: Path, commit: str, key: str) -> str | None:
    """The first value of trailer `key` on `commit`, or None."""
    output = _git(repo, "log", "-1", f"--format=%(trailers:key={key},valueonly)", commit, "--")
    values = [value.strip() for value in output.splitlines() if value.strip()]
    return values[0] if values else None


def _tree_entries(repo: Path, commit: str) -> list[tuple[str, str, str]]:
    """`(mode, sha, path)` of every entry of `commit`'s whole tree."""
    output = _git(repo, "ls-tree", "-r", "-z", "--full-tree", commit)
    entries: list[tuple[str, str, str]] = []
    for item in output.split("\0"):
        if not item:
            continue
        meta, _, path = item.partition("\t")
        mode, _, rest = meta.partition(" ")
        _, _, sha = rest.partition(" ")
        entries.append((mode, sha, path))
    return entries


def _refuse_tag(repo: Path, tag: str) -> None:
    """Refusal 1: a well-formed tag that does not exist yet."""
    if not tag or tag.startswith("-"):
        raise ValueError(f"{tag!r} is not a valid tag name")
    formatted = _run_git(repo, ["check-ref-format", f"refs/tags/{tag}"])
    if formatted.returncode != 0:
        raise ValueError(f"{tag!r} is not a valid tag name (git check-ref-format refs/tags/{tag})")
    exists = _run_git(repo, ["rev-parse", "--verify", "--quiet", f"refs/tags/{tag}"])
    if exists.returncode == 0:
        raise ValueError(f"the tag {tag} already exists in {repo}")


def _refuse_checked_out(repo: Path, release: str) -> None:
    """Refusal 2: no worktree of the repository has the release branch checked out."""
    output = _git(repo, "worktree", "list", "--porcelain")
    wanted = f"branch refs/heads/{release}"
    if any(line.strip() == wanted for line in output.splitlines()):
        raise ValueError(f"{repo} has {release} checked out: a release never touches a worktree")


def _promotion_behind(repo: Path, commit: str) -> tuple[str, str]:
    """Refusal 4: the first `Promoted-Build` commit of `git log --first-parent C`, by trailer."""
    output = _git(
        repo,
        "log",
        "--first-parent",
        f"--format=%x1e%H%x1f%(trailers:key={PROMOTED_BUILD_TRAILER},valueonly)",
        commit,
        "--",
    )
    for record in output.split("\x1e"):
        fields = record.split("\x1f")
        if len(fields) != 2:
            continue
        sha, trailer = fields
        builds = [value.strip() for value in trailer.splitlines() if value.strip()]
        if builds:
            return sha.strip(), builds[0]
    raise ValueError(
        f"no promotion behind {commit[:12]}: no commit of git log --first-parent {commit[:12]} "
        f"carries {PROMOTED_BUILD_TRAILER}"
    )


def _refuse_build_owned_changes(repo: Path, promotion: str, commit: str, build: str) -> None:
    """Refusal 5: no path changed since `P` is build-owned under P's manifest or C's."""
    changed = [
        path
        for path in _git(repo, "diff", "--name-only", "--no-renames", "-z", promotion, commit).split("\0")
        if path
    ]
    if not changed:
        return
    at_promotion = classify(changed, manifest_at(repo, promotion).rules)
    at_commit = classify(changed, manifest_at(repo, commit).rules)
    owned = sorted(
        path for path in changed if build_owned(at_promotion[path]) or build_owned(at_commit[path])
    )
    if owned:
        raise ValueError(
            f"build-owned path(s) changed since the promotion {promotion} ({build}): "
            f"{', '.join(owned)}"
        )


def _refuse_published_remote(repo: Path, release: str, published_branch: str) -> None:
    """Refusal 6: with no local release branch, no remote-tracking published branch is a release."""
    remotes = [name.strip() for name in _git(repo, "remote").splitlines() if name.strip()]
    for remote in remotes:
        ref = f"refs/remotes/{remote}/{published_branch}"
        sha = _resolve(repo, ref)
        if sha is None or _trailer(repo, sha, RELEASE_SOURCE_TRAILER) is None:
            continue
        raise ValueError(
            f"{release} has been published: {ref} is at {sha}, a release commit, and {repo} has "
            f"no local {release} branch; a fix is the next version: restore {release} from it "
            f"(git branch {release} {ref}) and release again"
        )


def _refuse_released(repo: Path, release: str, tip: str, commit: str) -> None:
    """Refusals 7 and 8: `C` not released already, and the release moving forward."""
    output = _git(
        repo, "log", f"--format=%x1e%H%x1f%(trailers:key={RELEASE_SOURCE_TRAILER},valueonly)", tip, "--"
    )
    for record in output.split("\x1e"):
        fields = record.split("\x1f")
        if len(fields) != 2:
            continue
        sha, sources = fields
        if commit in [value.strip() for value in sources.splitlines()]:
            raise ValueError(
                f"{commit[:12]} is already released on {release}: {sha.strip()[:12]} carries "
                f"{RELEASE_SOURCE_TRAILER}: {commit}"
            )
    released = _trailer(repo, tip, RELEASE_SOURCE_TRAILER)
    if released is None:
        raise ValueError(
            f"the tip of {release}, {tip[:12]}, carries no {RELEASE_SOURCE_TRAILER}: "
            "it was not made by promote release"
        )
    if not _is_ancestor(repo, released, commit):
        raise ValueError(
            f"{release}'s tip released {released[:12]}, which is not in the history of "
            f"{commit[:12]}: a release only moves forward"
        )


def _explicit_claims(repo: Path, commit: str) -> tuple[str, ...] | None:
    """The `[satellite] claims` the manifest at `commit` states, or None when it states none."""
    text = _git(repo, "show", f"{commit}:{MANIFEST_FILENAME}")
    claims = tomllib.loads(text).get(SATELLITE_TABLE, {}).get("claims")
    return tuple(claims) if claims is not None else None


def _peeled_tags(repo: Path) -> list[tuple[str, str]]:
    """`(name, commit)` of every repository tag, an annotated tag peeled to its commit."""
    output = _git(
        repo,
        "for-each-ref",
        "--format=%(refname:strip=2)%00%(objectname)%00%(*objectname)",
        "refs/tags",
    )
    tags: list[tuple[str, str]] = []
    for line in output.splitlines():
        name, _, rest = line.partition("\0")
        target, _, peeled = rest.partition("\0")
        tags.append((name, peeled or target))
    return tags


def _collect_claims(
    repo: Path,
    tag: str,
    tip: str | None,
    files: list[tuple[str, str]],
    tracked: list[str],
    published: set[str],
) -> list[Claim]:
    """Each claims file's references outside the published tree, by line then position."""
    tracked_set = set(tracked)
    tracked_dirs: set[str] = set()
    for path in tracked:
        parts = path.split("/")
        for index in range(1, len(parts)):
            tracked_dirs.add("/".join(parts[:index]))
    published_dirs: set[str] = set()
    for path in published:
        parts = path.split("/")
        for index in range(1, len(parts)):
            published_dirs.add("/".join(parts[:index]))
    unreleased_tags: set[str] = set()
    for name, target in _peeled_tags(repo):
        if name == tag:
            continue
        if tip is None or not _is_ancestor(repo, target, tip):
            unreleased_tags.add(name)
    home = str(Path.home())

    claims: list[Claim] = []
    for name, blob in files:
        text = _git(repo, "cat-file", "blob", blob)
        for number, line in enumerate(text.splitlines(), start=1):
            found: list[tuple[int, str, str]] = []
            for position, token in _claim_tokens_at(line):
                if token in tracked_set and token not in published:
                    found.append((position, token, CLAIM_PATH))
                elif token in tracked_dirs and token not in tracked_set and token not in published_dirs:
                    found.append((position, token, CLAIM_PATH))
                if token in unreleased_tags:
                    found.append((position, token, CLAIM_TAG))
            for position, path in _home_paths_at(line, home):
                found.append((position, path, CLAIM_HOME))
            for _, token, kind in sorted(found, key=lambda item: item[0]):
                claims.append(Claim(name, number, token, kind))
    return claims


def plan_release(repo: Path, tag: str, commit: str | None = None) -> Release:
    """Every refusal, in order, before any write; then the tree entries and the claims list."""
    repo = Path(repo)
    _refuse_tag(repo, tag)
    working = load_satellite_manifest(repo)
    branch, release = working.branch, working.release
    _refuse_checked_out(repo, release)

    rev = commit if commit is not None else f"refs/heads/{branch}"
    target = _resolve(repo, rev)
    if target is None:
        raise ValueError(f"{rev} does not resolve to a commit in {repo}")
    if _resolve(repo, f"refs/heads/{branch}") is None or not _is_ancestor(
        repo, target, f"refs/heads/{branch}"
    ):
        raise ValueError(f"{target[:12]} is not in the history of {repo}'s working branch {branch}")

    promotion, build = _promotion_behind(repo, target)
    _refuse_build_owned_changes(repo, promotion, target, build)

    tip = _resolve(repo, f"refs/heads/{release}")
    if tip is None:
        _refuse_published_remote(repo, release, working.published_branch)
    else:
        _refuse_released(repo, release, tip, target)

    manifest = manifest_at(repo, target)
    commit_entries = _tree_entries(repo, target)
    tracked = [path for _, _, path in commit_entries]
    rules = classify(tracked, manifest.rules)
    unclassified = [path for path in tracked if rules[path] is None]
    if unclassified:
        raise ValueError(
            f"no rule of {MANIFEST_FILENAME} at {target[:12]} classifies: {', '.join(unclassified)}"
        )

    source = _trailer(repo, promotion, PLAN_SOURCE_TRAILER)
    if source is not None:
        resolved = _resolve(repo, source)
        if resolved is None or not _is_ancestor(repo, resolved, promotion):
            raise ValueError(
                f"the promotion {promotion[:12]} records {PLAN_SOURCE_TRAILER}: {source}, which is "
                "not an ancestor of it: its directives cannot be published"
            )
        source = resolved

    entries = [entry for entry in commit_entries if rules[entry[2]].publish is True]
    plan_commit = source if source is not None else promotion
    plan_candidates = _tree_entries(repo, plan_commit)
    plan_rules = classify([path for _, _, path in plan_candidates], manifest.rules)
    planned = [
        entry
        for entry in plan_candidates
        if plan_rules[entry[2]] is not None and plan_rules[entry[2]].publish == PUBLISH_PLAN
    ]
    entries = sorted(entries + planned, key=lambda entry: entry[2])
    if not entries:
        raise ValueError(f"nothing to release: no path of {target[:12]} is published")
    if tip is not None and entries == sorted(_tree_entries(repo, tip), key=lambda entry: entry[2]):
        raise ValueError(
            f"nothing to release: the published paths of {target[:12]} equal {release}'s tip "
            f"{tip[:12]}"
        )

    published_from = {path: (sha, target) for _, sha, path in entries}
    for _, sha, path in planned:
        published_from[path] = (sha, plan_commit)
    explicit = _explicit_claims(repo, target)
    unread: list[str] = []
    if explicit is not None:
        missing = [name for name in explicit if name not in published_from]
        if missing:
            raise ValueError(f"claims file(s) not published at {target[:12]}: {', '.join(missing)}")
        names = list(explicit)
    else:
        names = []
        for name in _DEFAULT_CLAIMS:
            if name in published_from:
                names.append(name)
            else:
                unread.append(f"{name}: not in the published tree of {target[:12]}; no claims read")

    plan = Release(
        repo=repo,
        tag=tag,
        branch=branch,
        release=release,
        commit=target,
        promotion=promotion,
        build=build,
        entries=entries,
        tip=tip,
        claims_unread=unread,
        plan_source=source,
        plan_entries=len(planned),
    )
    if planned and source is None:
        plan.plan_note = (
            f"the promotion {promotion[:12]} records no Plan-Source: the publish = \"plan\" paths "
            "are published as it holds them"
        )
    plan.claims = _collect_claims(
        repo,
        tag,
        tip,
        [(name, published_from[name][0]) for name in names],
        tracked,
        set(published_from),
    )
    return plan


def _git_env(repo: Path, args: list[str], env: dict[str, str], input: bytes | None = None) -> str:
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=repo,
            input=input,
            stdin=None if input is not None else subprocess.DEVNULL,
            capture_output=True,
            timeout=_GIT_TIMEOUT,
            env=env,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"git {args[0]} timed out after {_GIT_TIMEOUT}s in {repo}") from exc
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git {args[0]} failed in {repo} (exit {result.returncode}): {stderr}")
    return result.stdout.decode("utf-8").strip()


def apply_release(plan: Release) -> str:
    """The release commit from the plan's entries, in a temporary index; ref, then tag; the commit."""
    repo = Path(plan.repo)
    with tempfile.TemporaryDirectory(prefix="deltactl-release-") as scratch:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(scratch) / "index"))
        _git_env(repo, ["read-tree", "--empty"], env)
        info = b"".join(
            f"{mode} {sha} 0\t".encode("utf-8") + os.fsencode(path) + b"\0"
            for mode, sha, path in plan.entries
        )
        _git_env(repo, ["update-index", "-z", "--index-info"], env, input=info)
        tree = _git_env(repo, ["write-tree"], env)
    parent = ["-p", plan.tip] if plan.tip is not None else []
    new = _git(repo, "commit-tree", tree, *parent, "-m", plan.message()).strip()

    ref = f"refs/heads/{plan.release}"
    old = plan.tip if plan.tip is not None else _ZERO_SHA
    updated = _run_git(repo, ["update-ref", ref, new, old])
    if updated.returncode != 0:
        stderr = updated.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(f"{ref} moved since the plan read it; nothing released: {stderr}")

    tagged = _run_git(repo, ["tag", "-a", plan.tag, "-m", plan.tag, new])
    if tagged.returncode != 0:
        err = tagged.stderr.decode("utf-8", errors="replace").strip()
        if plan.tip is None:
            _git(repo, "update-ref", "-d", ref, new)
            raise ValueError(f"tag {plan.tag} failed; {ref} removed: {err}")
        _git(repo, "update-ref", ref, plan.tip, new)
        raise ValueError(f"tag {plan.tag} failed; {ref} moved back to {plan.tip[:12]}: {err}")
    return new


# --------------------------------------------------------------------------------------------
# promote publish (§4.4): the console's one push
# --------------------------------------------------------------------------------------------


@dataclass
class Publish:
    """Everything `apply_publish` pushes, and the remote's two refs as `plan_publish` read them."""

    repo: Path
    tag: str
    remote: str
    release: str
    published_branch: str
    tip: str
    tag_object: str
    remote_branch: str | None
    remote_tag: str | None

    def refspecs(self) -> list[str]:
        return [
            f"refs/heads/{self.release}:refs/heads/{self.published_branch}",
            f"refs/tags/{self.tag}:refs/tags/{self.tag}",
        ]

    def argv(self) -> list[str]:
        return ["git", "push", "--atomic", "--no-follow-tags", self.remote, *self.refspecs()]

    @property
    def published(self) -> bool:
        return self.remote_branch == self.tip and self.remote_tag == self.tag_object


def _rev_parse(repo: Path, rev: str) -> str | None:
    result = _run_git(repo, ["rev-parse", "--verify", "--quiet", rev])
    if result.returncode != 0:
        return None
    return result.stdout.decode("utf-8").strip() or None


def _ls_remote(repo: Path, remote: str, branch: str, tag: str) -> tuple[str | None, str | None]:
    """The remote's `refs/heads/<branch>` and `refs/tags/<tag>` (each exactly, unpeeled), or None.

    Raises RuntimeError when the remote cannot be read.
    """
    branch_ref, tag_ref = f"refs/heads/{branch}", f"refs/tags/{tag}"
    result = _run_git(repo, ["ls-remote", remote, branch_ref, tag_ref], timeout=_PUSH_TIMEOUT)
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git ls-remote {remote} failed in {repo} (exit {result.returncode}): {stderr}")
    found: dict[str, str] = {}
    for line in result.stdout.decode("utf-8", errors="surrogateescape").splitlines():
        sha, _, name = line.partition("\t")
        found[name.strip()] = sha.strip()
    return found.get(branch_ref), found.get(tag_ref)


def plan_publish(repo: Path, tag: str, remote: str) -> Publish:
    """Every refusal before any push: the local refs, then the remote's, read with `ls-remote`."""
    repo = Path(repo)
    manifest = load_satellite_manifest(repo)
    release, published = manifest.release, manifest.published_branch

    formatted = _run_git(repo, ["check-ref-format", f"refs/heads/{published}"])
    if formatted.returncode != 0:
        raise ValueError(
            f"published_branch {published!r} is not a valid branch name "
            f"(git check-ref-format refs/heads/{published})"
        )

    remotes = [name.strip() for name in _git(repo, "remote").splitlines() if name.strip()]
    if not remotes:
        raise ValueError(
            f"{repo} has no remote: the Operator adds the release remote "
            "(git remote add <name> <url>); the console never does"
        )
    if remote not in remotes:
        raise ValueError(f"{repo} has no remote {remote!r}; its remotes: {', '.join(remotes)}")

    tip = _rev_parse(repo, f"refs/heads/{release}")
    if tip is None:
        raise ValueError(f"{repo} has no release branch {release}: promote release first")
    tag_object = _rev_parse(repo, f"refs/tags/{tag}")
    if tag_object is None:
        raise ValueError(f"{repo} has no tag {tag}")
    tag_commit = _rev_parse(repo, f"refs/tags/{tag}^{{commit}}")
    if tag_commit is None:
        raise ValueError(f"the tag {tag} in {repo} does not point at a commit")

    if tag_commit != tip and not _is_ancestor(repo, tag_commit, tip):
        raise ValueError(
            f"the tag {tag} ({tag_commit[:12]}) is not on {release} ({tip[:12]}): "
            "only a release's tag is published"
        )

    remote_branch, remote_tag = _ls_remote(repo, remote, published, tag)

    if remote_tag is not None and remote_tag != tag_object:
        raise ValueError(
            f"{remote} already has the tag {tag} at {remote_tag}, not {tag_object}: "
            "a published tag is never moved"
        )
    if remote_branch is not None:
        if _run_git(repo, ["cat-file", "-e", remote_branch]).returncode != 0:
            raise ValueError(
                f"{remote}'s {published} is at {remote_branch}, which {repo} does not hold: "
                f"git fetch {remote} and look first"
            )
        if not _is_ancestor(repo, remote_branch, tip):
            raise ValueError(
                f"{remote}'s {published} is at {remote_branch[:12]}, which is not an ancestor of "
                f"{release} ({tip[:12]}): a publish is never forced"
            )
    if remote_tag == tag_object and remote_branch != tip:
        raise ValueError(
            f"{remote} already has the tag {tag}, but its {published} is at "
            f"{remote_branch or 'nothing'}, not {release}'s tip {tip[:12]}: "
            "publish the newest release's tag"
        )
    if remote_branch == tip and remote_tag is None and tag_commit == tip:
        raise ValueError(
            f"{remote}'s {published} is already at {release}'s tip {tip[:12]} without the tag "
            f"{tag}, which is at that tip: the remote changed outside promote publish"
        )

    return Publish(
        repo=repo,
        tag=tag,
        remote=remote,
        release=release,
        published_branch=published,
        tip=tip,
        tag_object=tag_object,
        remote_branch=remote_branch,
        remote_tag=remote_tag,
    )


def apply_publish(plan: Publish) -> list[tuple[str, str | None, str]]:
    """The atomic push, its output streamed; then both refs read back: `(ref, old, new)` each."""
    repo = Path(plan.repo)
    argv = plan.argv()
    try:
        result = subprocess.run(argv, cwd=repo, stdin=subprocess.DEVNULL, timeout=_PUSH_TIMEOUT)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"git push timed out after {_PUSH_TIMEOUT}s; read {plan.remote} before publishing again"
        ) from exc
    except OSError as exc:
        raise RuntimeError(f"git push could not run in {repo}: {exc}") from exc
    if result.returncode != 0:
        raise RuntimeError(
            f"git push to {plan.remote} failed (exit {result.returncode}): "
            "nothing published (the push is atomic)"
        )

    branch_ref = f"refs/heads/{plan.published_branch}"
    tag_ref = f"refs/tags/{plan.tag}"
    remote_branch, remote_tag = _ls_remote(repo, plan.remote, plan.published_branch, plan.tag)
    if remote_branch != plan.tip or remote_tag != plan.tag_object:
        raise RuntimeError(
            f"the push to {plan.remote} exited 0, but reading it back gives {branch_ref} at "
            f"{remote_branch or 'nothing'} (pushed {plan.tip}) and {tag_ref} at "
            f"{remote_tag or 'nothing'} (pushed {plan.tag_object})"
        )
    return [
        (branch_ref, plan.remote_branch, plan.tip),
        (tag_ref, plan.remote_tag, plan.tag_object),
    ]
