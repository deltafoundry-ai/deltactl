"""A satellite's manifest, the promotion of a closed build into it, and its releases. Git and file
work, and one publication to a remote.

A promotion is planned whole, every refusal and every carried byte, before anything is written.
From `apply_promotion` on nothing reads the build and nothing is imported: promoting the console
replaces it under the running process.

A release is planned whole too, then committed from git objects through an index of its own: the
working tree, the index and the working branch are never touched.

Only a publication writes to a remote: the release branch and its tag, atomically, never forced.
It too is planned whole, every refusal made before anything is sent.
"""

import glob
import os
import re
import stat
import subprocess
import tempfile
import tomllib
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Final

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
from delta_console.layout import (
    read_contracts,
    tracked_files,
    coverage_violations,
    boundary_violations,
)
from delta_console.promote_build import PROMOTED_BUILD_TRAILER, is_build_run_state
from delta_console.seed import carried_changes

SATELLITE_TABLE: str = "satellite"
_SATELLITE_KEYS: frozenset[str] = frozenset(
    {
        "threshold",
        "branch",
        "release",
        "claims",
        "published_branch",
        "name",
        "license",
        "release_remote",
    }
)
_DEFAULT_BRANCH: str = "main"
_DEFAULT_RELEASE: str = "release"
_DEFAULT_CLAIMS: tuple[str, ...] = ("README.md",)
CLAIM_PATH: str = "unpublished path"
CLAIM_TAG: str = "tag not on the release branch"
CLAIM_HOME: str = "home path"
PROMOTION_COMMIT_TRAILER: Final[str] = "Promotion-Commit"
RELEASE_SOURCE_TRAILER: Final[str] = "Release-Source"
DOCS_SOURCE_TRAILER: Final[str] = "Docs-Source"
DOCS_ADDED: Final[str] = "added"
DOCS_CHANGED: Final[str] = "changed"
DOCS_DELETED: Final[str] = "deleted"
SOURCE_COMMIT_TRAILER: str = "Source-Commit"
PLAN_SOURCE_TRAILER: str = "Plan-Source"
_GIT_TIMEOUT: int = 60
_PUSH_TIMEOUT: int = 300
RECORDS_DIR: str = ".ai/reports/builds"

_TOP_LEVEL_TABLES = ("rule", SATELLITE_TABLE)
_PLAN_PREFIX = "plan: "
_SYNTHESIS_RE = re.compile(r"plan: (\S+)")
_RECORD_MODES = ("100644", "100755")
_STAGE_ARGS = ("add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul")
_MAX_FINDINGS_SHOWN = 8

# One entry of `git ls-tree`: mode, type, object, path.
_Entry = tuple[str, str, str, str]
# A code span opens and closes on backtick runs of one length, so a fence line is no span.
_SPAN_RE = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)")
_LINK_RE = re.compile(
    r"\]\(\s*(<[^<>]*>|(?:[^\s()]|\([^\s()]*\))+)"
    r"""(?:\s+(?:"[^"]*"|'[^']*'|\([^()]*\)))?\s*\)"""
)
_REFERENCE_RE = re.compile(r"^\s*\[(?!\^)[^\]]+\]:\s*(<[^<>]*>|\S+)")
_HOME_REST_RE = re.compile(r"""[^\s`)"'<>]*""")


# --- Data ----------------------------------------------------------------------------------------


@dataclass
class SatelliteManifest:
    rules: list[AssetRule]
    threshold: str
    branch: str = _DEFAULT_BRANCH
    release: str = _DEFAULT_RELEASE
    claims: tuple[str, ...] | None = None
    published_branch: str = ""
    name: str = ""
    license: str = ""
    release_remote: str = ""
    claims_given: bool = field(default=False, init=False)  # the manifest names its claims files

    def __post_init__(self) -> None:
        self.claims_given = self.claims is not None
        self.published_branch = self.published_branch or self.release
        self.claims = _DEFAULT_CLAIMS if self.claims is None else tuple(map(str, self.claims))


@dataclass
class CarryFile:
    path: str
    data: bytes  # a link's target text, encoded
    mode: int  # 0o100644, 0o100755 or 0o120000


@dataclass
class BuildRecords:
    build: str
    repo: Path
    directory: str
    added: list[CarryFile]
    unchanged: list[str]

    def summary(self) -> str:
        if not self.added and not self.unchanged:
            return "none"
        text = f"{len(self.added)} file(s) under {self.directory}"
        if self.unchanged:
            text += f", {len(self.unchanged)} already there"
        return text


@dataclass
class RecordsCommit:
    records: BuildRecords
    branch: str
    close_packet: str


@dataclass
class SatellitePromotion:
    build: str
    repo: Path
    build_head: str
    close_packet: str
    threshold: str
    added: list[str]
    replaced: list[str]
    deleted: list[str]
    unchanged: list[str]
    untracked: list[str]
    planned_from: list[tuple[str, str | None]]
    plan_source: str | None
    plan_source_why: str
    gates: list[tuple[str, str]]
    records: BuildRecords | None
    carried_files: dict[str, CarryFile]  # the added and replaced paths

    def triage(self) -> list[str]:
        lines = [(path, f"delete  {path}") for path in self.deleted]
        lines += [(path, f"replace {path}") for path in self.replaced]
        return [line for _, line in sorted(lines)]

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
            records=None if self.records is None else self.records.summary(),
        )


def promotion_message(
    build: str,
    build_head: str,
    planned_from: list[tuple[str, str | None]],
    gates: list[tuple[str, str]],
    close_packet: str,
    threshold: str,
    summary: str,
    source: str | None,
    *,
    records: str | None = None,
) -> str:
    planned = ", ".join(f"{stem} {sha or 'not recorded'}" for stem, sha in planned_from)
    reports = "; ".join(f"{report} {result}" for report, result in gates)
    lines = [
        f"promote: {build}'s build-owned paths",
        "",
        f"Build: {build}, HEAD {build_head}.",
        f"Planned from: {planned or 'not recorded'}.",
        f"Gates: {reports or 'none recorded'}.",
        f"Close packet: {close_packet}.",
        f"Threshold: {threshold}.",
        f"Carried: {summary}.",
    ]
    if records is not None:
        lines.append(f"Records: {records}.")
    lines.append("")
    if source is not None:
        lines.append(f"{PLAN_SOURCE_TRAILER}: {source}")
    lines.append(f"{PROMOTED_BUILD_TRAILER}: {build}")
    return "\n".join(lines)


# --- Git -----------------------------------------------------------------------------------------


def _run_git(
    cwd: Path,
    args: list[str],
    data: bytes | None = None,
    env: dict[str, str] | None = None,
    timeout: int = _GIT_TIMEOUT,
) -> subprocess.CompletedProcess:
    stdin = {"stdin": subprocess.DEVNULL} if data is None else {"input": data}
    return subprocess.run(
        ["git", *args], cwd=cwd, env=env, capture_output=True, timeout=timeout, **stdin
    )


def _git(
    cwd: Path,
    *args: str,
    data: bytes | None = None,
    env: dict[str, str] | None = None,
    timeout: int = _GIT_TIMEOUT,
) -> bytes:
    result = _run_git(cwd, list(args), data, env, timeout)
    if result.returncode != 0:
        # git writes some reasons to stdout alone: `nothing to commit`.
        reason = (result.stderr.strip() or result.stdout.strip()).decode(errors="replace")
        command = args[2] if args[0] == "-c" else args[0]
        raise RuntimeError(f"git {command} failed in {cwd}: {reason}")
    return result.stdout


