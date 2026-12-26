"""The satellite manifest and `promote satellite`: a closed build's build-owned paths carried into a
satellite repository by git and file work alone.

`rich`-free. No suite, install, container or venv runs; the one publication, `promote publish`
(`apply_publish`), goes through `Publish.argv` alone. Every refusal
of `plan_promotion` comes before any write; from `apply_promotion` on, nothing reads the build and
no `delta_console` module is imported (promoting the console replaces it under the running process).
"""

import os
import re
import subprocess
import tempfile
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from delta_console.assets import (
    MANIFEST_FILENAME,
    PUBLISH_PLAN,
    AssetRule,
    classify,
    parse_rules,
    tracked_paths,
)
from delta_console.build_records import (
    CLOSE_PACKET_TRAILER,
    SUPERSEDED_BY_TRAILER,
    accepted_fail,
    gate_result,
    satellite_root,
)
from delta_console.layout import (
    boundary_violations,
    coverage_violations,
    read_contracts,
    read_layout,
    tracked_files,
)
from delta_console.promote_build import PROMOTED_BUILD_TRAILER, is_build_run_state
from delta_console.seed import carried_changes

SATELLITE_TABLE = "satellite"
_SATELLITE_KEYS = frozenset(
    {"threshold", "branch", "release", "claims", "published_branch", "name", "license", "release_remote"}
)
_DEFAULT_BRANCH = "main"
_DEFAULT_RELEASE = "release"
_DEFAULT_CLAIMS = ("README.md",)
_TOP_LEVEL_KEYS = frozenset({"rule", SATELLITE_TABLE})

CLAIM_PATH = "unpublished path"
CLAIM_TAG = "tag not on the release branch"
CLAIM_HOME = "home path"

DOCS_SOURCE_TRAILER = "Docs-Source"
DOCS_ADDED = "added"
DOCS_CHANGED = "changed"
DOCS_DELETED = "deleted"

PROMOTION_COMMIT_TRAILER = "Promotion-Commit"
RELEASE_SOURCE_TRAILER = "Release-Source"
SOURCE_COMMIT_TRAILER = "Source-Commit"
PLAN_SOURCE_TRAILER = "Plan-Source"

_GIT_TIMEOUT = 60
_PUSH_TIMEOUT = 300
RECORDS_DIR = ".ai/reports/builds"

_REGULAR = 0o100644
_EXECUTABLE = 0o100755
_SYMLINK = 0o120000
_LISTED_FINDINGS = 8


# ---------------------------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------------------------


@dataclass
class SatelliteManifest:
    rules: list
    threshold: str
    branch: str = _DEFAULT_BRANCH
    release: str = _DEFAULT_RELEASE
    claims: tuple | None = None
    published_branch: str = ""
    name: str = ""
    license: str = ""
    release_remote: str = ""

    def __post_init__(self) -> None:
        if not self.published_branch:
            self.published_branch = self.release
        if self.claims is None:
            self.claims = _DEFAULT_CLAIMS
        else:
            self.claims = tuple(self.claims)


@dataclass
class CarryFile:
    path: str
    data: bytes | str  # a link's data is its target text
    mode: int  # 0o100644, 0o100755 or 0o120000


@dataclass
class BuildRecords:
    build: str
    repo: Path
    directory: str
    added: list = field(default_factory=list)
    unchanged: list = field(default_factory=list)

    def summary(self) -> str:
        if not self.added and not self.unchanged:
            return "none"
        text = f"{len(self.added)} file(s) under {self.directory}"
        if len(self.unchanged) > 0:
            text += f", {len(self.unchanged)} already there"
        return text


@dataclass
class SatellitePromotion:
    build: str
    build_head: str = ""
    close_packet: str = ""
    planned_from: list = field(default_factory=list)
    plan_source: str | None = None
    plan_source_why: str = ""
    gates: list = field(default_factory=list)
    untracked: list = field(default_factory=list)
    records: BuildRecords | None = None
    added: list = field(default_factory=list)
    replaced: list = field(default_factory=list)
    deleted: list = field(default_factory=list)
    unchanged: list = field(default_factory=list)
    manifest: SatelliteManifest | None = None
    repo: Path | None = None

    def triage(self) -> list[str]:
        lines = [(path, f"delete  {path}") for path in self.deleted]
        lines += [(item.path, f"replace {item.path}") for item in self.replaced]
        return [line for _, line in sorted(lines, key=lambda pair: pair[0])]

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
            self.manifest.threshold,
            self.summary(),
            self.plan_source,
            records=self.records.summary() if self.records is not None else None,
        )


@dataclass
class RecordsCommit:
    records: BuildRecords
    branch: str
    close_packet: str


# ---------------------------------------------------------------------------------------------
# The manifest
# ---------------------------------------------------------------------------------------------


def _blank(value: object) -> bool:
    return not isinstance(value, str) or not value.strip()


def _claims(value: object) -> list[str]:
    if not isinstance(value, list) or not value or any(_blank(item) for item in value):
        raise ValueError("[satellite] claims must be a non-empty list of non-blank paths")
    for path in value:
        if path.startswith("/"):
            raise ValueError(f"[satellite] claims names an absolute path: {path}")
        if ".." in path.split("/"):
            raise ValueError(f"[satellite] claims names a path that climbs out with `..`: {path}")
    return list(value)


def _check_profile(rules: list[AssetRule]) -> None:
    for rule in rules:
        n = rule.index
        if rule.publish is None:
            raise ValueError(f"rule {n}: a satellite rule must state publish")
        build_owned_rule = rule.promote == "drop" and rule.source == "build"
        repository_owned = rule.promote == "carry" and rule.source == "parent"
        if not (build_owned_rule or repository_owned):
            raise ValueError(
                f"rule {n}: a satellite rule is build-owned (promote = \"drop\", source = "
                f"\"build\") or repository-owned (promote = \"carry\", source = \"parent\"), "
                f"not promote = {rule.promote!r}, source = {rule.source!r}"
            )


def parse_satellite_manifest(text: str) -> SatelliteManifest:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"{MANIFEST_FILENAME} is not valid TOML: {exc}") from exc
    unknown = sorted(k for k in data if k not in _TOP_LEVEL_KEYS)
    if unknown:
        raise ValueError(f"{MANIFEST_FILENAME}: unknown top-level key(s) {', '.join(unknown)}")
    table = data.get(SATELLITE_TABLE)
    if not isinstance(table, dict):
        raise ValueError("not a satellite's manifest")
    extra = sorted(k for k in table if k not in _SATELLITE_KEYS)
    if extra:
        raise ValueError(f"[satellite] unknown key(s) {', '.join(extra)}")

    threshold = table.get("threshold")
    if _blank(threshold):
        raise ValueError("[satellite] threshold is required and must be a non-blank string")
    branch = table.get("branch", _DEFAULT_BRANCH)
    release = table.get("release", _DEFAULT_RELEASE)
    if _blank(branch):
        raise ValueError("[satellite] branch must be a non-blank string")
    if _blank(release):
        raise ValueError("[satellite] release must be a non-blank string")
    if branch == release:
        raise ValueError(f"[satellite] branch and release are both {branch!r}: they must differ")

    kwargs: dict = {}
    if "name" in table:
        if _blank(table["name"]):
            raise ValueError("[satellite] name must be a non-blank string")
        kwargs["name"] = table["name"]
    if "license" in table:
        if _blank(table["license"]):
            raise ValueError("[satellite] license must be a non-blank string")
        kwargs["license"] = table["license"]
    if "release_remote" in table:
        if _blank(table["release_remote"]):
            raise ValueError("[satellite] release_remote must be a non-blank string")
        kwargs["release_remote"] = table["release_remote"]
    if "published_branch" in table:
        if _blank(table["published_branch"]):
            raise ValueError("[satellite] published_branch must be a non-blank string")
        kwargs["published_branch"] = table["published_branch"]
    if "claims" in table:
        kwargs["claims"] = _claims(table["claims"])

    raw_rules = data.get("rule", [])
    if not isinstance(raw_rules, list) or not all(isinstance(r, dict) for r in raw_rules):
        raise ValueError(f"{MANIFEST_FILENAME}: `rule` must be a list of tables")
    rules = parse_rules(raw_rules)
    _check_profile(rules)
    return SatelliteManifest(
        rules=rules, threshold=threshold, branch=branch, release=release, **kwargs
    )


def load_satellite_manifest(repo: Path) -> SatelliteManifest:
    path = Path(repo) / MANIFEST_FILENAME
    if not path.is_file():
        raise FileNotFoundError(f"no {MANIFEST_FILENAME} under {repo}")
    return parse_satellite_manifest(path.read_text(encoding="utf-8"))


def manifest_at(repo: Path, commit: str) -> SatelliteManifest:
    done = subprocess.run(
        ["git", "show", f"{commit}:{MANIFEST_FILENAME}"],
        cwd=repo,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=_GIT_TIMEOUT,
    )
    if done.returncode != 0:
        raise FileNotFoundError(f"no {MANIFEST_FILENAME} at {commit} in {repo}")
    return parse_satellite_manifest(done.stdout.decode("utf-8"))


def build_owned(rule: AssetRule | None) -> bool:
    return rule is not None and rule.promote == "drop"


# ---------------------------------------------------------------------------------------------
# Git helpers
# ---------------------------------------------------------------------------------------------


def _git(
    cwd: Path,
    args: list[str],
    *,
    data: bytes | str | None = None,
    check: bool = True,
    env: dict | None = None,
    timeout: int = _GIT_TIMEOUT,
) -> subprocess.CompletedProcess:
    text = isinstance(data, str)
    done = subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=env,
        input=data,
        stdin=None if data is not None else subprocess.DEVNULL,
        capture_output=True,
        text=text,
        timeout=timeout,
    )
    if check and done.returncode != 0:
        stderr = done.stderr if text else done.stderr.decode("utf-8", errors="replace")
        raise RuntimeError(f"git {' '.join(args[:2])} failed in {cwd}: {stderr.strip()}")
    return done


def _out(cwd: Path, *args: str) -> str:
    return _git(cwd, list(args)).stdout.decode("utf-8", errors="replace")


def _head(cwd: Path) -> str:
    return _out(cwd, "rev-parse", "HEAD").strip()


def _is_ancestor(repo: Path, ancestor: str, descendant: str) -> bool:
    done = _git(repo, ["merge-base", "--is-ancestor", ancestor, descendant], check=False)
    return done.returncode == 0


# ---------------------------------------------------------------------------------------------
# Refusal 1: the build's directory
# ---------------------------------------------------------------------------------------------


def build_dir_of(framework_root: Path, build: str) -> Path:
    if not build or build in (".", "..") or "/" in build:
        raise ValueError(f"{build!r} is not a build name: name a build directly under data/")
    directory = Path(framework_root) / "data" / build
    if not directory.is_dir():
        raise ValueError(f"no build {build} under {framework_root}/data/")
    return directory


# ---------------------------------------------------------------------------------------------
# The plan commits
# ---------------------------------------------------------------------------------------------


def _plan_commits(build_dir: Path) -> tuple[list[dict], list[dict]]:
    """The build's synthesis commits and hand-edits, oldest first, from the BUILD's own log."""
    out = _out(
        build_dir,
        "log",
        "--reverse",
        "--format=%x1e%H%x1f%s%x1f%(trailers:key=Source-Commit,valueonly)",
        "HEAD",
    )
    synthesis: list[dict] = []
    hand_edits: list[dict] = []
    for record in out.split("\x1e"):
        fields = record.split("\x1f")
        if len(fields) != 3:
            continue
        commit, subject, trailer = (f.strip("\n") for f in fields)
        commit = commit.strip()
        if not subject.startswith("plan: "):
            continue
        rest = subject[len("plan: ") :]
        values = [line.strip() for line in trailer.splitlines() if line.strip()]
        source = values[0] if values else None
        if rest and " " not in rest:
            synthesis.append({"commit": commit, "stem": rest, "source": source})
        elif rest:
            hand_edits.append({"commit": commit, "stem": rest, "source": source})
    return synthesis, hand_edits


def plan_source(
    planned_from: list[tuple[str, str | None]],
    hand_edits: list[tuple[str, str]] = (),
    is_ancestor: Callable[[str, str], bool] | None = None,
) -> tuple[str | None, str]:
    if not planned_from:
        return None, "the build has no plan: commit"
    missing = [stem for stem, sha in planned_from if not sha]
    if missing:
        return None, f"{', '.join(missing)} records no Source-Commit"
    sources = {sha for _, sha in planned_from}
    if len(sources) > 1:
        details = ", ".join(f"{stem} {sha[:12]}" for stem, sha in planned_from)
        return None, f"the plan commits read different commits ({details})"
    source = planned_from[0][1]
    for commit, edit_source in hand_edits:
        descends = edit_source == source or (
            is_ancestor is not None and is_ancestor(source, edit_source)
        )
        if not descends:
            return None, (
                f"the hand-edit {commit} records Source-Commit: {edit_source[:12]}, "
                f"which does not descend from {source[:12]}"
            )
        source = edit_source
    return source, ""


def _planned_from(synthesis: list[dict]) -> list[tuple[str, str | None]]:
    return [(item["stem"], item["source"]) for item in synthesis]


def read_plan_source(repo: Path, build_dir: Path) -> tuple[str | None, str]:
    synthesis, edits = _plan_commits(build_dir)
    for item in synthesis:
        _refuse_off_branch(repo, item["source"], f"the plan commit {item['stem']}")
    for item in edits:
        _refuse_off_branch(repo, item["source"], f"the plan commit {item['commit'][:12]}")
    return _source_of(repo, synthesis, edits)


def _source_of(repo: Path, synthesis: list[dict], edits: list[dict]) -> tuple[str | None, str]:
    """`plan_source` over the plan's commits, refusing nothing."""
    hand_edits = [(item["commit"][:12], item["source"]) for item in edits if item["source"]]
    return plan_source(
        _planned_from(synthesis),
        hand_edits,
        is_ancestor=lambda ancestor, descendant: _is_ancestor(repo, ancestor, descendant),
    )


def _refuse_off_branch(repo: Path, sha: str | None, label: str) -> None:
    """Refusal 8: a recorded Source-Commit is a commit behind the repository's HEAD."""
    if sha and not _is_ancestor(repo, sha, "HEAD"):
        raise ValueError(
            f"{label} records Source-Commit: {sha}, which is not an ancestor of {repo}'s HEAD"
        )


# ---------------------------------------------------------------------------------------------
# The message
# ---------------------------------------------------------------------------------------------