def _git_text(cwd: Path, *args: str) -> str:
    return _git(cwd, *args).decode("utf-8", "surrogateescape")


def _head(repo: Path) -> str:
    return _git_text(repo, "rev-parse", "HEAD").strip()


def _literal(paths: list[str]) -> list[str]:
    """Pathspecs git never reads as globs."""
    return [f":(literal){path}" for path in paths]


def _respelled(repo: Path, path: str) -> bool:
    """Whether the disk holds `path` only under another case: a move that changed only that."""
    if not os.path.lexists(repo / path):
        return False
    directory = repo
    for part in PurePosixPath(path).parts:
        names = os.listdir(directory)
        if part not in names and any(name.casefold() == part.casefold() for name in names):
            return True
        directory /= part
    return False


def _stage(repo: Path, paths: list[str]) -> None:
    """Stage exactly `paths`. With none, git is not run: an empty list stages the whole tree."""
    # On a case-blind disk `git add` keeps an index entry's old spelling, so a path now held under
    # another case leaves the index by name, and its new spelling is staged as a new file.
    respelled = [path for path in paths if _respelled(repo, path)]
    if respelled:
        names = "".join(f"{path}\0" for path in respelled)
        _git(repo, "update-index", "--force-remove", "-z", "--stdin", data=os.fsencode(names))
        paths = [path for path in paths if path not in respelled]
    if paths:
        _git(repo, *_STAGE_ARGS, data=os.fsencode("\0".join(_literal(paths))))


# --- The manifest --------------------------------------------------------------------------------


def _non_blank(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _check_claims(claims: object) -> None:
    if not (isinstance(claims, list) and claims and all(_non_blank(claim) for claim in claims)):
        raise ValueError("[satellite] claims must be a non-empty list of non-blank strings")
    for claim in claims:
        path = PurePosixPath(claim)
        if path.is_absolute() or ".." in path.parts:
            raise ValueError(f"[satellite] claims names a path outside the repository: {claim}")


def _satellite_rules(raw_rules: object) -> list[AssetRule]:
    if not (isinstance(raw_rules, list) and all(isinstance(raw, dict) for raw in raw_rules)):
        raise ValueError("`rule` must be an array of tables ([[rule]])")
    rules = parse_rules(raw_rules)
    for rule in rules:
        if rule.publish is None:
            raise ValueError(f"rule {rule.index}: a satellite rule must state publish")
        if (rule.promote, rule.source) not in (("drop", "build"), ("carry", "parent")):
            raise ValueError(
                f"rule {rule.index}: a satellite rule is build-owned (drop, source build) or "
                f"repository-owned (carry, source parent), not {rule.promote}, source {rule.source}"
            )
    return rules


def parse_satellite_manifest(text: str) -> SatelliteManifest:
    manifest = tomllib.loads(text)  # a syntax error is a ValueError
    unknown = sorted(set(manifest) - set(_TOP_LEVEL_TABLES))
    if unknown:
        raise ValueError(f"unknown top-level table(s): {', '.join(unknown)}")
    table = manifest.get(SATELLITE_TABLE)
    if not isinstance(table, dict):
        raise ValueError("not a satellite's manifest")
    unknown = sorted(set(table) - _SATELLITE_KEYS)
    if unknown:
        raise ValueError(f"[satellite] unknown key(s): {', '.join(unknown)}")
    for key, value in table.items():
        if key != "claims" and not _non_blank(value):
            raise ValueError(f"[satellite] {key} must be a non-blank string")
    if "threshold" not in table:
        raise ValueError("[satellite] threshold is required")
    if "claims" in table:
        _check_claims(table["claims"])
    parsed = SatelliteManifest(rules=[], **table)
    if parsed.branch == parsed.release:
        raise ValueError(f"[satellite] branch and release are both {parsed.branch}")
    parsed.rules = _satellite_rules(manifest.get("rule", []))
    return parsed


def load_satellite_manifest(repo: Path) -> SatelliteManifest:
    """The working tree's manifest, never HEAD's."""
    path = Path(repo) / MANIFEST_FILENAME
    if not path.is_file():
        raise FileNotFoundError(f"no {MANIFEST_FILENAME} at {path}")
    return parse_satellite_manifest(path.read_text(encoding="utf-8"))


def manifest_at(repo: Path, commit: str) -> SatelliteManifest:
    result = _run_git(repo, ["show", f"{commit}:{MANIFEST_FILENAME}"])
    if result.returncode != 0:
        raise FileNotFoundError(f"no {MANIFEST_FILENAME} at {commit} in {repo}")
    return parse_satellite_manifest(result.stdout.decode("utf-8"))


def build_owned(rule: AssetRule | None) -> bool:
    return rule is not None and rule.promote == "drop"


# --- The build and its plan source ---------------------------------------------------------------


def build_dir_of(framework_root: Path, build: str) -> Path:
    if build in ("", ".", "..") or "/" in build:
        raise ValueError(f"a build is named, not given by path: {build!r}")
    path = Path(framework_root) / "data" / build
    if not path.is_dir():
        raise ValueError(f"no build {build} under {framework_root}/data/")
    return path


def plan_source(
    planned_from: list[tuple[str, str | None]],
    hand_edits: tuple[tuple[str, str], ...] = (),
    is_ancestor: Callable[[str, str], bool] | None = None,
) -> tuple[str | None, str]:
    """The commit a build's directives were planned from, or None and why."""
    if not planned_from:
        return None, "the build has no plan: commit"
    unrecorded = [stem for stem, sha in planned_from if sha is None]
    if unrecorded:
        return None, f"{', '.join(unrecorded)} records no {SOURCE_COMMIT_TRAILER}"
    if len({sha for _, sha in planned_from}) > 1:
        read = ", ".join(f"{stem} {sha[:12]}" for stem, sha in planned_from)
        return None, f"the plan commits read different commits ({read})"
    source = planned_from[0][1]
    for commit, sha in hand_edits:
        if is_ancestor is None or not is_ancestor(source, sha):
            return None, (
                f"the hand-edit {commit} records {SOURCE_COMMIT_TRAILER}: {sha[:12]}, "
                f"which does not descend from {source[:12]}"
            )
        source = sha
    return source, ""


def _plan_commits(build_dir: Path) -> list[tuple[str, str | None, str | None]]:
    """`(commit, stem, Source-Commit)` of the build's plan commits, oldest first.

    A hand-edit has no stem.
    """
    log = _git_text(
        build_dir,
        "log",
        "--reverse",
        "--date-order",
        f"--format=%x1e%H%x1f%s%x1f%(trailers:key={SOURCE_COMMIT_TRAILER},valueonly)",
        "HEAD",
    )
    commits = []
    for entry in log.split("\x1e")[1:]:
        commit, subject, values = entry.split("\x1f", 2)
        source = next((value.strip() for value in values.splitlines() if value.strip()), None)
        synthesis = _SYNTHESIS_RE.fullmatch(subject)
        if synthesis:
            commits.append((commit, synthesis[1], source))
        elif subject.startswith(_PLAN_PREFIX) and " " in subject.removeprefix(_PLAN_PREFIX):
            commits.append((commit, None, source))
    return commits


def _planned_from(
    commits: list[tuple[str, str | None, str | None]],
) -> list[tuple[str, str | None]]:
    return [(stem, source) for _, stem, source in commits if stem is not None]


def read_plan_source(repo: Path, build_dir: Path) -> tuple[str | None, str]:
    """The plan source the build's log records, each recorded commit one behind `repo`'s HEAD."""

    def is_ancestor(older: str, newer: str) -> bool:
        return _run_git(repo, ["merge-base", "--is-ancestor", older, newer]).returncode == 0

    commits = _plan_commits(build_dir)
    for commit, stem, source in commits:
        if source is not None and not is_ancestor(source, "HEAD"):
            raise ValueError(
                f"the plan commit {stem or commit[:12]} records {SOURCE_COMMIT_TRAILER}: "
                f"{source}, which is not an ancestor of {repo}'s HEAD"
            )
    hand_edits = tuple(
        (commit[:12], source)
        for commit, stem, source in commits
        if stem is None and source is not None
    )
    return plan_source(_planned_from(commits), hand_edits, is_ancestor)


# --- The refusals --------------------------------------------------------------------------------


def _require_built_from(build_dir: Path, repo: Path) -> None:
    source = satellite_root(build_dir)
    if source is None:
        raise ValueError("not a satellite build")
    if source.resolve() != Path(repo).resolve():
        raise ValueError(f"was built from {source}")


def _require_working_branch(repo: Path, branch: str) -> None:
    result = _run_git(repo, ["symbolic-ref", "--short", "HEAD"])
    current = result.stdout.decode("utf-8", "surrogateescape").strip()
    if result.returncode != 0:
        current = "a detached HEAD"
    if current != branch:
        raise ValueError(f"is on {current}, not its working branch {branch}")


def _status_entries(repo: Path) -> list[tuple[str, str]]:
    """`(XY, path)` of each entry `git status` lists; a rename is named by its new path."""
    fields = iter(
        _git(repo, "status", "--porcelain", "-z", "--untracked-files=all").split(b"\0")
    )
    entries = []
    for field in fields:
        if field:
            code = field[:2].decode("ascii")
            entries.append((code, os.fsdecode(field[3:])))
            if "R" in code or "C" in code:
                next(fields, None)  # the path it came from
    return entries


def _require_clean(repo: Path, rules: list[AssetRule]) -> list[str]:
    """The untracked files under repository-owned paths, the only changes allowed."""
    entries = _status_entries(repo)
    changed = [f"{code} {path}" for code, path in entries if code != "??"]
    if changed:
        raise ValueError(f"is not clean: {', '.join(changed)}")
    untracked = sorted(path for code, path in entries if code == "??")
    classified = classify(untracked, rules)
    unclassified = [path for path, rule in classified.items() if rule is None]
    if unclassified:
        raise ValueError(
            f"is not clean: untracked, and no rule of {MANIFEST_FILENAME} classifies: "
            f"{', '.join(unclassified)}"
        )
    built = [path for path, rule in classified.items() if build_owned(rule)]
    if built:
        raise ValueError(f"is not clean: untracked under build-owned paths: {', '.join(built)}")
    return untracked


def _close_packet(repo: Path, branch: str, build: str) -> str:
    """The newest commit on `branch` closing `build`."""
    log = _git_text(
        repo,
        "log",
        "--date-order",
        "--format=%x1e%H"
        f"%x1f%(trailers:key={CLOSE_PACKET_TRAILER},valueonly)"
        f"%x1f%(trailers:key={SUPERSEDED_BY_TRAILER},valueonly)",
        f"refs/heads/{branch}",
        "--",
    )
    for entry in log.split("\x1e")[1:]:
        commit, closes, superseded = entry.split("\x1f")
        if build not in (value.strip() for value in closes.splitlines()):
            continue
        others = [value.strip() for value in superseded.splitlines() if value.strip()]
        if others:
            raise ValueError(
                f"the close packet {commit[:12]} of {build} is superseded by {', '.join(others)}"
            )
        return commit
    raise ValueError(f"no {CLOSE_PACKET_TRAILER}: {build} commit")


def _require_layout(repo: Path, build: str, build_dir: Path, source: str | None) -> None:
    """Hold the build to the directives as committed at its plan source, else at HEAD."""
    commit = source or _head(repo)
    layout = read_layout(read_contracts(repo, commit))
    tracked = tracked_files(build_dir)
    findings = coverage_violations(layout, tracked)
    findings += boundary_violations(build_dir, layout, tracked)
    if not findings:
        return
    shown = "; ".join(findings[:_MAX_FINDINGS_SHOWN])
    if len(findings) > _MAX_FINDINGS_SHOWN:
        shown += f"; … {len(findings) - _MAX_FINDINGS_SHOWN} more"
    raise ValueError(
        f"the layout check fails for {build} against the directives at {commit[:12]} "
        f"({len(findings)} finding(s)): {shown}"
    )


# --- The records ---------------------------------------------------------------------------------


def _record_blobs(build_dir: Path, directory: str) -> dict[str, str]:
    """`{destination: blob}` of the milestones and the retrospective the build committed."""
    listing = _git(
        build_dir, "ls-tree", "-r", "-z", "HEAD", "--", ".ai/milestones", ".ai/RETROSPECTIVE.md"
    )
    blobs = {}
    for record in listing.split(b"\0"):
        if not record:
            continue
        meta, _, name = record.partition(b"\t")
        mode, kind, blob = meta.decode("ascii").split()
        path = os.fsdecode(name)
        parent, _, leaf = path.rpartition("/")
        milestone = parent == ".ai/milestones" and leaf.endswith(".md")
        if kind == "blob" and mode in _RECORD_MODES:
            if milestone or path == ".ai/RETROSPECTIVE.md":
                blobs[f"{directory}/{leaf}"] = blob
    return blobs


def plan_records(
    build: str, repo: Path, build_dir: Path, manifest: SatelliteManifest
) -> BuildRecords:
    directory = f"{RECORDS_DIR}/{build}"
    blobs = _record_blobs(build_dir, directory)

    public = [
        path
        for path, rule in classify(sorted(blobs), manifest.rules).items()
        if rule is None
        or (rule.promote, rule.source) != ("carry", "parent")
        or rule.publish is not False
    ]
    if public:
        raise ValueError(
            f"the records of {build} would not stay private: the first rule of "
            f"{MANIFEST_FILENAME} for {', '.join(public)} is not "
            'promote = "carry", source = "parent", publish = false'
        )

    files = [
        CarryFile(path, _git(build_dir, "cat-file", "blob", blobs[path]), 0o100644)
        for path in sorted(blobs)
    ]
    other = []
    for file in files:
        held = Path(repo) / file.path
        if os.path.lexists(held) and not (
            not held.is_symlink() and held.is_file() and held.read_bytes() == file.data
        ):
            other.append(file.path)
    if other:
        raise ValueError(
            f"{repo} already holds other bytes at {', '.join(other)}: a build's records are "
            "never rewritten"
        )

    tracked = set(tracked_paths(repo))
    unchanged = [f.path for f in files if f.path in tracked and (Path(repo) / f.path).is_file()]
    added = [f for f in files if f.path not in unchanged]
    return BuildRecords(build, Path(repo), directory, added, unchanged)


def plan_records_commit(framework_root: Path, build: str, repo: Path) -> RecordsCommit:
    build_dir = build_dir_of(framework_root, build)
    _require_built_from(build_dir, repo)
    manifest = load_satellite_manifest(repo)
    _require_working_branch(repo, manifest.branch)
    close_packet = _close_packet(repo, manifest.branch, build)
    records = plan_records(build, repo, build_dir, manifest)
    if not records.added:
        if records.unchanged:
            raise ValueError(
                f"nothing to add: {repo} already holds the records of {build} under "
                f"{records.directory}"
            )
        raise ValueError(f"nothing to add: {build} has no committed milestones or retrospective")
    return RecordsCommit(records=records, branch=manifest.branch, close_packet=close_packet)


# --- The plan ------------------------------------------------------------------------------------


def _file_at(root: Path, path: str) -> CarryFile | None:
    """The file or link at `root/path`, as git would record it."""
    full = Path(root) / path
    if full.is_symlink():
        return CarryFile(path, os.fsencode(os.readlink(full)), 0o120000)
    if not full.is_file():
        return None
    mode = 0o100755 if full.stat().st_mode & stat.S_IXUSR else 0o100644
    return CarryFile(path, full.read_bytes(), mode)


def _gate_reports(repo: Path, build: str) -> list[tuple[str, str]]:
    reports = (Path(repo) / ".ai" / "reports").glob(f"GATE_?*_{glob.escape(build)}.md")
    gates = []
    for report in sorted(reports, key=lambda path: path.name):
        text = report.read_text(encoding="utf-8", errors="replace")
        result = gate_result(text)
        reason = accepted_fail(text)
        if result == "FAIL" and reason is not None:
            result = f"FAIL (accepted by the Operator: {reason})"
        gates.append((report.name, result))
    return gates


def plan_carry_into(
    build: str,
    repo: Path,
    build_dir: Path,
    manifest: SatelliteManifest,
    build_paths: list[str],
    read: Callable[[str], CarryFile],
) -> SatellitePromotion:
    """Refusals 4 to 7, then what carrying `build_paths` does to each build-owned path of `repo`."""
    _require_working_branch(repo, manifest.branch)
    untracked = _require_clean(repo, manifest.rules)
    close_packet = _close_packet(repo, manifest.branch, build)
    dirty = _git_text(build_dir, "status", "--porcelain", "--untracked-files=no")
    if dirty:
        raise ValueError(
            f"the build {build} has uncommitted changes: {', '.join(dirty.splitlines())}"
        )

    built = {path for path in build_paths if not is_build_run_state(path)}
    held = set(tracked_paths(repo))
    classified = classify(sorted(built | held), manifest.rules)
    unclassified = [
        f"{path} ({side})"
        for side, paths in (("repository", held), ("build", built))
        for path in sorted(paths)
        if classified[path] is None
    ]
    if unclassified:
        raise ValueError(
            f"no rule of {MANIFEST_FILENAME} classifies: {', '.join(unclassified)}"
        )

    added: list[str] = []
    replaced: list[str] = []
    deleted: list[str] = []
    unchanged: list[str] = []
    carried: dict[str, CarryFile] = {}
    for path, rule in classified.items():
        if not build_owned(rule):
            continue
        if path not in built:
            deleted.append(path)
            continue
        file = read(path)
        current = _file_at(repo, path) if path in held else None
        if path not in held:
            added.append(path)
        elif current is not None and (current.data, current.mode) == (file.data, file.mode):
            unchanged.append(path)
            continue
        else:
            replaced.append(path)
        carried[path] = file

    return SatellitePromotion(
        build=build,
        repo=Path(repo),
        build_head=_head(build_dir),
        close_packet=close_packet,
        threshold=manifest.threshold,
        added=added,
        replaced=replaced,
        deleted=deleted,
        unchanged=unchanged,
        untracked=untracked,
        planned_from=_planned_from(_plan_commits(build_dir)),
        plan_source=None,
        plan_source_why="",
        gates=_gate_reports(repo, build),
        records=None,
        carried_files=carried,
    )


def plan_promotion(framework_root: Path, build: str, repo: Path) -> SatellitePromotion:
    """The whole promotion, or the first of its ten refusals. Nothing is written."""
    build_dir = build_dir_of(framework_root, build)
    _require_built_from(build_dir, repo)
    manifest = load_satellite_manifest(repo)

    def read(path: str) -> CarryFile:
        file = _file_at(build_dir, path)
        if file is None:
            raise ValueError(f"the build's {path} is not a file or a link")
        return file

    build_paths = [path for path in tracked_paths(build_dir) if not is_build_run_state(path)]
    plan = plan_carry_into(build, repo, build_dir, manifest, build_paths, read)
    plan.plan_source, plan.plan_source_why = read_plan_source(repo, build_dir)
    _require_layout(repo, build, build_dir, plan.plan_source)
    changes = carried_changes(build_dir)
    if changes:
        raise ValueError(
            f"carried path(s) changed in {build} since its seed: {', '.join(changes)}"
        )
    plan.records = plan_records(build, repo, build_dir, manifest)
    recorded = {file.path for file in plan.records.added} | set(plan.records.unchanged)
    plan.untracked = [path for path in plan.untracked if path not in recorded]
    return plan


# --- The writes ----------------------------------------------------------------------------------


def _refuse_linked_parents(repo: Path, paths: list[str], removed: set[str]) -> None:
    """A write under a linked directory would land elsewhere, perhaps on a repository-owned path."""
    for path in paths:
        for parent in list(PurePosixPath(path).parents)[:-1]:
            if str(parent) not in removed and (repo / parent).is_symlink():
                raise RuntimeError(f"cannot write {path}: {repo / parent} is a symlink")


def _delete(repo: Path, path: str) -> None:
    (repo / path).unlink(missing_ok=True)
    for parent in list(PurePosixPath(path).parents)[:-1]:
        try:
            (repo / parent).rmdir()
        except OSError:  # it holds something else
            break


def _write(repo: Path, path: str, file: CarryFile) -> None:
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink() or target.is_file():
        target.unlink()  # never write through a link
    if file.mode == 0o120000:
        os.symlink(os.fsdecode(file.data), target)
    else:
        target.write_bytes(file.data)
        target.chmod(stat.S_IMODE(file.mode))


def write_carry(plan: SatellitePromotion) -> list[str]:
    """Delete and write what the plan says, and return every path touched."""
    files = [(path, plan.carried_files[path]) for path in [*plan.added, *plan.replaced]]
    if plan.records is not None:
        files += [(file.path, file) for file in plan.records.added]
    written = [path for path, _ in files]
    _refuse_linked_parents(plan.repo, written, set(plan.deleted))
    for path in plan.deleted:
        _delete(plan.repo, path)
    for path, file in files:
        _write(plan.repo, path, file)
    return [*plan.deleted, *written]


def apply_promotion(plan: SatellitePromotion) -> str:
    """Write, stage and commit the plan. No build is read and nothing is imported from here on."""
    _stage(plan.repo, write_carry(plan))
    _git(plan.repo, "commit", "--allow-empty", "-F", "-", data=os.fsencode(plan.message()))
    return _head(plan.repo)


def apply_records(plan: RecordsCommit) -> str:
    """Commit the added records alone, whatever else is staged."""
    records = plan.records
    paths = [file.path for file in records.added]
    _refuse_linked_parents(records.repo, paths, set())
    for file in records.added:
        _write(records.repo, file.path, file)
    _stage(records.repo, paths)
    message = f"Add the milestones and retrospective of {records.build}"
    _git(records.repo, "commit", "-F", "-", "--", *_literal(paths), data=os.fsencode(message))
    return _head(records.repo)


# --- Releases: data ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Claim:
    """A reference from a published file to something the release does not publish."""

    file: str
    line: int
    token: str
    kind: str

    def render(self) -> str:
        return f"{self.file}:{self.line}: {self.token} ({self.kind})"


@dataclass
class Release:
    repo: Path
    tag: str
    branch: str
    release: str
    commit: str
    promotion: str
    build: str
    entries: list[_Entry]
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
        return "\n".join(lines)


@dataclass(frozen=True)
class DocsChange:
    path: str
    kind: str  # DOCS_ADDED, DOCS_CHANGED or DOCS_DELETED
    added: int | None = None  # None for a binary file
    removed: int | None = None

    def render(self) -> str:
        if self.added is None or self.removed is None:
            return f"{self.kind} {self.path} (binary)"
        return f"{self.kind} {self.path} (+{self.added} -{self.removed})"


@dataclass
class DocsRelease:
    repo: Path
    branch: str
    release: str
    commit: str
    tip: str
    entries: list[_Entry]
    changes: list[DocsChange]
    held: list[str] = field(default_factory=list)
    claims_unread: list[str] = field(default_factory=list)

    def message(self) -> str:
        return "\n".join(
            [
                f"release: the docs of {self.commit[:12]}",
                "",
                f"The docs paths of {self.commit[:12]} on {self.tip[:12]}; no tag.",
                "",
                f"{DOCS_SOURCE_TRAILER}: {self.commit}",
            ]
        )


# --- Releases: git reads -------------------------------------------------------------------------


def _resolve(repo: Path, rev: str) -> str | None:
    """The full hex of the commit `rev` names, or None."""
    result = _run_git(
        repo, ["rev-parse", "--verify", "--quiet", "--end-of-options", f"{rev}^{{commit}}"]
    )
    return result.stdout.decode("ascii").strip() if result.returncode == 0 else None


def _is_ancestor(repo: Path, older: str, newer: str) -> bool:
    return _run_git(repo, ["merge-base", "--is-ancestor", older, newer]).returncode == 0


def _trailer_log(repo: Path, rev: str, key: str, *options: str) -> Iterator[tuple[str, str | None]]:
    """`(commit, value of its `key` trailer)` for each commit `git log` lists from `rev`."""
    log = _git_text(
        repo, "log", *options, f"--format=%x1e%H%x1f%(trailers:key={key},valueonly)", rev, "--"
    )
    for entry in log.split("\x1e")[1:]:
        commit, values = entry.split("\x1f", 1)
        yield commit, next((value.strip() for value in values.splitlines() if value.strip()), None)


def _trailer(repo: Path, commit: str, key: str) -> str | None:
    return next(_trailer_log(repo, commit, key, "-1"))[1]


def _tree_entries(repo: Path, commit: str) -> dict[str, _Entry]:
    listing = _git(
        repo, "-c", "core.quotepath=off", "ls-tree", "-r", "-z", "--full-tree", commit
    )
    entries = {}
    for record in listing.split(b"\0"):
        if record:
            meta, _, name = record.partition(b"\t")
            mode, kind, sha = meta.decode("ascii").split()
            path = name.decode("utf-8", "surrogateescape")
            entries[path] = (mode, kind, sha, path)
    return entries


def _blob(repo: Path, entry: _Entry) -> bytes:
    return _git(repo, "cat-file", "blob", entry[2])


# --- Releases: the claims list -------------------------------------------------------------------


def _normalize_token(word: str) -> tuple[int, str]:
    """`(characters dropped from the front, token)`; the token is "" for what names no path."""
    if "://" in word or word.startswith("mailto:"):
        return 0, ""
    word = word.split("#", 1)[0]
    dropped = 0
    while word.startswith("./"):
        word = word[2:]
        dropped += 2
    return dropped, word.rstrip("/")


def _token_spans(line: str) -> list[tuple[int, str]]:
    """`(start, token)` of each distinct token of the line, in the order they appear."""
    words = [
        (span.start(2) + word.start(), word.group())
        for span in _SPAN_RE.finditer(line)
        for word in re.finditer(r"\S+", span.group(2))
    ]
    for pattern in (_LINK_RE, _REFERENCE_RE):
        for match in pattern.finditer(line):
            start, target = match.start(1), match.group(1)
            if target.startswith("<") and target.endswith(">"):
                start, target = start + 1, target[1:-1]
            words.append((start, target))

    spans: dict[str, int] = {}
    for start, word in sorted(words):
        dropped, token = _normalize_token(word)
        if token:
            spans.setdefault(token, start + dropped)
    return [(start, token) for token, start in spans.items()]


def claim_tokens(line: str) -> list[str]:
    """The backtick-span words and link targets of a Markdown line."""
    return [token for _, token in _token_spans(line)]


def _home_spans(line: str, home: str) -> list[tuple[int, str]]:
    """`(start, path)` of each distinct path under `home` the line names."""
    spans: dict[str, int] = {}
    for match in re.finditer(re.escape(home) + r"(?![\w.\-])", line):
        rest = _HOME_REST_RE.match(line, match.end()).group()
        spans.setdefault((home + rest).rstrip(".,;:"), match.start())
    return [(start, path) for path, start in spans.items()]


def _directories(paths: dict[str, _Entry]) -> set[str]:
    return {str(parent) for path in paths for parent in list(PurePosixPath(path).parents)[:-1]}


def _tags_outside(repo: Path, tip: str | None) -> set[str]:
    """The tags whose commit is not in `tip`'s history; every tag when there is no tip."""

    def tags(*options: str) -> set[str]:
        listing = _git_text(repo, "for-each-ref", "--format=%(refname)", *options, "refs/tags")
        return {ref.removeprefix("refs/tags/") for ref in listing.split("\n") if ref}

    every = tags()
    return every if tip is None else every - tags(f"--merged={tip}")


def _claims_files(manifest: SatelliteManifest) -> list[str]:
    return list(dict.fromkeys(PurePosixPath(claim).as_posix() for claim in manifest.claims))


def _audit_claims(
    repo: Path,
    manifest: SatelliteManifest,
    published: dict[str, _Entry],
    tracked: dict[str, _Entry],
    commit: str,
    tags: set[str],
) -> tuple[list[Claim], list[str]]:
    """The claims of the published claims files, and a line for each file that was not read.

    Each file is read from its published object, never from the working tree.
    """
    home = str(Path.home())
    directories, published_directories = _directories(tracked), _directories(published)
    claims: list[Claim] = []
    unread: list[str] = []

    def unpublished(token: str) -> bool:
        if token in tracked:
            return token not in published
        return token in directories and token not in published_directories

    for file in _claims_files(manifest):
        if file not in published:
            unread.append(f"{file}: not in the published tree of {commit[:12]}; no claims read")
            continue
        text = _blob(repo, published[file]).decode("utf-8", "replace")
        for number, line in enumerate(text.split("\n"), 1):
            line = line.removesuffix("\r")
            found = [(start, 0, path, CLAIM_HOME) for start, path in _home_spans(line, home)]
            for start, token in _token_spans(line):
                if unpublished(token):
                    found.append((start, 1, token, CLAIM_PATH))
                if token in tags:
                    found.append((start, 2, token, CLAIM_TAG))
            claims += [Claim(file, number, token, kind) for _, _, token, kind in sorted(found)]
    return claims, unread


# --- Releases: the refusals ----------------------------------------------------------------------


def _require_new_tag(repo: Path, tag: str) -> None:
    if tag.startswith("-") or _run_git(repo, ["check-ref-format", f"refs/tags/{tag}"]).returncode:
        raise ValueError(f"not a valid tag name: {tag!r}")
    if _run_git(repo, ["show-ref", "--verify", "--quiet", f"refs/tags/{tag}"]).returncode == 0:
        raise ValueError(f"the tag {tag} already exists in {repo}")


def _require_not_checked_out(repo: Path, release: str) -> None:
    """In no worktree: moving a checked-out branch would leave its tree and index behind."""
    listing = _git_text(repo, "worktree", "list", "--porcelain")
    if f"branch refs/heads/{release}" in listing.split("\n"):
        raise ValueError(f"{repo} has {release} checked out")


def _release_commit(repo: Path, commit: str | None, branch: str) -> str:
    """The commit to release: `commit`, else the working branch's tip, never HEAD."""
    rev = f"refs/heads/{branch}" if commit is None else commit
    source = _resolve(repo, rev)
    if source is None:
        raise ValueError(f"{rev} does not resolve to a commit in {repo}")
    if not _is_ancestor(repo, source, f"refs/heads/{branch}"):
        raise ValueError(
            f"{source} is not on {branch}: it is not an ancestor of refs/heads/{branch}"
        )
    return source


def _promotion_behind(repo: Path, commit: str) -> tuple[str, str]:
    """The newest first-parent commit carrying `Promoted-Build`, and the build it names."""
    for promotion, build in _trailer_log(repo, commit, PROMOTED_BUILD_TRAILER, "--first-parent"):
        if build is not None:
            return promotion, build
    raise ValueError(
        f"no promotion behind {commit[:12]}: no commit of its first-parent history carries "
        f"{PROMOTED_BUILD_TRAILER}"
    )


def _require_no_build_changes(
    repo: Path, promotion: str, build: str, commit: str, manifest: SatelliteManifest
) -> None:
    """Build-owned under either manifest: an edit to the manifest releases no code."""
    listing = _git_text(
        repo, "diff", "--name-only", "--no-renames", "-z", promotion, commit, "--"
    )
    changed = [path for path in listing.split("\0") if path]
    then = classify(changed, manifest_at(repo, promotion).rules)
    now = classify(changed, manifest.rules)
    owned = [path for path in changed if build_owned(then[path]) or build_owned(now[path])]
    if owned:
        raise ValueError(
            f"build-owned path(s) changed since the promotion {promotion} ({build}): "
            f"{', '.join(owned)}"
        )


def _require_unpublished(repo: Path, manifest: SatelliteManifest) -> None:
    """With no local release branch, a tracked published release forbids a second root."""
    for remote in _git_text(repo, "remote").splitlines():
        ref = f"refs/remotes/{remote}/{manifest.published_branch}"
        sha = _resolve(repo, ref)
        if sha is None:
            continue
        if _trailer(repo, sha, RELEASE_SOURCE_TRAILER) or _trailer(repo, sha, DOCS_SOURCE_TRAILER):
            raise ValueError(
                f"{manifest.release} has been published: {ref} is at {sha}, a release commit, and "
                f"there is no local {manifest.release}; restore {manifest.release} from it "
                f"(git branch {manifest.release} {ref}) and release again"
            )


def _require_unreleased(repo: Path, release: str, commit: str) -> None:
    for sha, source in _trailer_log(repo, f"refs/heads/{release}", RELEASE_SOURCE_TRAILER):
        if source == commit:
            raise ValueError(f"{commit} is already released: {sha} on {release}")


def _require_forward(repo: Path, release: str, tip: str, commit: str) -> None:
    source = _trailer(repo, tip, RELEASE_SOURCE_TRAILER) or _trailer(repo, tip, DOCS_SOURCE_TRAILER)
    if source is None:
        raise ValueError(
            f"{release}'s tip {tip[:12]} carries no {RELEASE_SOURCE_TRAILER} or "
            f"{DOCS_SOURCE_TRAILER}: it was not made by promote release"
        )
    if not _is_ancestor(repo, source, commit):
        raise ValueError("a release only moves forward")


def _require_version(repo: Path, tag: str, commit: str, tracked: dict[str, _Entry]) -> None:
    """A `pyproject.toml` that states `[project].version` states the tag's."""
    entry = tracked.get("pyproject.toml")
    if entry is None or entry[1] != "blob":
        return
    try:
        project = tomllib.loads(_blob(repo, entry).decode("utf-8")).get("project")
    except ValueError as exc:  # bad TOML, or bytes that are not UTF-8
        raise ValueError(f"pyproject.toml at {commit[:12]}: {exc}") from exc
    version = project.get("version") if isinstance(project, dict) else None
    expected = tag.removeprefix("v")
    if isinstance(version, str) and version != expected:
        raise ValueError(
            f"the tag {tag} releases version {expected}, but pyproject.toml at {commit[:12]} "
            f"says [project].version = '{version}': bump one of them"
        )


# --- Releases: the plans -------------------------------------------------------------------------


def plan_release(repo: Path, tag: str, commit: str | None = None) -> Release:
    """The whole tagged release, or the first of its refusals. Nothing is written."""
    repo = Path(repo)
    names = load_satellite_manifest(repo)
    _require_new_tag(repo, tag)
    _require_not_checked_out(repo, names.release)
    source = _release_commit(repo, commit, names.branch)
    promotion, build = _promotion_behind(repo, source)
    manifest = manifest_at(repo, source)
    _require_no_build_changes(repo, promotion, build, source, manifest)

    tip = _resolve(repo, f"refs/heads/{names.release}")
    if tip is None:
        _require_unpublished(repo, names)
    else:
        _require_unreleased(repo, names.release, source)
        _require_forward(repo, names.release, tip, source)

    tracked = _tree_entries(repo, source)
    classified = classify(list(tracked), manifest.rules)
    unclassified = [path for path, rule in classified.items() if rule is None]
    if unclassified:
        raise ValueError(
            f"no rule of {MANIFEST_FILENAME} at {source[:12]} classifies: "
            f"{', '.join(unclassified)}"
        )

    plan_from = _trailer(repo, promotion, PLAN_SOURCE_TRAILER)
    if plan_from is not None and not (
        _resolve(repo, plan_from) and _is_ancestor(repo, plan_from, promotion)
    ):
        raise ValueError(
            f"the promotion {promotion[:12]} records {PLAN_SOURCE_TRAILER}: {plan_from}, which is "
            "not an ancestor of it: its directives cannot be published"
        )

    # The plan paths are read as the plan read them, and classified by the released commit.
    planned_tree = _tree_entries(repo, plan_from or promotion)
    planned = {
        path: planned_tree[path]
        for path, rule in classify(list(planned_tree), manifest.rules).items()
        if rule is not None and rule.publish == PUBLISH_PLAN
    }
    published = {path: tracked[path] for path, rule in classified.items() if rule.publish is True}
    published |= planned
    entries = [published[path] for path in sorted(published)]
    if not entries or (tip is not None and set(entries) == set(_tree_entries(repo, tip).values())):
        raise ValueError("nothing to release")

    _require_version(repo, tag, source, tracked)
    if manifest.claims_given:
        missing = [file for file in _claims_files(manifest) if file not in published]
        if missing:
            raise ValueError(
                f"claims file(s) not published at {source[:12]}: {', '.join(missing)}"
            )

    tags = _tags_outside(repo, tip) - {tag}
    claims, unread = _audit_claims(repo, manifest, published, tracked, source, tags)
    note = ""
    if planned and plan_from is None:
        note = (
            f"the promotion {promotion[:12]} records no {PLAN_SOURCE_TRAILER}: the "
            'publish = "plan" paths are published as it holds them'
        )
    return Release(
        repo=repo,
        tag=tag,
        branch=names.branch,
        release=names.release,
        commit=source,
        promotion=promotion,
        build=build,
        entries=entries,
        tip=tip,
        claims=claims,
        claims_unread=unread,
        plan_source=plan_from,
        plan_entries=len(planned),
        plan_note=note,
    )


def _numstat(repo: Path, old: str, new: str, path: str) -> tuple[int | None, int | None]:
    """The lines `path` gains and loses from `old` to `new`; None for a binary file."""
    output = _git_text(
        repo, "diff", "--numstat", "-z", "--no-renames", old, new, "--", *_literal([path])
    )
    for record in output.split("\0"):
        if record:
            added, removed, name = record.split("\t", 2)
            if name == path:
                return tuple(None if count == "-" else int(count) for count in (added, removed))
    raise RuntimeError(f"git diff --numstat lists no change to {path} from {old} to {new}")


def plan_docs_release(repo: Path, commit: str | None = None) -> DocsRelease:
    """The release tip with `commit`'s docs paths, or the first refusal. Nothing is written."""
    repo = Path(repo)
    names = load_satellite_manifest(repo)
    _require_not_checked_out(repo, names.release)
    source = _release_commit(repo, commit, names.branch)
    tip = _resolve(repo, f"refs/heads/{names.release}")
    if tip is None:
        raise ValueError(
            f"{repo} has no release branch {names.release}: a docs release goes on top of a "
            "release (promote release --tag <tag> first)"
        )
    _require_forward(repo, names.release, tip, source)
    manifest = manifest_at(repo, source)
    if not any(rule.docs for rule in manifest.rules):
        raise ValueError(
            f"no rule of {MANIFEST_FILENAME} at {source[:12]} sets docs = true: nothing is a "
            "docs path"
        )

    tracked = _tree_entries(repo, source)
    held_tree = _tree_entries(repo, tip)
    classified = classify(sorted(set(tracked) | set(held_tree)), manifest.rules)
    docs = {
        path
        for path, rule in classified.items()
        if rule is not None and rule.docs and path != MANIFEST_FILENAME
    }
    differing = {path for path in classified if tracked.get(path) != held_tree.get(path)}
    changed = [path for path in classified if path in docs and path in differing]
    if not changed:
        raise ValueError(
            f"nothing to release: no docs path differs between {names.release}'s tip {tip[:12]} "
            f"and {source[:12]}"
        )

    published = {path: entry for path, entry in held_tree.items() if path not in docs}
    published |= {path: entry for path, entry in tracked.items() if path in docs}
    if manifest.claims_given:
        missing = [file for file in _claims_files(manifest) if file not in published]
        if missing:
            raise ValueError(
                f"claims file(s) not in the docs release of {source[:12]}: {', '.join(missing)}"
            )
    claims, unread = _audit_claims(
        repo, manifest, published, tracked, source, _tags_outside(repo, tip)
    )
    if claims:
        raise ValueError(
            f"the docs release of {source[:12]} would publish {len(claims)} reference(s) outside "
            f"the published tree: {'; '.join(claim.render() for claim in claims)}"
        )

    changes = []
    for path in changed:
        kind = DOCS_CHANGED
        if path not in held_tree:
            kind = DOCS_ADDED
        elif path not in tracked:
            kind = DOCS_DELETED
        changes.append(DocsChange(path, kind, *_numstat(repo, tip, source, path)))

    # What a tagged release of this commit would change besides the docs.
    held = []
    for path, rule in classified.items():
        if path in docs or (rule is not None and rule.publish == PUBLISH_PLAN):
            continue
        if rule is not None and rule.publish is True:
            if path in differing:
                held.append(path)
        elif path in held_tree:  # it would be dropped, edited or not
            held.append(path)

    return DocsRelease(
        repo=repo,
        branch=names.branch,
        release=names.release,
        commit=source,
        tip=tip,
        entries=[published[path] for path in sorted(published)],
        changes=changes,
        held=held,
        claims_unread=unread,
    )


# --- Releases: the writes ------------------------------------------------------------------------


def _commit_entries(repo: Path, entries: list[_Entry], parent: str | None, message: str) -> str:
    """A commit of exactly `entries`, built in an index of its own."""
    listing = "".join(f"{mode} {kind} {sha}\t{path}\0" for mode, kind, sha, path in entries)
    with tempfile.TemporaryDirectory() as scratch:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(scratch) / "index")}
        _git(repo, "read-tree", "--empty", env=env)
        _git(
            repo,
            "update-index",
            "-z",
            "--index-info",
            data=listing.encode("utf-8", "surrogateescape"),
            env=env,
        )
        tree = _git(repo, "write-tree", env=env).decode("ascii").strip()
    parents = [] if parent is None else ["-p", parent]
    commit = _git(repo, "commit-tree", tree, *parents, "-F", "-", data=os.fsencode(message))
    return commit.decode("ascii").strip()