def promotion_message(
    build: str,
    build_head: str,
    planned_from: list[tuple[str, str | None]],
    gates: list[tuple[str, str]],
    close_packet: str,
    threshold: str,
    summary: str,
    source: str | None,
    records: str | None = None,
) -> str:
    if planned_from:
        planned = (
            ", ".join(f"{stem} {sha or 'not recorded'}" for stem, sha in planned_from) + "."
        )
    else:
        planned = "not recorded"
    if gates:
        gate_text = "; ".join(f"{report} {result}" for report, result in gates) + "."
    else:
        gate_text = "none recorded"
    lines = [
        f"promote: {build}'s build-owned paths",
        "",
        f"Build: {build}, HEAD {build_head}.",
        f"Planned from: {planned}",
        f"Gates: {gate_text}",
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
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------------------------
# Reading files
# ---------------------------------------------------------------------------------------------


def _read_file(root: Path, path: str) -> CarryFile:
    full = Path(root) / path
    if full.is_symlink():
        return CarryFile(path, os.readlink(full), _SYMLINK)
    mode = _EXECUTABLE if full.stat().st_mode & 0o100 else _REGULAR
    return CarryFile(path, full.read_bytes(), mode)


def _same_carry(left: CarryFile, right: CarryFile) -> bool:
    if left.mode != right.mode:
        return False
    if left.mode == _SYMLINK:
        return str(left.data) == str(right.data)
    return left.data == right.data


# ---------------------------------------------------------------------------------------------
# Refusals 4 to 7, and the carry plan
# ---------------------------------------------------------------------------------------------


def _status_entries(repo: Path) -> tuple[list[str], list[str]]:
    """The tracked entries as `XY <path>`, and the untracked paths, from `status -z`."""
    raw = _out(repo, "status", "--porcelain", "-z", "--untracked-files=all")
    tokens = raw.split("\0")
    tracked: list[str] = []
    untracked: list[str] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if len(token) < 4:
            continue
        code, path = token[:2], token[3:]
        if code == "??":
            untracked.append(path)
        elif code == "!!":
            continue
        else:
            tracked.append(f"{code} {path}")
            if "R" in code or "C" in code:
                index += 1  # the rename's source path follows as its own entry
    return tracked, untracked


def _check_branch_and_clean(repo: Path, manifest: SatelliteManifest) -> list[str]:
    on = _out(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
    if on != manifest.branch:
        raise ValueError(f"{repo} is on {on}, not its working branch {manifest.branch}")
    tracked, untracked = _status_entries(repo)
    if tracked:
        raise ValueError(f"{repo} is not clean: {', '.join(tracked)}")
    classified = classify(sorted(untracked), manifest.rules)
    build_side = sorted(p for p in untracked if build_owned(classified[p]))
    if build_side:
        raise ValueError(
            f"{repo} is not clean: untracked under build-owned paths: {', '.join(build_side)}"
        )
    loose = sorted(p for p in untracked if classified[p] is None)
    if loose:
        raise ValueError(
            f"{repo} is not clean: untracked, and no rule of {MANIFEST_FILENAME} "
            f"classifies: {', '.join(loose)}"
        )
    return sorted(untracked)


def _check_branch_only(repo: Path, manifest: SatelliteManifest) -> str:
    on = _out(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
    if on != manifest.branch:
        raise ValueError(f"{repo} is on {on}, not its working branch {manifest.branch}")
    return on


def _close_packet(repo: Path, build: str, branch: str) -> str:
    """Refusal 5: the newest commit on the branch carrying `Close-Packet: <build>`."""
    out = _out(
        repo,
        "log",
        f"--format=%x1e%H%x1f%(trailers:key={CLOSE_PACKET_TRAILER},valueonly)"
        f"%x1f%(trailers:key={SUPERSEDED_BY_TRAILER},valueonly)",
        branch,
        "--",
    )
    for record in out.split("\x1e"):
        fields = record.split("\x1f")
        if len(fields) != 3:
            continue
        commit = fields[0].strip()
        named = [line.strip() for line in fields[1].splitlines() if line.strip()]
        if build not in named:
            continue
        superseded = [line.strip() for line in fields[2].splitlines() if line.strip()]
        if superseded:
            raise ValueError(
                f"the close packet of {build} ({commit[:12]}) is superseded by "
                f"{', '.join(superseded)}"
            )
        return commit
    raise ValueError(f"no {CLOSE_PACKET_TRAILER}: {build} commit on {branch} of {repo}")


def _gates(repo: Path, build: str, planned_from: list[tuple[str, str | None]]) -> list[tuple[str, str]]:
    gates: list[tuple[str, str]] = []
    for stem, _ in planned_from:
        name = f"GATE_{stem}_{build}.md"
        report = Path(repo) / ".ai" / "reports" / name
        if not report.is_file():
            continue
        text = report.read_text(encoding="utf-8")
        result = gate_result(text)
        if result == "FAIL":
            reason = accepted_fail(text)
            if reason is not None:
                result = f"FAIL (accepted by the Operator: {reason})"
        gates.append((name, result))
    return sorted(gates)


def plan_carry_into(
    build: str,
    repo: Path,
    build_dir: Path,
    manifest: SatelliteManifest,
    build_paths: list[str],
    read: Callable[[str], CarryFile],
) -> SatellitePromotion:
    repo = Path(repo)
    build_dir = Path(build_dir)
    untracked = _check_branch_and_clean(repo, manifest)  # refusal 4
    close_packet = _close_packet(repo, build, manifest.branch)  # refusal 5

    changes = _out(build_dir, "status", "--porcelain", "--untracked-files=no").strip("\n")
    if changes:  # refusal 6
        listed = "; ".join(changes.splitlines()[:_LISTED_FINDINGS])
        raise ValueError(f"{build} has uncommitted changes to tracked files: {listed}")

    repo_paths = tracked_paths(repo)
    carried_from = sorted(p for p in build_paths if not is_build_run_state(p))
    classified = classify(sorted(set(repo_paths) | set(carried_from)), manifest.rules)
    loose = [f"{p} (repository)" for p in repo_paths if classified[p] is None]
    loose += [f"{p} (build)" for p in carried_from if classified[p] is None]
    if loose:  # refusal 7
        raise ValueError(f"no rule of {MANIFEST_FILENAME} classifies: {', '.join(loose)}")

    build_set, repo_set = set(carried_from), set(repo_paths)
    added: list[CarryFile] = []
    replaced: list[CarryFile] = []
    deleted: list[str] = []
    unchanged: list[str] = []
    for path in sorted(build_set | repo_set):
        if not build_owned(classified[path]):
            continue
        if path in build_set and path not in repo_set:
            added.append(read(path))
        elif path in build_set:
            theirs = read(path)
            if _same_carry(theirs, _read_file(repo, path)):
                unchanged.append(path)
            else:
                replaced.append(theirs)
        else:
            deleted.append(path)

    synthesis, _ = _plan_commits(build_dir)
    planned_from = _planned_from(synthesis)
    return SatellitePromotion(
        build=build,
        build_head=_head(build_dir),
        close_packet=close_packet,
        planned_from=planned_from,
        gates=_gates(repo, build, planned_from),
        untracked=untracked,
        added=added,
        replaced=replaced,
        deleted=deleted,
        unchanged=unchanged,
        manifest=manifest,
        repo=repo,
    )


# ---------------------------------------------------------------------------------------------
# The build's records
# ---------------------------------------------------------------------------------------------


def _committed_records(build_dir: Path) -> list[tuple[str, bytes]]:
    """`(<file name>, <bytes>)` of each committed milestone spec and the retrospective."""
    listing = _git(
        build_dir,
        ["ls-tree", "-r", "-z", "HEAD", "--", ".ai/milestones", ".ai/RETROSPECTIVE.md"],
    ).stdout.decode("utf-8", errors="replace")
    found: list[tuple[str, bytes]] = []
    for entry in listing.split("\0"):
        if not entry:
            continue
        meta, _, path = entry.partition("\t")
        mode, _, rest = meta.partition(" ")
        kind, _, oid = rest.partition(" ")
        if kind != "blob" or mode not in ("100644", "100755"):
            continue
        direct_milestone = (
            path.startswith(".ai/milestones/")
            and path.endswith(".md")
            and "/" not in path[len(".ai/milestones/") :]
        )
        if not (direct_milestone or path == ".ai/RETROSPECTIVE.md"):
            continue
        blob = _git(build_dir, ["cat-file", "blob", oid]).stdout
        found.append((path.rsplit("/", 1)[1], blob))
    return found


def plan_records(
    build: str, repo: Path, build_dir: Path, manifest: SatelliteManifest
) -> BuildRecords:
    repo = Path(repo)
    directory = f"{RECORDS_DIR}/{build}"
    records = BuildRecords(build=build, repo=repo, directory=directory)
    destinations = sorted(
        ((f"{directory}/{name}", data) for name, data in _committed_records(Path(build_dir))),
        key=lambda pair: pair[0],
    )
    if not destinations:
        return records

    paths = [path for path, _ in destinations]
    classified = classify(paths, manifest.rules)
    private = [
        p
        for p in paths
        if classified[p] is not None
        and classified[p].promote == "carry"
        and classified[p].source == "parent"
        and classified[p].publish is False
    ]
    not_private = sorted(set(paths) - set(private))
    if not_private:
        raise ValueError(
            f"the records of {build} would not stay private: the first rule of "
            f"{MANIFEST_FILENAME} for {', '.join(not_private)} is not promote = \"carry\", "
            f'source = "parent", publish = false'
        )

    existing: dict[str, bool] = {}
    bad: list[str] = []
    for path, data in destinations:
        target = repo / path
        if not (target.exists() or target.is_symlink()):
            continue
        if target.is_symlink() or not target.is_file() or target.read_bytes() != data:
            bad.append(path)
        else:
            existing[path] = True
    if bad:
        raise ValueError(
            f"{repo} already holds other bytes at {', '.join(sorted(bad))}: "
            "a build's records are never rewritten"
        )

    tracked = set(tracked_paths(repo)) if existing else set()
    for path, data in destinations:
        if existing.get(path) and path in tracked:
            records.unchanged.append(path)
        else:
            records.added.append(CarryFile(path, data, _REGULAR))
    return records


def plan_records_commit(framework_root: Path, build: str, repo: Path) -> RecordsCommit:
    build_dir = build_dir_of(framework_root, build)  # refusal 1
    _check_source_root(build, build_dir, repo)  # refusal 2
    manifest = load_satellite_manifest(repo)  # refusal 3
    branch = _check_branch_only(repo, manifest)
    close_packet = _close_packet(repo, build, branch)  # refusal 5
    records = plan_records(build, repo, build_dir, manifest)
    if len(records.added) == 0:
        if records.unchanged:
            raise ValueError(
                f"nothing to add: {repo} already holds the records of {build} "
                f"under {records.directory}"
            )
        raise ValueError(f"nothing to add: {build} has no committed milestones or retrospective")
    return RecordsCommit(records=records, branch=branch, close_packet=close_packet)


def _literal(paths: list[str]) -> list[str]:
    return [f":(literal){path}" for path in paths]


def _write_one(root: Path, item: CarryFile) -> None:
    target = Path(root) / item.path
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink() or target.exists():
        target.unlink()
    if item.mode == _SYMLINK:
        os.symlink(str(item.data), target)
        return
    data = item.data if isinstance(item.data, bytes) else str(item.data).encode("utf-8")
    target.write_bytes(data)
    target.chmod(0o755 if item.mode == _EXECUTABLE else 0o644)


def apply_records(plan: RecordsCommit) -> str:
    records = plan.records
    repo = Path(records.repo)
    for item in records.added:
        _write_one(repo, item)
    paths = _literal([item.path for item in records.added])
    _git(repo, ["add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul"], data="\0".join(paths).encode())
    _git(
        repo,
        ["commit", "-F", "-", "--", *paths],
        data=f"Add the milestones and retrospective of {records.build}\n",
    )
    return _head(repo)


# ---------------------------------------------------------------------------------------------
# plan_promotion
# ---------------------------------------------------------------------------------------------


def _check_source_root(build: str, build_dir: Path, repo: Path) -> None:
    """Refusal 2: the build's `.ai/source_root` resolves to the repository."""
    recorded = satellite_root(build_dir)
    if recorded is None:
        raise ValueError(f"{build} is not a satellite build (no .ai/source_root)")
    if Path(recorded).resolve() != Path(repo).resolve():
        raise ValueError(f"{build} was built from {recorded}, not {repo}")


def _check_layout(
    build: str, repo: Path, build_dir: Path, source: str | None
) -> None:
    commit = source or _head(repo)
    layout = read_layout(read_contracts(repo, commit))
    tracked = tracked_files(build_dir)
    findings = coverage_violations(layout, tracked) + boundary_violations(
        build_dir, layout, tracked
    )
    if not findings:
        return
    shown = "; ".join(findings[:_LISTED_FINDINGS])
    if len(findings) > _LISTED_FINDINGS:
        shown += f"; … {len(findings) - _LISTED_FINDINGS} more"
    raise ValueError(
        f"the layout check fails for {build} against the directives at {commit[:12]} "
        f"({len(findings)} finding(s)): {shown}"
    )


def plan_promotion(framework_root: Path, build: str, repo: Path) -> SatellitePromotion:
    repo = Path(repo)
    build_dir = build_dir_of(framework_root, build)  # 1
    _check_source_root(build, build_dir, repo)  # 2
    manifest = load_satellite_manifest(repo)  # 3
    plan = plan_carry_into(  # 4 to 7
        build,
        repo,
        build_dir,
        manifest,
        tracked_paths(build_dir),
        lambda path: _read_file(build_dir, path),
    )
    source, why = read_plan_source(repo, build_dir)  # 8
    _check_layout(build, repo, build_dir, source)  # 9
    changes = carried_changes(build_dir) if (build_dir / ".ai" / "carried").exists() else []
    if changes:  # 10
        raise ValueError(
            f"carried path(s) changed in {build} since its seed: {', '.join(changes)}"
        )

    plan.plan_source = source
    plan.plan_source_why = why
    plan.records = plan_records(build, repo, build_dir, manifest)
    held = {item.path for item in plan.records.added}
    plan.untracked = [path for path in plan.untracked if path not in held]
    return plan


# ---------------------------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------------------------


def write_carry(plan: SatellitePromotion) -> list[str]:
    repo = Path(plan.repo if plan.repo is not None else plan.records.repo)
    touched: list[str] = []
    for path in plan.deleted:
        target = repo / path
        if target.is_symlink() or target.exists():
            target.unlink()
        parent = target.parent
        while parent != repo and parent.is_dir() and not any(parent.iterdir()):
            parent.rmdir()
            parent = parent.parent
        touched.append(path)
    for item in [*plan.added, *plan.replaced]:
        _write_one(repo, item)
        touched.append(item.path)
    if plan.records is not None:
        for item in plan.records.added:
            _write_one(repo, item)
            touched.append(item.path)
    return touched


def apply_promotion(plan: SatellitePromotion) -> str:
    # From here on: no read of the build, and no import of a `delta_console` module.
    repo = Path(plan.repo if plan.repo is not None else plan.records.repo)
    touched = write_carry(plan)
    if touched:
        _git(
            repo,
            ["add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul"],
            data="\0".join(_literal(touched)).encode("utf-8"),
        )
    _git(repo, ["commit", "--allow-empty", "-F", "-"], data=plan.message())
    return _head(repo)


# ---------------------------------------------------------------------------------------------
# promote release: git helpers
# ---------------------------------------------------------------------------------------------

_ZEROS = "0" * 40
_NO_PLAN_SOURCE_NOTE = (
    'the promotion {promotion} records no Plan-Source: the publish = "plan" paths are '
    "published as it holds them"
)


def _text(done: subprocess.CompletedProcess) -> str:
    return done.stdout.decode("utf-8", errors="replace")


def _resolve_commit(repo: Path, rev: str) -> str | None:
    if not rev or rev.startswith("-"):
        return None
    done = _git(repo, ["rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"], check=False)
    return _text(done).strip() if done.returncode == 0 else None


def _resolve_ref(repo: Path, ref: str) -> str | None:
    done = _git(repo, ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], check=False)
    return _text(done).strip() if done.returncode == 0 else None


def _checked_out(repo: Path, release: str) -> bool:
    listing = _text(_git(repo, ["worktree", "list", "--porcelain"]))
    return any(line.strip() == f"branch refs/heads/{release}" for line in listing.splitlines())


def _trailer_values(repo: Path, rev: str, key: str) -> list[str]:
    done = _git(repo, ["log", "-1", f"--format=%(trailers:key={key},valueonly)", rev, "--"])
    return [line.strip() for line in _text(done).splitlines() if line.strip()]


def _first_trailer(repo: Path, rev: str, key: str) -> str | None:
    values = _trailer_values(repo, rev, key)
    return values[0] if values else None


def _tree(repo: Path, rev: str) -> dict[str, tuple[str, str]]:
    """`{path: (mode, blob id)}` of a commit's whole tree, read with `-z` so no path is quoted."""
    raw = _git(repo, ["ls-tree", "-r", "-z", "--full-tree", rev]).stdout
    listing = raw.decode("utf-8", errors="surrogateescape")
    found: dict[str, tuple[str, str]] = {}
    for entry in listing.split("\0"):
        if not entry:
            continue
        meta, _, path = entry.partition("\t")
        mode, _, rest = meta.partition(" ")
        _, _, oid = rest.partition(" ")
        found[path] = (mode, oid)
    return found


def _entry_lines(entries: dict[str, tuple[str, str]]) -> list[str]:
    return [f"{mode} {oid}\t{path}" for path, (mode, oid) in sorted(entries.items())]


def _manifest_and_text(repo: Path, commit: str) -> tuple[SatelliteManifest, bool]:
    """The manifest at a commit, and whether it names `claims` itself."""
    done = _git(repo, ["show", f"{commit}:{MANIFEST_FILENAME}"], check=False)
    if done.returncode != 0:
        raise FileNotFoundError(f"no {MANIFEST_FILENAME} at {commit} in {repo}")
    text = _text(done)
    manifest = parse_satellite_manifest(text)
    table = tomllib.loads(text).get(SATELLITE_TABLE, {})
    return manifest, "claims" in table


def _read_blob(repo: Path, oid: str) -> bytes:
    return _git(repo, ["cat-file", "blob", oid]).stdout


def _write_commit(repo: Path, entries: dict[str, tuple[str, str]], message: str, parent: str | None) -> str:
    """A commit of exactly `entries`, built in a temporary index: nothing of the repository's own
    index, working tree or branch is read or written."""
    with tempfile.TemporaryDirectory(prefix="deltactl-index-") as scratch:
        env = {**os.environ, "GIT_INDEX_FILE": os.path.join(scratch, "index")}
        _git(repo, ["read-tree", "--empty"], env=env)
        lines = "".join(f"{line}\0" for line in _entry_lines(entries))
        _git(
            repo,
            ["update-index", "-z", "--index-info"],
            data=lines.encode("utf-8", errors="surrogateescape"),
            env=env,
        )
        tree = _text(_git(repo, ["write-tree"], env=env)).strip()
        args = ["commit-tree", tree]
        if parent is not None:
            args += ["-p", parent]
        args += ["-F", "-"]
        done = _git(repo, args, data=message.encode("utf-8"), env=env)
        return _text(done).strip()


# ---------------------------------------------------------------------------------------------
# The Claims List
# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Claim:
    file: str
    line: int
    token: str
    kind: str

    def render(self) -> str:
        return f"{self.file}:{self.line}: {self.token} ({self.kind})"


_SPAN = re.compile(r"`([^`\n]*)`")
_INLINE_LINK = re.compile(r"\]\(\s*(<[^>]*>|[^\s)]*)")
_REFERENCE_DEFINITION = re.compile(r"^\s*\[[^\]]*\]:\s*(<[^>]*>|\S+)")
_HOME_STOP = re.compile(r"""[\s`)"'<>]""")


def _normalize_token(raw: str) -> str:
    if "://" in raw or raw.startswith("mailto:"):
        return ""
    token = raw.split("#", 1)[0]
    while token.startswith("./"):
        token = token[2:]
    return token.rstrip("/")


def _target(match: "re.Match[str]") -> tuple[int, str]:
    value, start = match.group(1), match.start(1)
    if value.startswith("<"):
        value, start = value[1:].rstrip(">"), start + 1
    return start, value


def _token_spans(line: str) -> list[tuple[int, str]]:
    """`(start offset, token)` of a line, in order of offset, a repeated token once."""
    raw: list[tuple[int, str]] = []
    for span in _SPAN.finditer(line):
        for word in re.finditer(r"\S+", span.group(1)):
            raw.append((span.start(1) + word.start(), word.group(0)))
    for link in _INLINE_LINK.finditer(line):
        raw.append(_target(link))
    reference = _REFERENCE_DEFINITION.match(line)
    if reference is not None:
        raw.append(_target(reference))
    found: list[tuple[int, str]] = []
    seen: set[str] = set()
    for offset, value in sorted(raw):
        token = _normalize_token(value)
        if token and token not in seen:
            seen.add(token)
            found.append((offset, token))
    return found


def claim_tokens(line: str) -> list[str]:
    return [token for _, token in _token_spans(line)]


def _home_spans(line: str) -> list[tuple[int, str]]:
    home = str(Path.home())
    if home in ("", "/"):
        return []
    found: list[tuple[int, str]] = []
    for match in re.finditer(re.escape(home) + r"(?![\w.\-])", line):
        stop = _HOME_STOP.search(line, match.end())
        token = line[match.start() : stop.start() if stop else len(line)].rstrip(".,;:")
        found.append((match.start(), token))
    return found


def _prefixes(paths) -> set[str]:
    found: set[str] = set()
    for path in paths:
        parts = path.split("/")
        for count in range(1, len(parts)):
            found.add("/".join(parts[:count]))
    return found


def _tag_commits(repo: Path) -> dict[str, str]:
    """`{tag name: the commit it peels to}`, annotated or lightweight."""
    listing = _text(
        _git(repo, ["for-each-ref", "--format=%(refname)%1f%(objectname)%1f%(*objectname)", "refs/tags"])
    )
    found: dict[str, str] = {}
    for record in listing.splitlines():
        fields = record.split("\x1f")
        if len(fields) == 3:
            found[fields[0].removeprefix("refs/tags/")] = fields[2] or fields[1]
    return found


def _scan_claims(
    repo: Path,
    files: list[tuple[str, bytes]],
    tracked: set[str],
    published: set[str],
    tip: str | None,
) -> list[Claim]:
    tracked_dirs, published_dirs = _prefixes(tracked), _prefixes(published)
    tags = _tag_commits(repo)
    history: set[str] = set()
    if tip is not None and tags:
        history = set(_text(_git(repo, ["rev-list", tip])).split())
    claims: list[Claim] = []
    for name, data in files:
        lines = data.decode("utf-8", errors="replace").split("\n")
        for number, line in enumerate(lines, start=1):
            found: list[tuple[int, int, str, str]] = []
            for offset, token in _token_spans(line):
                if (token in tracked or token in tracked_dirs) and not (
                    token in published or token in published_dirs
                ):
                    found.append((offset, 0, token, CLAIM_PATH))
                if token in tags and (tip is None or tags[token] not in history):
                    found.append((offset, 1, token, CLAIM_TAG))
            for offset, token in _home_spans(line):
                if token:
                    found.append((offset, 2, token, CLAIM_HOME))
            seen: set[tuple[str, str]] = set()
            for _, _, token, kind in sorted(found):
                if (token, kind) not in seen:
                    seen.add((token, kind))
                    claims.append(Claim(name, number, token, kind))
    return claims


def _claim_files(
    repo: Path,
    manifest: SatelliteManifest,
    explicit: bool,
    entries: dict[str, tuple[str, str]],
    commit: str,
    refusal: str,
) -> tuple[list[tuple[str, bytes]], list[str]]:
    """The claims files the published entries hold, and a line for each default one they lack."""
    missing = [path for path in manifest.claims if path not in entries]
    if missing and explicit:
        raise ValueError(f"{refusal} {commit[:12]}: {', '.join(missing)}")
    unread = [f"{path}: not in the published tree of {commit[:12]}; no claims read" for path in missing]
    files = [(path, _read_blob(repo, entries[path][1])) for path in manifest.claims if path in entries]
    return files, unread


# ---------------------------------------------------------------------------------------------
# promote release --tag
# ---------------------------------------------------------------------------------------------


@dataclass
class Release:
    repo: Path
    tag: str
    branch: str
    release: str
    commit: str
    promotion: str
    build: str
    entries: list[str]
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


def _resolve_release_commit(repo: Path, branch: str, commit: str | None) -> str:
    working = _resolve_ref(repo, f"refs/heads/{branch}")
    if working is None:
        raise ValueError(f"{repo} has no working branch {branch}")
    if commit is None:
        return working
    resolved = _resolve_commit(repo, commit)
    if resolved is None:
        raise ValueError(f"{commit} does not name a commit of {repo}")
    if not _is_ancestor(repo, resolved, f"refs/heads/{branch}"):
        raise ValueError(
            f"{commit} is not on the working branch {branch}: it is not an ancestor of "
            f"refs/heads/{branch}"
        )
    return resolved


def _find_promotion(repo: Path, commit: str) -> tuple[str, str]:
    """`(P, build)`: the first commit of `git log --first-parent <commit>` carrying the trailer."""
    out = _text(
        _git(
            repo,
            [
                "log",
                "--first-parent",
                f"--format=%x1e%H%x1f%(trailers:key={PROMOTED_BUILD_TRAILER},valueonly)",
                commit,
                "--",
            ],
        )
    )
    for record in out.split("\x1e"):
        fields = record.split("\x1f")
        if len(fields) != 2:
            continue
        values = [line.strip() for line in fields[1].splitlines() if line.strip()]
        if values:
            return fields[0].strip(), values[0]
    raise ValueError(
        f"no promotion behind {commit[:12]}: no commit of its first-parent history carries "
        f"{PROMOTED_BUILD_TRAILER}"
    )


def _published_remote_ref(repo: Path, manifest: SatelliteManifest) -> tuple[str, str] | None:
    for remote in _text(_git(repo, ["remote"])).split():
        ref = f"refs/remotes/{remote}/{manifest.published_branch}"
        sha = _resolve_ref(repo, ref)
        if sha is None:
            continue
        for trailer in (RELEASE_SOURCE_TRAILER, DOCS_SOURCE_TRAILER):
            if _trailer_values(repo, sha, trailer):
                return ref, sha
    return None


def _released_from(repo: Path, release: str, commit: str) -> str | None:
    out = _text(
        _git(
            repo,
            [
                "log",
                f"--format=%x1e%H%x1f%(trailers:key={RELEASE_SOURCE_TRAILER},valueonly)",
                f"refs/heads/{release}",
                "--",
            ],
        )
    )
    for record in out.split("\x1e"):
        fields = record.split("\x1f")
        if len(fields) == 2 and commit in [line.strip() for line in fields[1].splitlines()]:
            return fields[0].strip()
    return None


def _tip_source(repo: Path, tip: str) -> tuple[str, str]:
    """`(trailer, source commit)` of a release tip; refused when it carries neither trailer."""
    for trailer in (RELEASE_SOURCE_TRAILER, DOCS_SOURCE_TRAILER):
        value = _first_trailer(repo, tip, trailer)
        if value:
            return trailer, value
    raise ValueError(
        f"the release tip {tip[:12]} carries no {RELEASE_SOURCE_TRAILER} or "
        f"{DOCS_SOURCE_TRAILER}: it was not made by promote release"
    )


def _check_version(repo: Path, tag: str, commit: str) -> None:
    done = _git(repo, ["show", f"{commit}:pyproject.toml"], check=False)
    if done.returncode != 0:
        return
    try:
        data = tomllib.loads(_text(done))
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"pyproject.toml at {commit[:12]} is not valid TOML: {exc}") from exc
    project = data.get("project")
    if not isinstance(project, dict) or "version" not in project:
        return
    version = project["version"]
    wanted = tag[1:] if tag.startswith("v") else tag
    if str(version) != wanted:
        raise ValueError(
            f"the tag {tag} releases version {wanted}, but pyproject.toml at {commit[:12]} says "
            f"[project].version = '{version}': bump one of them"
        )


def _published_entries(
    repo: Path,
    manifest: SatelliteManifest,
    c_tree: dict[str, tuple[str, str]],
    plan_commit: str,
    commit: str,
) -> tuple[dict[str, tuple[str, str]], int]:
    classified = classify(sorted(c_tree), manifest.rules)
    entries = {
        path: entry
        for path, entry in c_tree.items()
        if classified[path] is not None and classified[path].publish is True
    }
    plan_tree = c_tree if plan_commit == commit else _tree(repo, plan_commit)
    plan_classified = classify(sorted(plan_tree), manifest.rules)
    taken = 0
    for path, entry in plan_tree.items():
        rule = plan_classified[path]
        if rule is not None and rule.publish == PUBLISH_PLAN:
            entries[path] = entry
            taken += 1
    return entries, taken


def plan_release(repo: Path, tag: str, commit: str | None = None) -> Release:
    repo = Path(repo)
    manifest = load_satellite_manifest(repo)
    branch, release = manifest.branch, manifest.release

    # 1: the tag
    if tag.startswith("-"):
        raise ValueError(f"{tag!r} is not a tag name: it starts with -")
    if _git(repo, ["check-ref-format", f"refs/tags/{tag}"], check=False).returncode != 0:
        raise ValueError(f"{tag!r} is not a tag name (git check-ref-format refs/tags/{tag} fails)")
    if _resolve_ref_exists(repo, f"refs/tags/{tag}"):
        raise ValueError(f"the tag {tag} already exists in {repo}")
    # 2: the release branch is no checkout
    if _checked_out(repo, release):
        raise ValueError(f"{repo} has {release} checked out: a release never touches a checkout")
    # 3: the commit
    c = _resolve_release_commit(repo, branch, commit)
    # 4: the promotion
    p, build = _find_promotion(repo, c)
    # 5: no build-owned path changed since it
    changed = [
        path
        for path in _git(repo, ["diff", "--name-only", "--no-renames", "-z", p, c]).stdout.decode(
            "utf-8", errors="surrogateescape"
        ).split("\0")
        if path
    ]
    if changed:
        at_p, at_c = manifest_at(repo, p), manifest_at(repo, c)
        under_p = classify(changed, at_p.rules)
        under_c = classify(changed, at_c.rules)
        owned = [path for path in changed if build_owned(under_p[path]) or build_owned(under_c[path])]
        if owned:
            raise ValueError(
                f"build-owned path(s) changed since the promotion {p} ({build}): {', '.join(owned)}"
            )
    tip = _resolve_ref(repo, f"refs/heads/{release}")
    # 6: a root release after a publish
    if tip is None:
        published = _published_remote_ref(repo, manifest)
        if published is not None:
            ref, sha = published
            raise ValueError(
                f"{release} has been published: {ref} is at {sha}, a release commit, whose "
                f"{release} branch is gone here; a fix is the next version: restore {release} "
                f"from it (git branch {release} {ref}) and release again"
            )
    # 7: already released
    if tip is not None:
        at = _released_from(repo, release, c)
        if at is not None:
            raise ValueError(
                f"{c[:12]} is already released: {at[:12]} on {release} carries "
                f"{RELEASE_SOURCE_TRAILER}: {c}"
            )
    # 8: only forward
    if tip is not None:
        trailer, source = _tip_source(repo, tip)
        if not _is_ancestor(repo, source, c):
            raise ValueError(
                f"a release only moves forward: {c[:12]} does not hold the {release} tip's "
                f"{trailer} {source[:12]} in its history"
            )
    # 9: every path classified
    c_manifest, explicit = _manifest_and_text(repo, c)
    c_tree = _tree(repo, c)
    classified = classify(sorted(c_tree), c_manifest.rules)
    loose = [path for path in sorted(c_tree) if classified[path] is None]
    if loose:
        raise ValueError(f"no rule of {MANIFEST_FILENAME} at {c[:12]} classifies: {', '.join(loose)}")
    # 10: the plan source
    source = _first_trailer(repo, p, PLAN_SOURCE_TRAILER)
    if source is not None:
        known = _git(repo, ["cat-file", "-e", f"{source}^{{commit}}"], check=False).returncode == 0
        if source.startswith("-") or not known or not _is_ancestor(repo, source, p):
            raise ValueError(
                f"the promotion {p[:12]} records {PLAN_SOURCE_TRAILER}: {source}, which is not "
                "an ancestor of it: its directives cannot be published"
            )
    # 11: something to publish
    entries, plan_taken = _published_entries(repo, c_manifest, c_tree, source or p, c)
    tip_tree = _tree(repo, tip) if tip is not None else {}
    if not entries or entries == tip_tree:
        raise ValueError(f"nothing to release: nothing of {c[:12]} differs from {release}'s tip")
    # 12: the tag against the version
    _check_version(repo, tag, c)
    # 13: the claims files
    files, unread = _claim_files(repo, c_manifest, explicit, entries, c, "claims file(s) not published at")
    claims = _scan_claims(repo, files, set(c_tree), set(entries), tip)

    note = ""
    if plan_taken and source is None:
        note = _NO_PLAN_SOURCE_NOTE.format(promotion=p[:12])
    return Release(
        repo=repo,
        tag=tag,
        branch=branch,
        release=release,
        commit=c,
        promotion=p,
        build=build,
        entries=_entry_lines(entries),
        tip=tip,
        claims=claims,
        claims_unread=unread,
        plan_source=source,
        plan_entries=plan_taken,
        plan_note=note,
    )


def _resolve_ref_exists(repo: Path, ref: str) -> bool:
    return _git(repo, ["rev-parse", "--verify", "--quiet", ref], check=False).returncode == 0


def _entries_of(lines: list[str]) -> dict[str, tuple[str, str]]:
    found: dict[str, tuple[str, str]] = {}
    for line in lines:
        meta, _, path = line.partition("\t")
        mode, _, oid = meta.partition(" ")
        found[path] = (mode, oid)
    return found


def apply_release(plan: Release) -> str:
    repo = Path(plan.repo)
    ref = f"refs/heads/{plan.release}"
    new = _write_commit(repo, _entries_of(plan.entries), plan.message(), plan.tip)
    _git(repo, ["update-ref", ref, new, plan.tip or _ZEROS])
    done = _git(repo, ["tag", "-a", plan.tag, "-m", plan.tag, new], check=False)
    if done.returncode != 0:
        reason = done.stderr.decode("utf-8", errors="replace").strip()
        if plan.tip is not None:
            _git(repo, ["update-ref", ref, plan.tip, new])
            raise RuntimeError(
                f"tag {plan.tag} failed; {ref} moved back to {plan.tip[:12]}: {reason}"
            )
        _git(repo, ["update-ref", "-d", ref, new])
        raise RuntimeError(f"tag {plan.tag} failed; {ref} removed: {reason}")
    return new


# ---------------------------------------------------------------------------------------------
# promote release --docs
# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class DocsChange:
    path: str
    kind: str
    added: int | None = None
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
    entries: list[str]
    changes: list[DocsChange]
    held: list[str] = field(default_factory=list)
    claims_unread: list[str] = field(default_factory=list)

    def message(self) -> str:
        return (
            f"release: the docs of {self.commit[:12]}\n\n"
            f"The docs paths of {self.commit[:12]} on {self.tip[:12]}; no tag.\n\n"
            f"{DOCS_SOURCE_TRAILER}: {self.commit}\n"
        )


def _numstat(repo: Path, tip: str, commit: str, path: str) -> tuple[int | None, int | None]:
    raw = _git(
        repo,
        ["diff", "--numstat", "-z", "--no-renames", tip, commit, "--", f":(literal){path}"],
    ).stdout.decode("utf-8", errors="surrogateescape")
    for record in raw.split("\0"):
        fields = record.split("\t", 2)
        if len(fields) == 3 and fields[0] != "-" and fields[1] != "-":
            return int(fields[0]), int(fields[1])
    return None, None


def plan_docs_release(repo: Path, commit: str | None = None) -> DocsRelease:
    repo = Path(repo)
    manifest = load_satellite_manifest(repo)
    branch, release = manifest.branch, manifest.release

    # 1: no checkout, and a commit on the working branch
    if _checked_out(repo, release):
        raise ValueError(f"{repo} has {release} checked out: a release never touches a checkout")
    c = _resolve_release_commit(repo, branch, commit)
    # 2: a release to go on top of
    tip = _resolve_ref(repo, f"refs/heads/{release}")
    if tip is None:
        raise ValueError(
            f"{repo} has no release branch {release}: a docs release goes on top of a release "
            "(promote release --tag <tag> first)"
        )
    # 3: only forward
    trailer, source = _tip_source(repo, tip)
    if not _is_ancestor(repo, source, c):
        raise ValueError(
            f"a release only moves forward: {c[:12]} does not hold the {release} tip's "
            f"{trailer} {source[:12]} in its history"
        )
    # 4: a docs rule
    c_manifest, explicit = _manifest_and_text(repo, c)
    if not any(rule.docs for rule in c_manifest.rules):
        raise ValueError(
            f"no rule of {MANIFEST_FILENAME} at {c[:12]} sets docs = true: nothing is a docs path"
        )
    c_tree, tip_tree = _tree(repo, c), _tree(repo, tip)
    names = sorted(set(c_tree) | set(tip_tree))
    classified = classify(names, c_manifest.rules)

    def docs(path: str) -> bool:
        rule = classified[path]
        return rule is not None and rule.docs and path != MANIFEST_FILENAME

    docs_paths = [path for path in names if docs(path)]
    differing = [path for path in docs_paths if c_tree.get(path) != tip_tree.get(path)]
    # 5: something to release
    if not differing:
        raise ValueError(
            f"nothing to release: no docs path differs between {release}'s tip {tip[:12]} "
            f"and {c[:12]}"
        )
    entries = {path: entry for path, entry in tip_tree.items() if not docs(path)}
    entries.update({path: c_tree[path] for path in docs_paths if path in c_tree})
    # 6, 7: the claims
    files, unread = _claim_files(
        repo, c_manifest, explicit, entries, c, "claims file(s) not in the docs release of"
    )
    claims = _scan_claims(repo, files, set(c_tree), set(entries), tip)
    if claims:
        raise ValueError(
            f"the docs release of {c[:12]} would publish {len(claims)} reference(s) outside "
            f"the published tree: {'; '.join(claim.render() for claim in claims)}"
        )

    changes: list[DocsChange] = []
    for path in differing:
        kind = (
            DOCS_ADDED if path not in tip_tree else DOCS_DELETED if path not in c_tree else DOCS_CHANGED
        )
        added, removed = _numstat(repo, tip, c, path)
        changes.append(DocsChange(path, kind, added, removed))

    tagged = {
        path: entry
        for path, entry in c_tree.items()
        if classified[path] is not None and classified[path].publish is True
    }
    held = sorted(
        path
        for path in set(tagged) | set(tip_tree)
        if not docs(path)
        and not (classified[path] is not None and classified[path].publish == PUBLISH_PLAN)
        and tagged.get(path) != tip_tree.get(path)
    )
    return DocsRelease(
        repo=repo,
        branch=branch,
        release=release,
        commit=c,
        tip=tip,
        entries=_entry_lines(entries),
        changes=changes,
        held=held,
        claims_unread=unread,
    )


def apply_docs_release(plan: DocsRelease) -> str:
    repo = Path(plan.repo)
    new = _write_commit(repo, _entries_of(plan.entries), plan.message(), plan.tip)
    _git(repo, ["update-ref", f"refs/heads/{plan.release}", new, plan.tip])
    return new


# ---------------------------------------------------------------------------------------------
# promote publish
# ---------------------------------------------------------------------------------------------

NO_REF = "(none)"


@dataclass(frozen=True)
class Publish:
    repo: Path
    tag: str | None
    remote: str
    release: str
    published_branch: str
    tip: str
    tag_object: str | None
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
        if self.tag is None:
            return self.remote_branch == self.tip
        return self.remote_branch == self.tip and self.remote_tag == self.tag_object


def _ls_remote(repo: Path, remote: str, refs: list[str]) -> dict[str, str]:
    """`{ref: object id}` of the exact refs `git ls-remote` lists; a peeled `^{}` line is never one."""
    done = _git(repo, ["ls-remote", remote, *refs], timeout=_PUSH_TIMEOUT)
    found: dict[str, str] = {}
    for line in _text(done).splitlines():
        oid, _, name = line.partition("\t")
        if name in refs:
            found[name] = oid.strip()
    return found


def _check_remote_branch(repo: Path, plan_remote: str, release: str, tip: str, remote_branch: str) -> None:
    held = _git(repo, ["cat-file", "-e", remote_branch], check=False)
    if held.returncode != 0:
        raise ValueError(
            f"remote {plan_remote} is at {remote_branch} which {repo} does not hold: "
            f"fetch {plan_remote} and look first"
        )
    if not _is_ancestor(repo, remote_branch, tip):
        raise ValueError(f"remote {plan_remote} is at {remote_branch} which is not an ancestor of {release}")


def _carries_docs_source(message: str) -> bool:
    paragraphs = [block for block in re.split(r"\n\s*\n", message.strip()) if block.strip()]
    if not paragraphs:
        return False
    prefix = f"{DOCS_SOURCE_TRAILER}:"
    return any(line.startswith(prefix) and line[len(prefix):].strip() for line in paragraphs[-1].splitlines())


def _check_docs_range(
    repo: Path, remote: str, release: str, tip: str, remote_branch: str | None
) -> None:
    span = f"{remote_branch}..{tip}" if remote_branch is not None else tip
    out = _text(_git(repo, ["log", "--format=%H%x00%B%x00", span, "--"]))
    fields = out.split("\x00")
    newest_offender: str | None = None
    for at in range(0, len(fields) - 1, 2):
        sha = fields[at].strip()
        if sha and not _carries_docs_source(fields[at + 1]):
            newest_offender = sha
            break
    if newest_offender is None:
        return
    points = _text(_git(repo, ["tag", "--points-at", newest_offender])).split()
    tag_name = points[0] if points else "<tag>"
    raise ValueError(
        f"{newest_offender[:12]} on {release} is a release, not a docs release, and {remote} lacks it: "
        f"publish it with its tag (promote publish --tag {tag_name} --remote {remote})"
    )


def plan_publish(repo: Path, tag: str | None, remote: str) -> Publish:
    repo = Path(repo)
    manifest = load_satellite_manifest(repo)
    release = manifest.release
    published_branch = manifest.published_branch
    if _git(repo, ["check-ref-format", f"refs/heads/{published_branch}"], check=False).returncode != 0:
        raise ValueError(f"[satellite] published_branch {published_branch!r} is not a valid branch name")
    if manifest.release_remote and remote != manifest.release_remote:
        raise ValueError(
            f"--remote {remote} is not this repository's release remote {manifest.release_remote} "
            "([satellite] release_remote in hard-assets.toml)"
        )
    remotes = _text(_git(repo, ["remote"])).split()
    if not remotes:
        raise ValueError(
            f"{repo} has no remote: the Operator adds the release remote "
            "(git remote add <name> <url>); the console never does"
        )
    if remote not in remotes:
        raise ValueError(f"{repo} has no remote {remote}: its remotes are {', '.join(remotes)}")
    remote_url = _text(_git(repo, ["remote", "get-url", remote])).strip()
    push_urls = _text(_git(repo, ["remote", "get-url", "--push", "--all", remote])).splitlines()
    if push_urls != [remote_url]:
        raise ValueError(
            f"{remote} is read at {remote_url} but pushed to {', '.join(push_urls)}: the checks would "
            "not be of the repository published to; give it one URL (git remote -v shows them)"
        )
    if _git(repo, ["rev-parse", "--verify", "--quiet", f"refs/heads/{release}"], check=False).returncode != 0:
        raise ValueError(f"the release branch {release} does not exist in {repo}")
    tip = _text(_git(repo, ["rev-parse", f"refs/heads/{release}"])).strip()

    branch_ref = f"refs/heads/{published_branch}"
    if tag is None:
        remote_branch = _ls_remote(repo, remote, [branch_ref]).get(branch_ref)
        if remote_branch is not None:
            _check_remote_branch(repo, remote, release, tip, remote_branch)
        if remote_branch != tip:
            _check_docs_range(repo, remote, release, tip, remote_branch)
        return Publish(
            repo=repo,
            tag=None,
            remote=remote,
            release=release,
            published_branch=published_branch,
            tip=tip,
            tag_object=None,
            remote_branch=remote_branch,
            remote_tag=None,
            remote_url=remote_url,
        )

    tag_ref = f"refs/tags/{tag}"
    if _git(repo, ["rev-parse", "--verify", "--quiet", tag_ref], check=False).returncode != 0:
        raise ValueError(f"the tag {tag} does not exist in {repo}")
    tag_object = _text(_git(repo, ["rev-parse", tag_ref])).strip()
    tag_commit = _text(_git(repo, ["rev-parse", f"{tag_ref}^{{commit}}"])).strip()
    if not _is_ancestor(repo, tag_commit, tip):
        raise ValueError(f"tag {tag} is not on {release}")
    found = _ls_remote(repo, remote, [branch_ref, tag_ref])
    remote_branch = found.get(branch_ref)
    remote_tag = found.get(tag_ref)
    if remote_tag is not None and remote_tag != tag_object:
        raise ValueError(f"remote {remote} already has the tag {tag} at {remote_tag}: a published tag is never moved")
    if remote_branch is not None:
        _check_remote_branch(repo, remote, release, tip, remote_branch)
    if remote_tag == tag_object and remote_branch != tip:
        raise ValueError("publish the newest release's tag")
    if remote_branch == tip and remote_tag is None and tag_commit == tip:
        raise ValueError(f"remote {remote} changed outside promote publish")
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
        remote_url=remote_url,
    )