def apply_release(plan: Release) -> str:
    """Commit the plan on the release branch and tag it. A failed tag moves the branch back."""
    ref = f"refs/heads/{plan.release}"
    commit = _commit_entries(plan.repo, plan.entries, plan.tip, plan.message())
    # The old value is what the plan read, so a branch made or moved since then fails here.
    _git(plan.repo, "update-ref", ref, commit, plan.tip or "0" * 40)
    try:
        _git(plan.repo, "tag", "-a", plan.tag, "-m", plan.tag, commit)
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        if plan.tip is None:
            _git(plan.repo, "update-ref", "-d", ref, commit)
            moved = f"{ref} removed"
        else:
            _git(plan.repo, "update-ref", ref, plan.tip, commit)
            moved = f"{ref} moved back to {plan.tip[:12]}"
        raise RuntimeError(f"tag {plan.tag} failed; {moved}: {exc}") from exc
    return commit


def apply_docs_release(plan: DocsRelease) -> str:
    """Commit the plan on the release branch, with no tag."""
    commit = _commit_entries(plan.repo, plan.entries, plan.tip, plan.message())
    _git(plan.repo, "update-ref", f"refs/heads/{plan.release}", commit, plan.tip)
    return commit


# --- Publication ---------------------------------------------------------------------------------


@dataclass
class Publish:
    """One publication, and what the remote held when it was planned."""

    repo: Path
    tag: str | None  # None: the release branch alone
    remote: str
    release: str
    published_branch: str
    tip: str
    tag_object: str | None  # never peeled
    remote_branch: str | None
    remote_tag: str | None
    remote_url: str = ""

    def refspecs(self) -> list[str]:
        specs = [f"refs/heads/{self.release}:refs/heads/{self.published_branch}"]
        if self.tag is not None:
            specs.append(f"refs/tags/{self.tag}:refs/tags/{self.tag}")
        return specs

    def argv(self) -> list[str]:
        return ["git", "push", "--atomic", "--no-follow-tags", self.remote, *self.refspecs()]

    @property
    def published(self) -> bool:
        if self.remote_branch != self.tip:
            return False
        return self.tag is None or self.remote_tag == self.tag_object


def _remote_refs(repo: Path, remote: str, refs: list[str]) -> dict[str, str]:
    """`{ref: object}` for those of `refs` the remote holds."""
    listing = _git(repo, "ls-remote", remote, *refs, timeout=_PUSH_TIMEOUT)
    held = {}
    for line in listing.decode("utf-8", "surrogateescape").split("\n"):
        if line:
            sha, name = line.split("\t", 1)
            # A pattern also matches the tail of a longer ref name.
            if name in refs:
                held[name] = sha
    return held