def apply_publish(plan: Publish) -> list[tuple[str, str, str]]:
    pushed = subprocess.run(
        plan.argv(),
        cwd=plan.repo,
        stdin=subprocess.DEVNULL,
        timeout=_PUSH_TIMEOUT,
    )
    if pushed.returncode != 0:
        raise RuntimeError("nothing published (the push is atomic)")
    expected = [(f"refs/heads/{plan.published_branch}", plan.tip, plan.remote_branch)]
    if plan.tag is not None:
        expected.append((f"refs/tags/{plan.tag}", plan.tag_object, plan.remote_tag))
    refs_pushed = [ref for ref, _, _ in expected]
    try:
        done = subprocess.run(
            ["git", "ls-remote", plan.remote, *refs_pushed],
            cwd=plan.repo,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=_PUSH_TIMEOUT,
        )
        error: object = done.stderr.decode("utf-8", errors="replace").strip()
        failed = done.returncode != 0
    except (subprocess.TimeoutExpired, OSError) as exc:
        error, failed = exc, True
    if failed:
        raise RuntimeError(
            f"the push to {plan.remote} succeeded, but reading it back failed: {error}; "
            f"check it with `git ls-remote {plan.remote} {' '.join(refs_pushed)}` "
            "(a second promote publish pushes nothing once the remote holds them)"
        )
    held: dict[str, str] = {}
    for line in done.stdout.decode("utf-8", errors="replace").splitlines():
        oid, _, name = line.partition("\t")
        if name in refs_pushed:
            held[name] = oid.strip()
    changes: list[tuple[str, str, str]] = []
    for ref, want, old in expected:
        got = held.get(ref)
        if got != want:
            raise RuntimeError(
                f"the push to {plan.remote} succeeded, but {ref} reads back as "
                f"{got if got is not None else 'absent'}, not {want}"
            )
        changes.append((ref, old if old is not None else NO_REF, got))
    return changes