def _remote_url(repo: Path, remote: str) -> str:
    """The remote's one URL, refused when it is pushed anywhere it is not read from."""

    def urls(*options: str) -> list[str]:
        listing = _git(repo, "remote", "get-url", *options, remote)
        return listing.decode("utf-8", "surrogateescape").rstrip("\n").split("\n")

    fetch = urls()
    pushed_to = urls("--push", "--all")
    if pushed_to != fetch:
        raise ValueError(
            f"{remote} is read at {fetch[0]} but pushed to {', '.join(pushed_to)}: the checks "
            "would not be of the repository published to; give it one URL (git remote -v shows "
            "them)"
        )
    return fetch[0]


def _require_fast_forward(
    repo: Path, remote: str, release: str, published_branch: str, held: str, tip: str
) -> None:
    if _run_git(repo, ["cat-file", "-e", held]).returncode != 0:
        raise ValueError(
            f"{remote}'s {published_branch} is at {held}, which {repo} does not hold: the release "
            f"would not be a fast-forward of it; fetch {remote} and look first"
        )
    if not _is_ancestor(repo, held, tip):
        raise ValueError(
            f"{remote}'s {published_branch} at {held} is not an ancestor of {release}: a "
            "publication is only ever a fast-forward"
        )


def _require_docs_releases(
    repo: Path, remote: str, release: str, held: str | None, tip: str
) -> None:
    """Every commit the remote lacks is a docs release: a release goes out with its tag."""
    lacked = tip if held is None else f"{held}..{tip}"
    for sha, source in _trailer_log(repo, lacked, DOCS_SOURCE_TRAILER):
        if source is None:
            tags = _git_text(repo, "tag", "--points-at", sha).split()
            tag = tags[0] if tags else "<tag>"
            raise ValueError(
                f"{sha[:12]} on {release} is a release, not a docs release, and {remote} lacks "
                f"it: publish it with its tag (promote publish --tag {tag} --remote {remote})"
            )


def plan_publish(repo: Path, tag: str | None, remote: str) -> Publish:
    """The whole publication, or the first of its refusals. Nothing is sent."""
    repo = Path(repo)
    # The working tree's: a release tip need not hold the manifest at all.
    manifest = load_satellite_manifest(repo)
    release, published_branch = manifest.release, manifest.published_branch
    if _run_git(repo, ["check-ref-format", f"refs/heads/{published_branch}"]).returncode != 0:
        raise ValueError(f"not a valid branch name: published_branch = {published_branch!r}")
    if manifest.release_remote and remote != manifest.release_remote:
        raise ValueError(
            f"--remote {remote} is not this repository's release remote "
            f"{manifest.release_remote} ([satellite] release_remote in {MANIFEST_FILENAME})"
        )
    remotes = _git_text(repo, "remote").splitlines()
    if not remotes:
        raise ValueError(
            f"{repo} has no remote: the Operator adds the release remote "
            "(git remote add <name> <url>); the console never does"
        )
    if remote not in remotes:
        raise ValueError(f"{repo} has no remote {remote}; its remotes: {', '.join(remotes)}")
    url = _remote_url(repo, remote)

    release_ref = f"refs/heads/{release}"
    if _run_git(repo, ["show-ref", "--verify", "--quiet", release_ref]).returncode != 0:
        raise ValueError(
            f"{repo} has no release branch {release}: make a release first "
            "(promote release --tag <tag>)"
        )
    tag_ref = None if tag is None else f"refs/tags/{tag}"
    if tag_ref and _run_git(repo, ["show-ref", "--verify", "--quiet", tag_ref]).returncode != 0:
        raise ValueError(f"{repo} has no tag {tag}")
    tip = _git_text(repo, "rev-parse", release_ref).strip()
    tag_object = None if tag_ref is None else _git_text(repo, "rev-parse", tag_ref).strip()

    branch_ref = f"refs/heads/{published_branch}"
    wanted = [branch_ref] if tag_ref is None else [branch_ref, tag_ref]
    held = _remote_refs(repo, remote, wanted)
    remote_branch = held.get(branch_ref)
    remote_tag = None if tag_ref is None else held.get(tag_ref)

    if tag_ref is None:
        if remote_branch is not None:
            _require_fast_forward(repo, remote, release, published_branch, remote_branch, tip)
        if remote_branch != tip:
            _require_docs_releases(repo, remote, release, remote_branch, tip)
    else:
        tag_commit = _resolve(repo, tag_ref)
        # First-parent history, not any ancestor: a commit merged in was never the branch's.
        if tag_commit not in _git_text(repo, "rev-list", "--first-parent", tip).split():
            raise ValueError(f"the tag {tag} is not on {release}")
        if remote_tag is not None and remote_tag != tag_object:
            raise ValueError(
                f"{remote} already has the tag {tag} at {remote_tag}: a published tag is never "
                "moved"
            )
        if remote_branch is not None:
            _require_fast_forward(repo, remote, release, published_branch, remote_branch, tip)
        if remote_tag == tag_object and remote_branch != tip:
            raise ValueError(
                f"{remote} has the tag {tag} but its {published_branch} is not at {release}'s "
                "tip: publish the newest release's tag"
            )
        if remote_branch == tip and remote_tag is None and tag_commit == tip:
            raise ValueError(
                f"{remote}'s {published_branch} is at {release}'s tip without the tag {tag}: it "
                "was changed outside promote publish"
            )
    return Publish(
        repo=repo,
        tag=tag,
        remote=remote,
        release=release,
        published_branch=published_branch,
        tip=tip,
        tag_object=tag_object,
        remote_branch=remote_branch,
        remote_tag=remote_tag,
        remote_url=url,
    )


def apply_publish(plan: Publish) -> list[tuple[str, str | None, str]]:
    """Send the plan and read it back: `(ref, old, new)` for each ref."""
    sent = [(f"refs/heads/{plan.published_branch}", plan.remote_branch, plan.tip)]
    if plan.tag is not None:
        sent.append((f"refs/tags/{plan.tag}", plan.remote_tag, plan.tag_object))
    # Not captured: the Operator watches git's own output.
    result = subprocess.run(
        plan.argv(), cwd=plan.repo, stdin=subprocess.DEVNULL, timeout=_PUSH_TIMEOUT
    )
    if result.returncode != 0:
        raise RuntimeError("nothing published (the push is atomic)")
    refs = [ref for ref, _, _ in sent]
    try:
        held = _remote_refs(plan.repo, plan.remote, refs)
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
        raise RuntimeError(
            f"the push to {plan.remote} succeeded, but reading it back failed: {error}; check it "
            f"with `git ls-remote {plan.remote} {' '.join(refs)}` (a second promote publish "
            "pushes nothing once the remote holds them)"
        ) from error
    for ref, _, new in sent:
        if held.get(ref) != new:
            raise RuntimeError(
                f"the push to {plan.remote} succeeded, but {ref} reads back as "
                f"{held.get(ref) or 'absent'}, not {new}"
            )
    return sent
