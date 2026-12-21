"""The satellite manifest and `promote satellite`: the data models, the refusals, the carry plan and its commit.

`rich`-free: git and file work only. Every refusal of `plan_promotion` comes before any write.
From `apply_promotion` on, nothing reads the build and no `delta_console` module is imported:
promoting the console replaces it under the running process.
"""

import os
import re
import shutil
import subprocess
import tempfile
import tomllib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from delta_console.assets import MANIFEST_FILENAME, PUBLISH_PLAN, AssetRule, classify, parse_rules, tracked_paths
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
CLAIM_PATH = "unpublished path"
CLAIM_TAG = "tag not on the release branch"
CLAIM_HOME = "home path"
PROMOTION_COMMIT_TRAILER = "Promotion-Commit"
RELEASE_SOURCE_TRAILER = "Release-Source"
SOURCE_COMMIT_TRAILER = "Source-Commit"
PLAN_SOURCE_TRAILER = "Plan-Source"
DOCS_SOURCE_TRAILER = "Docs-Source"
DOCS_ADDED = "added"
DOCS_CHANGED = "changed"
DOCS_DELETED = "deleted"
_GIT_TIMEOUT = 60
_PUSH_TIMEOUT = 300
RECORDS_DIR = ".ai/reports/builds"

_MODE_FILE = 0o100644
_MODE_EXEC = 0o100755
_MODE_LINK = 0o120000
_FINDINGS_SHOWN = 8
_SYNTHESIS_RE = re.compile(r"plan: (\S+)")
_PLAN_PREFIX = "plan: "


# ---- the data models ----------------------------------------------------------------------------


@dataclass
class SatelliteManifest:
    rules: tuple[AssetRule, ...]
    threshold: str
    branch: str = _DEFAULT_BRANCH
    release: str = _DEFAULT_RELEASE
    claims: tuple[str, ...] = _DEFAULT_CLAIMS
    published_branch: str = ""
    name: str = ""
    license: str = ""
    release_remote: str = ""

    def __post_init__(self) -> None:
        if not self.published_branch:
            self.published_branch = self.release
        if self.claims is None:
            self.claims = _DEFAULT_CLAIMS
        self.claims = tuple(str(claim) for claim in self.claims)
        self.rules = tuple(self.rules)


@dataclass(frozen=True)
class CarryFile:
    path: str
    data: bytes
    mode: int  # 0o100644, 0o100755, or 0o120000 for a link (the data is the link's target text)


@dataclass
class BuildRecords:
    build: str
    repo: Path
    directory: str
    added: tuple[CarryFile, ...]
    unchanged: tuple[str, ...]

    def summary(self) -> str:
        if not self.added and not self.unchanged:
            return "none"
        text = f"{len(self.added)} file(s) under {self.directory}"
        if self.unchanged:
            text += f", {len(self.unchanged)} already there"
        return text


@dataclass
class SatellitePromotion:
    build: str
    repo: Path
    build_dir: Path
    manifest: SatelliteManifest
    build_head: str
    close_packet: str
    planned_from: tuple[tuple[str, str | None], ...]
    plan_source: str | None
    plan_source_why: str
    gates: tuple[tuple[str, str], ...]
    untracked: tuple[str, ...]
    records: BuildRecords | None
    added: tuple[CarryFile, ...]
    replaced: tuple[CarryFile, ...]
    deleted: tuple[str, ...]
    unchanged: tuple[str, ...]

    def triage(self) -> list[str]:
        lines = [(path, f"delete  {path}") for path in self.deleted]
        lines += [(file.path, f"replace {file.path}") for file in self.replaced]
        return [line for _, line in sorted(lines, key=lambda item: item[0])]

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
            self.records.summary() if self.records is not None else None,
        )


@dataclass
class RecordsCommit:
    records: BuildRecords
    branch: str
    close_packet: str


# ---- the manifest -------------------------------------------------------------------------------


def build_owned(rule: AssetRule | None) -> bool:
    return rule is not None and rule.promote == "drop"


def _non_blank(table: dict, key: str, default: str | None = None) -> str | None:
    if key not in table:
        return default
    value = table[key]
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"[{SATELLITE_TABLE}] {key} must be a non-blank string")
    return value


def _claims(table: dict) -> tuple[str, ...]:
    if "claims" not in table:
        return _DEFAULT_CLAIMS
    value = table["claims"]
    if not isinstance(value, list) or not value:
        raise ValueError(f"[{SATELLITE_TABLE}] claims must be a non-empty list of paths")
    for claim in value:
        if not isinstance(claim, str) or not claim.strip():
            raise ValueError(f"[{SATELLITE_TABLE}] claims must hold only non-blank strings")
        if claim.startswith("/") or ".." in claim.split("/"):
            raise ValueError(
                f"[{SATELLITE_TABLE}] claims must be paths inside the repository: {claim!r}"
            )
    return tuple(value)


def _check_profile(rules: Sequence[AssetRule]) -> None:
    for rule in rules:
        label = f"rule {rule.index}"
        if rule.publish is None:
            raise ValueError(f"{label}: a satellite rule must state publish")
        if rule.publish is not True and rule.publish is not False and rule.publish != PUBLISH_PLAN:
            raise ValueError(f'{label}: publish must be true, false or "plan"')
        owned_by_build = rule.promote == "drop" and rule.source == "build"
        owned_by_repo = rule.promote == "carry" and rule.source == "parent"
        if not (owned_by_build or owned_by_repo):
            raise ValueError(
                f'{label}: a satellite rule is build-owned (promote = "drop", source = "build") or '
                f'repository-owned (promote = "carry", source = "parent"), not promote = '
                f'"{rule.promote}", source = "{rule.source}"'
            )


def parse_satellite_manifest(text: str) -> SatelliteManifest:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"{MANIFEST_FILENAME} is not valid TOML: {exc}") from exc
    unknown = sorted(set(data) - {"rule", SATELLITE_TABLE})
    if unknown:
        raise ValueError(f"{MANIFEST_FILENAME}: unknown top-level key(s) {', '.join(map(repr, unknown))}")
    table = data.get(SATELLITE_TABLE)
    if not isinstance(table, dict):
        raise ValueError("not a satellite's manifest: no [satellite] table")
    unknown = sorted(set(table) - _SATELLITE_KEYS)
    if unknown:
        raise ValueError(f"[{SATELLITE_TABLE}] unknown key(s) {', '.join(map(repr, unknown))}")
    threshold = table.get("threshold")
    if not isinstance(threshold, str) or not threshold.strip():
        raise ValueError(f"[{SATELLITE_TABLE}] threshold must be a non-blank string")
    branch = _non_blank(table, "branch", _DEFAULT_BRANCH)
    release = _non_blank(table, "release", _DEFAULT_RELEASE)
    if branch == release:
        raise ValueError(f"[{SATELLITE_TABLE}] branch and release must differ, both are {branch!r}")
    claims = _claims(table)
    published_branch = _non_blank(table, "published_branch", "")
    name = _non_blank(table, "name", "")
    license_ = _non_blank(table, "license", "")
    release_remote = _non_blank(table, "release_remote", "")
    raw_rules = data.get("rule", [])
    if not isinstance(raw_rules, list):
        raise ValueError(f"{MANIFEST_FILENAME}: `rule` must be an array of tables ([[rule]])")
    rules = parse_rules(raw_rules)
    _check_profile(rules)
    return SatelliteManifest(
        rules=tuple(rules),
        threshold=threshold,
        branch=branch,
        release=release,
        claims=claims,
        published_branch=published_branch,
        name=name,
        license=license_,
        release_remote=release_remote,
    )


def load_satellite_manifest(repo: Path) -> SatelliteManifest:
    path = Path(repo) / MANIFEST_FILENAME
    if not path.is_file():
        raise FileNotFoundError(f"no {MANIFEST_FILENAME} in {repo}")
    return parse_satellite_manifest(path.read_text(encoding="utf-8"))


def manifest_at(repo: Path, commit: str) -> SatelliteManifest:
    result = subprocess.run(
        ["git", "show", f"{commit}:{MANIFEST_FILENAME}"],
        cwd=repo,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT,
    )
    if result.returncode != 0:
        raise FileNotFoundError(f"no {MANIFEST_FILENAME} at {commit} in {repo}")
    return parse_satellite_manifest(result.stdout)


# ---- git ----------------------------------------------------------------------------------------


def _run(
    cwd: Path, args: Sequence[str], *, input: str | None = None, timeout: int = _GIT_TIMEOUT
) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        input=input,
        stdin=subprocess.DEVNULL if input is None else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="surrogateescape",
        timeout=timeout,
    )


def _git(cwd: Path, *args: str) -> str:
    result = _run(cwd, args)
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed in {cwd}: {result.stderr.strip()}")
    return result.stdout


def _git_bytes(cwd: Path, *args: str) -> bytes:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=_GIT_TIMEOUT,
    )
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git {' '.join(args)} failed in {cwd}: {stderr}")
    return result.stdout


def _is_ancestor(repo: Path, commit: str, descendant: str) -> bool:
    return _run(repo, ["merge-base", "--is-ancestor", commit, descendant]).returncode == 0


# ---- the plan commits ---------------------------------------------------------------------------


def plan_source(
    planned_from: Sequence[tuple[str, str | None]],
    hand_edits: Sequence[tuple[str, str | None]] = (),
    is_ancestor: Callable[[str, str], bool] | None = None,
) -> tuple[str | None, str]:
    if not planned_from:
        return None, "the build has no plan: commit"
    missing = [stem for stem, commit in planned_from if commit is None]
    if missing:
        return None, f"{', '.join(missing)} records no Source-Commit"
    recorded = {commit for _, commit in planned_from}
    if len(recorded) > 1:
        details = ", ".join(f"{stem} {commit[:12]}" for stem, commit in planned_from)
        return None, f"the plan commits read different commits ({details})"
    current = next(iter(recorded))
    descends = is_ancestor if is_ancestor is not None else (lambda older, newer: True)
    for edit, commit in hand_edits:
        if commit is None:
            continue
        if not descends(current, commit):
            return None, (
                f"the hand-edit {edit} records Source-Commit: {commit[:12]}, "
                f"which does not descend from {current[:12]}"
            )
        current = commit
    return current, ""


def _plan_commits(
    build_dir: Path,
) -> tuple[list[tuple[str, str | None]], list[tuple[str, str | None]]]:
    """The build's own log, oldest first: its `plan: <stem>` commits and its other `plan: ` commits."""
    stdout = _git(
        build_dir,
        "log",
        "--reverse",
        f"--format=%x1e%H%x1f%s%x1f%(trailers:key={SOURCE_COMMIT_TRAILER},valueonly)",
        "HEAD",
    )
    synthesis: list[tuple[str, str | None]] = []
    hand_edits: list[tuple[str, str | None]] = []
    for record in stdout.split("\x1e"):
        parts = record.split("\x1f")
        if len(parts) < 3:
            continue
        commit, subject = parts[0].strip(), parts[1]
        recorded = next((line.strip() for line in parts[2].splitlines() if line.strip()), None)
        match = _SYNTHESIS_RE.fullmatch(subject)
        if match:
            synthesis.append((match.group(1), recorded))
        elif subject.startswith(_PLAN_PREFIX):
            hand_edits.append((commit[:12], recorded))
    return synthesis, hand_edits


def read_plan_source(repo: Path, build_dir: Path) -> tuple[str | None, str]:
    synthesis, hand_edits = _plan_commits(build_dir)
    for identifier, commit in [*synthesis, *hand_edits]:
        if commit is not None and not _is_ancestor(repo, commit, "HEAD"):
            raise ValueError(
                f"the plan commit {identifier} records Source-Commit: {commit}, "
                f"which is not an ancestor of {repo}'s HEAD"
            )
    return plan_source(synthesis, hand_edits, lambda older, newer: _is_ancestor(repo, older, newer))


# ---- refusal 1, 2, 3 ----------------------------------------------------------------------------


def build_dir_of(framework_root: Path, build: str) -> Path:
    if build in ("", ".", "..") or "/" in build:
        raise ValueError(f"a build is named by a directory directly under data/, not {build!r}")
    path = Path(framework_root) / "data" / build
    if not path.is_dir():
        raise ValueError(f"no build {build} under {framework_root}/data/")
    return path


def _refuse_other_source(build: str, build_dir: Path, repo: Path) -> None:
    recorded = satellite_root(build_dir)
    if recorded is None:
        raise ValueError(f"{build} is not a satellite build: it records no source")
    if Path(recorded).resolve() != Path(repo).resolve():
        raise ValueError(f"{build} was built from {recorded}")


# ---- refusal 4, 5, 6, 7 -------------------------------------------------------------------------


def _check_branch(repo: Path, manifest: SatelliteManifest) -> None:
    result = _run(repo, ["symbolic-ref", "--short", "HEAD"])
    current = result.stdout.strip() if result.returncode == 0 else "(detached HEAD)"
    if current != manifest.branch:
        raise ValueError(f"{repo} is on {current}, not its working branch {manifest.branch}")


def _status_entries(repo: Path) -> list[tuple[str, str]]:
    out = _git(repo, "status", "--porcelain", "-z", "--untracked-files=all")
    records = out.split("\0")
    entries: list[tuple[str, str]] = []
    index = 0
    while index < len(records):
        record = records[index]
        index += 1
        if len(record) < 4:
            continue
        code, path = record[:2], record[3:]
        if code[0] in "RC" or code[1] in "RC":
            index += 1  # a rename or copy's origin follows as its own record
        entries.append((code, path))
    return entries


def _check_clean(repo: Path, manifest: SatelliteManifest) -> list[str]:
    entries = _status_entries(repo)
    tracked = [f"{code} {path}" for code, path in entries if code != "??"]
    if tracked:
        raise ValueError(f"{repo} is not clean: {', '.join(tracked)}")
    untracked = sorted(path for code, path in entries if code == "??")
    verdicts = classify(untracked, list(manifest.rules))
    owned = [path for path in untracked if build_owned(verdicts[path])]
    if owned:
        raise ValueError(f"{repo} is not clean: untracked under build-owned paths: {', '.join(owned)}")
    unclassified = [path for path in untracked if verdicts[path] is None]
    if unclassified:
        raise ValueError(
            f"{repo} is not clean: untracked, and no rule of {MANIFEST_FILENAME} classifies: "
            f"{', '.join(unclassified)}"
        )
    return untracked


def _close_packet(repo: Path, build: str) -> str:
    out = _git(
        repo,
        "log",
        f"--format=%x1e%H%x1f%(trailers:key={CLOSE_PACKET_TRAILER},valueonly)"
        f"%x1f%(trailers:key={SUPERSEDED_BY_TRAILER},valueonly)",
        "HEAD",
    )
    for record in out.split("\x1e"):
        parts = record.split("\x1f")
        if len(parts) < 3:
            continue
        if build not in [line.strip() for line in parts[1].splitlines()]:
            continue
        superseded = next((line.strip() for line in parts[2].splitlines() if line.strip()), None)
        if superseded is not None:
            raise ValueError(f"the close packet of {build} is superseded by {superseded}")
        return parts[0].strip()
    raise ValueError(f"no {CLOSE_PACKET_TRAILER}: {build} commit on {repo}'s working branch")


def _read_build_file(build_dir: Path, path: str) -> CarryFile:
    file = Path(build_dir) / path
    if file.is_symlink():
        return CarryFile(path, os.fsencode(os.readlink(file)), _MODE_LINK)
    mode = _MODE_EXEC if file.stat().st_mode & 0o100 else _MODE_FILE
    return CarryFile(path, file.read_bytes(), mode)


def _same(repo_file: Path, incoming: CarryFile) -> bool:
    if repo_file.is_symlink():
        return incoming.mode == _MODE_LINK and os.fsencode(os.readlink(repo_file)) == incoming.data
    if incoming.mode == _MODE_LINK or not repo_file.is_file():
        return False
    executable = bool(repo_file.stat().st_mode & 0o100)
    if executable != (incoming.mode == _MODE_EXEC):
        return False
    return repo_file.read_bytes() == incoming.data


def plan_carry_into(
    build: str,
    repo: Path,
    build_dir: Path,
    manifest: SatelliteManifest,
    build_paths: Sequence[str],
    read: Callable[[str], CarryFile],
) -> SatellitePromotion:
    repo = Path(repo)
    build_dir = Path(build_dir)
    rules = list(manifest.rules)
    # Refusal 4: the branch, then the cleanliness.
    _check_branch(repo, manifest)
    untracked = _check_clean(repo, manifest)
    # Refusal 5: the close packet.
    close_packet = _close_packet(repo, build)
    # Refusal 6: the build's tracked files are committed.
    dirty = _git(build_dir, "status", "--porcelain", "--untracked-files=no").strip()
    if dirty:
        raise ValueError(f"{build} has uncommitted tracked changes: {', '.join(dirty.splitlines())}")
    # Refusal 7: every path of both trees is classified, the build's run state excluded first.
    from_build = sorted(path for path in set(build_paths) if not is_build_run_state(path))
    from_repo = sorted(path for path in tracked_paths(repo) if not is_build_run_state(path))
    verdicts = classify(sorted(set(from_build) | set(from_repo)), rules)
    loose = [f"{path} (repository)" for path in from_repo if verdicts[path] is None]
    loose += [f"{path} (build)" for path in from_build if verdicts[path] is None]
    if loose:
        raise ValueError(f"no rule of {MANIFEST_FILENAME} classifies: {', '.join(loose)}")

    in_repo = set(from_repo)
    in_build = set(from_build)
    added: list[CarryFile] = []
    replaced: list[CarryFile] = []
    unchanged: list[str] = []
    deleted: list[str] = []
    for path in sorted(in_repo | in_build):
        if not build_owned(verdicts[path]):
            continue  # a repository-owned path is never written or deleted
        if path not in in_build:
            deleted.append(path)
            continue
        incoming = read(path)
        if path not in in_repo:
            added.append(incoming)
        elif _same(repo / path, incoming):
            unchanged.append(path)
        else:
            replaced.append(incoming)
    return SatellitePromotion(
        build=build,
        repo=repo,
        build_dir=build_dir,
        manifest=manifest,
        build_head=_git(build_dir, "rev-parse", "HEAD").strip(),
        close_packet=close_packet,
        planned_from=(),
        plan_source=None,
        plan_source_why="",
        gates=(),
        untracked=tuple(untracked),
        records=None,
        added=tuple(added),
        replaced=tuple(replaced),
        deleted=tuple(deleted),
        unchanged=tuple(unchanged),
    )


# ---- the build's records ------------------------------------------------------------------------


def _committed_records(build_dir: Path) -> list[tuple[str, str]]:
    """`(name, blob id)` of each regular blob at `.ai/milestones/<name>.md` and `.ai/RETROSPECTIVE.md`."""
    out = _git_bytes(
        build_dir, "ls-tree", "-r", "-z", "HEAD", "--", ".ai/milestones", ".ai/RETROSPECTIVE.md"
    ).decode("utf-8", errors="surrogateescape")
    found: list[tuple[str, str]] = []
    for entry in out.split("\0"):
        meta, _, path = entry.partition("\t")
        fields = meta.split()
        if len(fields) != 3 or fields[1] != "blob" or fields[0] not in ("100644", "100755"):
            continue
        if path == ".ai/RETROSPECTIVE.md":
            found.append(("RETROSPECTIVE.md", fields[2]))
        elif path.startswith(".ai/milestones/"):
            name = path[len(".ai/milestones/") :]
            if "/" not in name and name.endswith(".md"):
                found.append((name, fields[2]))
    return sorted(found)


def plan_records(
    build: str, repo: Path, build_dir: Path, manifest: SatelliteManifest
) -> BuildRecords:
    repo = Path(repo)
    directory = f"{RECORDS_DIR}/{build}"
    tracked = set(tracked_paths(repo))
    rules = list(manifest.rules)
    added: list[CarryFile] = []
    unchanged: list[str] = []
    records = [(f"{directory}/{name}", blob) for name, blob in _committed_records(Path(build_dir))]
    first_rules = classify([path for path, _ in records], rules)
    published = [
        path
        for path, _ in records
        if (rule := first_rules[path]) is None
        or not (rule.promote == "carry" and rule.source == "parent" and rule.publish is False)
    ]
    if published:
        raise ValueError(
            f"the records of {build} would not stay private: the first rule of "
            f'{MANIFEST_FILENAME} for {", ".join(published)} is not promote = "carry", '
            'source = "parent", publish = false'
        )
    differ: list[str] = []
    for path, blob in records:
        data = _git_bytes(Path(build_dir), "cat-file", "blob", blob)
        target = repo / path
        if os.path.lexists(target):
            if target.is_symlink() or not target.is_file() or target.read_bytes() != data:
                differ.append(path)
                continue
            if path in tracked:
                unchanged.append(path)
                continue
        added.append(CarryFile(path, data, _MODE_FILE))
    if differ:
        raise ValueError(
            f"{repo} already holds other bytes at {', '.join(differ)}: a build's records are "
            "never rewritten"
        )
    return BuildRecords(
        build=build,
        repo=repo,
        directory=directory,
        added=tuple(added),
        unchanged=tuple(unchanged),
    )


# ---- the promotion plan -------------------------------------------------------------------------


def _gate_reports(repo: Path, planned_from: Sequence[tuple[str, str | None]], build: str) -> tuple[tuple[str, str], ...]:
    reports = Path(repo) / ".ai" / "reports"
    gates: list[tuple[str, str]] = []
    for name in sorted({f"GATE_{stem}_{build}.md" for stem, _ in planned_from}):
        report = reports / name
        if not report.is_file():
            continue
        text = report.read_text(encoding="utf-8", errors="replace")
        result = gate_result(text)
        if result == "FAIL":
            reason = accepted_fail(text)
            if reason is not None:
                result = f"FAIL (accepted by the Operator: {reason})"
        gates.append((name, result))
    return tuple(gates)


def _layout_check(repo: Path, build: str, build_dir: Path, source: str | None) -> None:
    commit = source if source is not None else _git(repo, "rev-parse", "HEAD").strip()
    layout = read_layout(read_contracts(repo, commit))
    tracked = tracked_files(build_dir)
    findings = coverage_violations(layout, tracked) + boundary_violations(build_dir, layout, tracked)
    if not findings:
        return
    shown = "; ".join(findings[:_FINDINGS_SHOWN])
    if len(findings) > _FINDINGS_SHOWN:
        shown += f"; … {len(findings) - _FINDINGS_SHOWN} more"
    raise ValueError(
        f"the layout check fails for {build} against the directives at {commit[:12]} "
        f"({len(findings)} finding(s)): {shown}"
    )


def plan_promotion(framework_root: Path, build: str, repo: Path) -> SatellitePromotion:
    repo = Path(repo)
    build_dir = build_dir_of(framework_root, build)  # refusal 1
    _refuse_other_source(build, build_dir, repo)  # refusal 2
    manifest = load_satellite_manifest(repo)  # refusal 3
    build_paths = [path for path in tracked_paths(build_dir) if not is_build_run_state(path)]
    plan = plan_carry_into(  # refusals 4-7
        build, repo, build_dir, manifest, build_paths, lambda path: _read_build_file(build_dir, path)
    )
    source, why = read_plan_source(repo, build_dir)  # refusal 8
    _layout_check(repo, build, build_dir, source)  # refusal 9
    if (build_dir / ".ai" / "carried").exists():  # refusal 10
        changed = carried_changes(build_dir)
        if changed:
            raise ValueError(f"carried path(s) changed in {build} since its seed: {', '.join(changed)}")
    synthesis, _ = _plan_commits(build_dir)
    plan.planned_from = tuple(synthesis)
    plan.plan_source = source
    plan.plan_source_why = why
    plan.gates = _gate_reports(repo, synthesis, build)
    records = plan_records(build, repo, build_dir, manifest)
    plan.records = records
    record_paths = {file.path for file in records.added} | set(records.unchanged)
    plan.untracked = tuple(path for path in plan.untracked if path not in record_paths)
    return plan


# ---- applying -----------------------------------------------------------------------------------


def promotion_message(
    build: str,
    build_head: str,
    planned_from: Sequence[tuple[str, str | None]],
    gates: Sequence[tuple[str, str]],
    close_packet: str,
    threshold: str,
    summary: str,
    source: str | None,
    records: str | None = None,
) -> str:
    planned = (
        ", ".join(f"{stem} {commit or 'not recorded'}" for stem, commit in planned_from)
        if planned_from
        else "not recorded"
    )
    gated = "; ".join(f"{name} {result}" for name, result in gates) if gates else "none recorded"
    lines = [
        f"promote: {build}'s build-owned paths",
        "",
        f"Build: {build}, HEAD {build_head}.",
        f"Planned from: {planned}.",
        f"Gates: {gated}.",
        f"Close packet: {close_packet}.",
        f"Threshold: {threshold}.",
        f"Carried: {summary}.",
    ]
    if records is not None:
        lines.append(f"Records: {records}.")
    lines.append("")
    if source:
        lines.append(f"{PLAN_SOURCE_TRAILER}: {source}")
    lines.append(f"{PROMOTED_BUILD_TRAILER}: {build}")
    return "\n".join(lines) + "\n"


def _remove_empty_parents(repo: Path, path: Path) -> None:
    parent = path.parent
    while parent != repo and repo in parent.parents:
        try:
            parent.rmdir()
        except OSError:
            return
        parent = parent.parent


def _write_file(repo: Path, file: CarryFile) -> None:
    target = repo / file.path
    target.parent.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(target):
        target.unlink()
    if file.mode == _MODE_LINK:
        os.symlink(os.fsdecode(file.data), target)
        return
    target.write_bytes(file.data)
    target.chmod(0o755 if file.mode == _MODE_EXEC else 0o644)


def write_carry(plan: SatellitePromotion) -> list[str]:
    repo = Path(plan.repo)
    touched: list[str] = []
    for path in plan.deleted:
        target = repo / path
        if os.path.lexists(target):
            target.unlink()
        _remove_empty_parents(repo, target)
        touched.append(path)
    for file in (*plan.added, *plan.replaced):
        _write_file(repo, file)
        touched.append(file.path)
    if plan.records is not None:
        for file in plan.records.added:
            _write_file(repo, CarryFile(file.path, file.data, _MODE_FILE))
            touched.append(file.path)
    return touched


def _commit_sha(repo: Path) -> str:
    return _git(repo, "rev-parse", "HEAD").strip()


def apply_promotion(plan: SatellitePromotion) -> str:
    # From here on nothing reads the build and nothing imports a `delta_console` module.
    repo = Path(plan.repo)
    message = plan.message()
    touched = write_carry(plan)
    if touched:
        pathspecs = "\0".join(f":(literal){path}" for path in touched)
        result = subprocess.run(
            ["git", "add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul"],
            cwd=repo,
            input=pathspecs,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="surrogateescape",
            timeout=_GIT_TIMEOUT,
        )
        if result.returncode != 0:
            raise RuntimeError(f"git add failed in {repo}: {result.stderr.strip()}")
    result = subprocess.run(
        ["git", "commit", "--allow-empty", "-F", "-"],
        cwd=repo,
        input=message,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="surrogateescape",
        timeout=_GIT_TIMEOUT,
    )
    if result.returncode != 0:
        raise RuntimeError(f"git commit failed in {repo}: {(result.stderr or result.stdout).strip()}")
    return _commit_sha(repo)


# ---- promote records ----------------------------------------------------------------------------


def plan_records_commit(framework_root: Path, build: str, repo: Path) -> RecordsCommit:
    repo = Path(repo)
    build_dir = build_dir_of(framework_root, build)  # refusal 1
    _refuse_other_source(build, build_dir, repo)  # refusal 2
    manifest = load_satellite_manifest(repo)  # refusal 3
    _check_branch(repo, manifest)  # refusal 4, the branch alone
    close_packet = _close_packet(repo, build)  # refusal 5
    records = plan_records(build, repo, build_dir, manifest)
    if not records.added:
        if records.unchanged:
            raise ValueError(
                f"nothing to add: {repo} already holds the records of {build} under {records.directory}"
            )
        raise ValueError(f"nothing to add: {build} has no committed milestones or retrospective")
    return RecordsCommit(records, manifest.branch, close_packet)


def apply_records(plan: RecordsCommit) -> str:
    repo = Path(plan.records.repo)
    paths = []
    for file in plan.records.added:
        _write_file(repo, CarryFile(file.path, file.data, _MODE_FILE))
        paths.append(file.path)
    pathspecs = [f":(literal){path}" for path in paths]
    result = _run(repo, ["add", "--", *pathspecs])
    if result.returncode != 0:
        raise RuntimeError(f"git add failed in {repo}: {result.stderr.strip()}")
    result = _run(
        repo,
        ["commit", "-F", "-", "--", *pathspecs],
        input=f"Add the milestones and retrospective of {plan.records.build}\n",
    )
    if result.returncode != 0:
        raise RuntimeError(f"git commit failed in {repo}: {(result.stderr or result.stdout).strip()}")
    return _commit_sha(repo)


# ---- promote release: the models ----------------------------------------------------------------

_ZEROS = "0" * 40
_HOME_TAIL = r"[^\s`)'\"<>]*"
_BACKTICK_RE = re.compile(r"`([^`]*)`")
_LINK_RE = re.compile(r"\]\(\s*<?([^\s)>]*)")
_REFDEF_RE = re.compile(r"^\s{0,3}\[[^\]]+\]:\s*<?([^\s>]+)")

Entry = tuple[str, str, str, str]  # (mode, type, blob/commit id, path), as `git ls-tree` gives it


@dataclass(frozen=True)
class Claim:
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
    entries: list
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
        text = (
            f"release: {self.tag}\n"
            f"\n"
            f"The promotion of {self.build}, released from {self.commit[:12]}.\n"
            f"\n"
            f"{PROMOTION_COMMIT_TRAILER}: {self.promotion}\n"
            f"{RELEASE_SOURCE_TRAILER}: {self.commit}"
        )
        if self.plan_source:
            text += f"\n{PLAN_SOURCE_TRAILER}: {self.plan_source}"
        return text + "\n"


@dataclass(frozen=True)
class DocsChange:
    path: str
    kind: str
    added: int | None = None
    removed: int | None = None

    def render(self) -> str:
        if self.added is not None:
            return f"{self.kind} {self.path} (+{self.added} -{self.removed})"
        return f"{self.kind} {self.path} (binary)"


@dataclass
class DocsRelease:
    repo: Path
    branch: str
    release: str
    commit: str
    tip: str
    entries: list
    changes: list[DocsChange]
    held: list[str] = field(default_factory=list)
    claims_unread: list[str] = field(default_factory=list)

    def message(self) -> str:
        return (
            f"release: the docs of {self.commit[:12]}\n"
            f"\n"
            f"The docs paths of {self.commit[:12]} on {self.tip[:12]}; no tag.\n"
            f"\n"
            f"{DOCS_SOURCE_TRAILER}: {self.commit}\n"
        )


# ---- the claims list ----------------------------------------------------------------------------


def _normalize_target(raw: str) -> str:
    if "://" in raw or raw.startswith("mailto:"):
        return ""
    raw = raw.split("#", 1)[0]
    while raw.startswith("./"):
        raw = raw[2:]
    return raw.rstrip("/")


def claim_tokens(line: str) -> list[str]:
    """The path-like words of one line: backtick-span words and link targets, in order, each once."""
    return [token for _, token in _claim_tokens_at(line)]


def _claim_tokens_at(line: str) -> list[tuple[int, str]]:
    """`(position, token)` of each of `claim_tokens(line)`, the position its first occurrence's."""
    found: list[tuple[int, str]] = []
    for match in _BACKTICK_RE.finditer(line):
        offset = match.start(1)
        for word in re.finditer(r"\S+", match.group(1)):
            found.append((offset + word.start(), word.group(0)))
    for match in _LINK_RE.finditer(line):
        found.append((match.start(1), match.group(1)))
    definition = _REFDEF_RE.match(line)
    if definition:
        found.append((definition.start(1), definition.group(1)))
    tokens: list[tuple[int, str]] = []
    for position, raw in sorted(found, key=lambda item: item[0]):
        token = _normalize_target(raw)
        if token and token not in (seen for _, seen in tokens):
            tokens.append((position, token))
    return tokens


def _home_tokens_at(line: str) -> list[tuple[int, str]]:
    """`(position, token)` of each path under the real home in the line, each once."""
    home = str(Path.home())
    if home in ("", "/"):
        return []
    pattern = re.escape(home) + r"(?![\w.\-])" + _HOME_TAIL
    tokens: list[tuple[int, str]] = []
    for match in re.finditer(pattern, line):
        token = match.group(0).rstrip(".,;:")
        if token and token not in (seen for _, seen in tokens):
            tokens.append((match.start(), token))
    return tokens


def _tag_names(repo: Path) -> set[str]:
    out = _git(repo, "for-each-ref", "--format=%(refname:strip=2)", "refs/tags")
    return {name for name in out.split("\n") if name}


def _tag_listed(repo: Path, name: str, tip: str | None) -> bool:
    result = _run(repo, ["rev-list", "-n", "1", f"refs/tags/{name}"])
    commit = result.stdout.strip()
    if result.returncode != 0 or not commit:
        return False
    return tip is None or not _is_ancestor(repo, commit, tip)


def _claims_in(
    repo: Path,
    file: str,
    text: str,
    tracked: set[str],
    published: set[str],
    tags: set[str],
    tip: str | None,
    own_tag: str | None,
    tag_cache: dict[str, bool],
) -> list[Claim]:
    claims: list[Claim] = []
    for number, line in enumerate(text.splitlines(), start=1):
        found: list[tuple[int, str, str]] = []
        for position, token in _claim_tokens_at(line):
            if token in tracked:
                if token not in published:
                    found.append((position, token, CLAIM_PATH))
            else:
                prefix = token + "/"
                if any(path.startswith(prefix) for path in tracked) and not any(
                    path.startswith(prefix) for path in published
                ):
                    found.append((position, token, CLAIM_PATH))
            if token in tags and token != own_tag:
                if token not in tag_cache:
                    tag_cache[token] = _tag_listed(repo, token, tip)
                if tag_cache[token]:
                    found.append((position, token, CLAIM_TAG))
        found.extend((position, token, CLAIM_HOME) for position, token in _home_tokens_at(line))
        for _, token, kind in sorted(found, key=lambda item: item[0]):
            claims.append(Claim(file, number, token, kind))
    return claims


def _explicit_claims(repo: Path, commit: str) -> bool:
    """Whether `commit`'s manifest names `claims` itself, rather than taking the default."""
    result = _run(repo, ["show", f"{commit}:{MANIFEST_FILENAME}"])
    try:
        table = tomllib.loads(result.stdout).get(SATELLITE_TABLE, {})
    except tomllib.TOMLDecodeError:
        return False
    return isinstance(table, dict) and "claims" in table


def _read_blob(repo: Path, sha: str) -> str:
    return _git_bytes(repo, "cat-file", "blob", sha).decode("utf-8", errors="replace")


def _list_claims(
    repo: Path,
    manifest: SatelliteManifest,
    commit: str,
    entries: Sequence[Entry],
    tip: str | None,
    own_tag: str | None,
    explicit: bool,
) -> tuple[list[Claim], list[str]]:
    """The claims of each claims file, read from the blob the release publishes, never the working tree."""
    by_path = {entry[3]: entry for entry in entries}
    published = set(by_path)
    tracked = {entry[3] for entry in _ls_tree(repo, commit)}
    tags = _tag_names(repo)
    cache: dict[str, bool] = {}
    claims: list[Claim] = []
    unread: list[str] = []
    for file in manifest.claims:
        entry = by_path.get(file)
        if entry is None or entry[1] != "blob":
            if not explicit:
                unread.append(f"{file}: not in the published tree of {commit[:12]}; no claims read")
            continue
        text = _read_blob(repo, entry[2])
        claims += _claims_in(repo, file, text, tracked, published, tags, tip, own_tag, cache)
    return claims, unread


# ---- promote release: git readers ---------------------------------------------------------------


def _ls_tree(repo: Path, commit: str) -> list[Entry]:
    out = _git_bytes(repo, "-c", "core.quotepath=off", "ls-tree", "-r", "-z", "--full-tree", commit)
    entries: list[Entry] = []
    for record in out.decode("utf-8", errors="surrogateescape").split("\0"):
        meta, _, path = record.partition("\t")
        fields = meta.split()
        if len(fields) == 3 and path:
            entries.append((fields[0], fields[1], fields[2], path))
    return sorted(entries, key=lambda entry: entry[3])


def _resolve(repo: Path, rev: str) -> str | None:
    if rev.startswith("-"):
        return None
    result = _run(repo, ["rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"])
    sha = result.stdout.strip()
    return sha if result.returncode == 0 and sha else None


def _trailer_log(
    repo: Path, rev: str, *keys: str, first_parent: bool = False, limit: int | None = None
) -> list[tuple[str, dict[str, str]]]:
    """`(commit, {key: first value})` along `rev`, each key read as a git trailer, never from a subject."""
    fmt = "%x1e%H" + "".join(f"%x1f%(trailers:key={key},valueonly)" for key in keys)
    args = ["log", f"--format={fmt}"]
    if first_parent:
        args.append("--first-parent")
    if limit is not None:
        args.append(f"--max-count={limit}")
    out = _git(repo, *args, rev, "--")
    rows: list[tuple[str, dict[str, str]]] = []
    for record in out.split("\x1e"):
        parts = record.split("\x1f")
        if not parts[0].strip():
            continue
        values: dict[str, str] = {}
        for key, part in zip(keys, parts[1:]):
            first = next((line.strip() for line in part.splitlines() if line.strip()), "")
            if first:
                values[key] = first
        rows.append((parts[0].strip(), values))
    return rows


def _release_tip(repo: Path, release: str) -> str | None:
    result = _run(repo, ["rev-parse", "--verify", "--quiet", f"refs/heads/{release}^{{commit}}"])
    sha = result.stdout.strip()
    return sha if result.returncode == 0 and sha else None


def _refuse_checked_out(repo: Path, release: str) -> None:
    out = _git(repo, "worktree", "list", "--porcelain")
    if f"branch refs/heads/{release}" in out.splitlines():
        raise ValueError(f"{repo} has {release} checked out")


def _refuse_tag(repo: Path, tag: str) -> None:
    if tag.startswith("-") or _run(repo, ["check-ref-format", f"refs/tags/{tag}"]).returncode != 0:
        raise ValueError(f"{tag!r} is not a valid tag name")
    if _run(repo, ["rev-parse", "--verify", "--quiet", f"refs/tags/{tag}"]).returncode == 0:
        raise ValueError(f"the tag {tag} already exists")


def _commit_on_branch(repo: Path, branch: str, commit: str | None) -> str:
    tip = _resolve(repo, f"refs/heads/{branch}")
    if commit is None:
        if tip is None:
            raise ValueError(f"{repo} has no working branch {branch}")
        return tip
    sha = _resolve(repo, commit)
    if sha is None:
        raise ValueError(f"{commit} is not a commit of {repo}")
    if tip is None or not _is_ancestor(repo, sha, tip):
        raise ValueError(f"{commit} is not on the working branch {branch}")
    return sha


def _check_moves_forward(repo: Path, release: str, tip: str, commit: str) -> None:
    sources = _trailer_log(
        repo, tip, RELEASE_SOURCE_TRAILER, DOCS_SOURCE_TRAILER, limit=1
    )[0][1]
    source = sources.get(RELEASE_SOURCE_TRAILER) or sources.get(DOCS_SOURCE_TRAILER)
    if source is None:
        raise ValueError(
            f"{release}'s tip {tip[:12]} carries no {RELEASE_SOURCE_TRAILER} or "
            f"{DOCS_SOURCE_TRAILER}: it was not made by promote release"
        )
    if _resolve(repo, source) is None or not _is_ancestor(repo, source, commit):
        raise ValueError(
            f"{release}'s tip {tip[:12]} was released from {source[:12]}, which is not in the history "
            f"of {commit[:12]}: a release only moves forward"
        )


def _changed_paths(repo: Path, older: str, newer: str) -> list[str]:
    out = _git_bytes(
        repo, "-c", "core.quotepath=off", "diff", "--name-only", "--no-renames", "-z", older, newer, "--"
    )
    return sorted(name for name in out.decode("utf-8", errors="surrogateescape").split("\0") if name)


def _refuse_published(repo: Path, release: str, published_branch: str) -> None:
    """With no local release branch: a tracking ref already at a release commit means it was pushed."""
    for remote in _git(repo, "remote").split():
        ref = f"refs/remotes/{remote}/{published_branch}"
        sha = _resolve(repo, ref)
        if sha is None:
            continue
        carried = _trailer_log(repo, sha, RELEASE_SOURCE_TRAILER, DOCS_SOURCE_TRAILER, limit=1)[0][1]
        if carried:
            raise ValueError(
                f"{release} has been published: {ref} is at {sha}, a release commit, and no local "
                f"{release} branch exists; a fix is the next version: restore {release} from it "
                f"(git branch {release} {ref}) and release again"
            )


def _version_check(repo: Path, commit: str, tag: str) -> None:
    result = _run(repo, ["show", f"{commit}:pyproject.toml"])
    if result.returncode != 0:
        return
    try:
        data = tomllib.loads(result.stdout)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"pyproject.toml at {commit[:12]} is not valid TOML: {exc}") from exc
    project = data.get("project")
    version = project.get("version") if isinstance(project, dict) else None
    if not isinstance(version, str):
        return
    wanted = tag[1:] if tag.startswith("v") else tag
    if version != wanted:
        raise ValueError(
            f"the tag {tag} releases version {wanted}, but pyproject.toml at {commit[:12]} says "
            f"[project].version = '{version}': bump one of them"
        )


# ---- promote release: plan_release --------------------------------------------------------------


def plan_release(repo: Path, tag: str, commit: str | None = None) -> Release:
    repo = Path(repo)
    manifest = load_satellite_manifest(repo)  # the working tree's, for the names alone
    branch, release = manifest.branch, manifest.release
    _refuse_tag(repo, tag)  # 1
    _refuse_checked_out(repo, release)  # 2
    c = _commit_on_branch(repo, branch, commit)  # 3
    promoted = [
        (sha, values[PROMOTED_BUILD_TRAILER])
        for sha, values in _trailer_log(repo, c, PROMOTED_BUILD_TRAILER, first_parent=True)
        if PROMOTED_BUILD_TRAILER in values
    ]
    if not promoted:  # 4
        raise ValueError(
            f"no promotion behind {c[:12]}: no {PROMOTED_BUILD_TRAILER} commit on its first-parent history"
        )
    p, build = promoted[0]
    at_p = manifest_at(repo, p)
    at_c = manifest_at(repo, c)
    rules_p, rules_c = list(at_p.rules), list(at_c.rules)
    changed = _changed_paths(repo, p, c)  # 5
    verdicts_p, verdicts_c = classify(changed, rules_p), classify(changed, rules_c)
    owned = [path for path in changed if build_owned(verdicts_p[path]) or build_owned(verdicts_c[path])]
    if owned:
        raise ValueError(
            f"build-owned path(s) changed since the promotion {p} ({build}): {', '.join(owned)}"
        )
    tip = _release_tip(repo, release)
    if tip is None:  # 6
        _refuse_published(repo, release, manifest.published_branch)
    else:
        for released, values in _trailer_log(repo, tip, RELEASE_SOURCE_TRAILER):  # 7
            if values.get(RELEASE_SOURCE_TRAILER) == c:
                raise ValueError(f"{c[:12]} is already released as {released[:12]} on {release}")
        _check_moves_forward(repo, release, tip, c)  # 8
    entries_c = _ls_tree(repo, c)
    verdicts = classify([entry[3] for entry in entries_c], rules_c)
    loose = [entry[3] for entry in entries_c if verdicts[entry[3]] is None]
    if loose:  # 9
        raise ValueError(f"no rule of {MANIFEST_FILENAME} at {c[:12]} classifies: {', '.join(loose)}")
    source = _trailer_log(repo, p, PLAN_SOURCE_TRAILER, limit=1)[0][1].get(PLAN_SOURCE_TRAILER)
    if source is not None and (_resolve(repo, source) is None or not _is_ancestor(repo, source, p)):  # 10
        raise ValueError(
            f"the promotion {p[:12]} records {PLAN_SOURCE_TRAILER}: {source}, which is not an ancestor "
            "of it: its directives cannot be published"
        )
    chosen: dict[str, Entry] = {
        entry[3]: entry for entry in entries_c if verdicts[entry[3]].publish is True
    }
    plan_from = source if source is not None else p
    plan_tree = _ls_tree(repo, plan_from)
    plan_verdicts = classify([entry[3] for entry in plan_tree], rules_c)
    plan_chosen = {
        entry[3]: entry
        for entry in plan_tree
        if plan_verdicts[entry[3]] is not None and plan_verdicts[entry[3]].publish == PUBLISH_PLAN
    }
    chosen.update(plan_chosen)
    entries = sorted(chosen.values(), key=lambda entry: entry[3])
    if not entries or (tip is not None and entries == _ls_tree(repo, tip)):  # 11
        raise ValueError("nothing to release")
    _version_check(repo, c, tag)  # 12
    explicit = _explicit_claims(repo, c)
    published = {entry[3] for entry in entries}
    missing = [file for file in at_c.claims if file not in published] if explicit else []
    if missing:  # 13
        raise ValueError(f"claims file(s) not published at {c[:12]}: {', '.join(missing)}")
    claims, unread = _list_claims(repo, at_c, c, entries, tip, tag, explicit)
    note = ""
    if plan_chosen and source is None:
        note = (
            f'the promotion {p[:12]} records no {PLAN_SOURCE_TRAILER}: the publish = "plan" paths '
            "are published as it holds them"
        )
    return Release(
        repo=repo,
        tag=tag,
        branch=branch,
        release=release,
        commit=c,
        promotion=p,
        build=build,
        entries=entries,
        tip=tip,
        claims=claims,
        claims_unread=unread,
        plan_source=source,
        plan_entries=len(plan_chosen),
        plan_note=note,
    )


# ---- promote release: plan_docs_release ---------------------------------------------------------


def _numstat(repo: Path, tip: str, commit: str, path: str) -> tuple[int | None, int | None]:
    out = _git_bytes(
        repo, "-c", "core.quotepath=off", "diff", "--numstat", "-z", "--no-renames", "--no-ext-diff",
        tip, commit, "--", f":(literal){path}",
    ).decode("utf-8", errors="surrogateescape")
    fields = out.split("\t", 2)
    if len(fields) < 3 or fields[0] == "-" or fields[1] == "-":
        return None, None
    return int(fields[0]), int(fields[1])


def plan_docs_release(repo: Path, commit: str | None = None) -> DocsRelease:
    repo = Path(repo)
    manifest = load_satellite_manifest(repo)
    branch, release = manifest.branch, manifest.release
    _refuse_checked_out(repo, release)  # 1
    c = _commit_on_branch(repo, branch, commit)
    tip = _release_tip(repo, release)
    if tip is None:  # 2
        raise ValueError(
            f"{repo} has no release branch {release}: a docs release goes on top of a release "
            "(promote release --tag <tag> first)"
        )
    _check_moves_forward(repo, release, tip, c)  # 3
    at_c = manifest_at(repo, c)
    rules = list(at_c.rules)
    if not any(rule.docs for rule in rules):  # 4
        raise ValueError(
            f"no rule of {MANIFEST_FILENAME} at {c[:12]} sets docs = true: nothing is a docs path"
        )
    tip_entries = {entry[3]: entry for entry in _ls_tree(repo, tip)}
    c_entries = {entry[3]: entry for entry in _ls_tree(repo, c)}
    names = sorted(set(tip_entries) | set(c_entries))
    verdicts = classify(names, rules)

    def is_docs(path: str) -> bool:
        rule = verdicts[path]
        return path != MANIFEST_FILENAME and rule is not None and rule.docs

    differing = [
        path for path in names if is_docs(path) and tip_entries.get(path) != c_entries.get(path)
    ]
    if not differing:  # 5
        raise ValueError(
            f"nothing to release: no docs path differs between {release}'s tip {tip[:12]} and {c[:12]}"
        )
    entries = sorted(
        [tip_entries[path] for path in tip_entries if not is_docs(path)]
        + [c_entries[path] for path in c_entries if is_docs(path)],
        key=lambda entry: entry[3],
    )
    explicit = _explicit_claims(repo, c)
    published = {entry[3] for entry in entries}
    missing = [file for file in at_c.claims if file not in published] if explicit else []
    if missing:  # 6
        raise ValueError(f"claims file(s) not in the docs release of {c[:12]}: {', '.join(missing)}")
    claims, unread = _list_claims(repo, at_c, c, entries, tip, None, explicit)
    if claims:  # 7
        raise ValueError(
            f"the docs release of {c[:12]} would publish {len(claims)} reference(s) outside the "
            f"published tree: {'; '.join(claim.render() for claim in claims)}"
        )
    changes = []
    for path in differing:
        kind = (
            DOCS_ADDED if path not in tip_entries else DOCS_DELETED if path not in c_entries else DOCS_CHANGED
        )
        added, removed = _numstat(repo, tip, c, path)
        changes.append(DocsChange(path, kind, added, removed))
    def is_held(path: str) -> bool:
        rule = verdicts[path]
        if rule is not None and rule.publish == PUBLISH_PLAN:
            return False  # a publish = "plan" path is never held
        if rule is not None and rule.publish is True:
            return tip_entries.get(path) != c_entries.get(path)
        return path in tip_entries

    held = sorted(path for path in names if not is_docs(path) and is_held(path))
    return DocsRelease(
        repo=repo,
        branch=branch,
        release=release,
        commit=c,
        tip=tip,
        entries=entries,
        changes=changes,
        held=held,
        claims_unread=unread,
    )


# ---- promote release: applying ------------------------------------------------------------------


def _write_tree(repo: Path, entries: Sequence[Entry]) -> str:
    """The tree of `entries`, written through a temporary index: the real index is never opened."""
    scratch = tempfile.mkdtemp(prefix="deltactl-index-")
    try:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(scratch) / "index"))

        def step(args: list[str], data: str | None = None) -> str:
            result = subprocess.run(
                ["git", *args],
                cwd=repo,
                env=env,
                input=data,
                stdin=subprocess.DEVNULL if data is None else None,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="surrogateescape",
                timeout=_GIT_TIMEOUT,
            )
            if result.returncode != 0:
                raise RuntimeError(f"git {' '.join(args)} failed in {repo}: {result.stderr.strip()}")
            return result.stdout

        step(["read-tree", "--empty"])
        step(
            ["update-index", "-z", "--index-info"],
            "".join(f"{mode} {sha}\t{path}\0" for mode, _, sha, path in entries),
        )
        return step(["write-tree"]).strip()
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _commit_tree(repo: Path, tree: str, parent: str | None, message: str) -> str:
    args = ["commit-tree", tree]
    if parent is not None:
        args += ["-p", parent]
    result = _run(repo, [*args, "-F", "-"], input=message)
    if result.returncode != 0:
        raise RuntimeError(f"git commit-tree failed in {repo}: {result.stderr.strip()}")
    return result.stdout.strip()


def apply_release(plan: Release) -> str:
    repo = Path(plan.repo)
    ref = f"refs/heads/{plan.release}"
    new = _commit_tree(repo, _write_tree(repo, plan.entries), plan.tip, plan.message())
    old = plan.tip if plan.tip is not None else _ZEROS
    moved = _run(repo, ["update-ref", ref, new, old])
    if moved.returncode != 0:
        raise ValueError(f"{ref} could not move: it is no longer as the plan read it: {moved.stderr.strip()}")
    tagged = _run(repo, ["tag", "-a", plan.tag, "-m", plan.tag, new])
    if tagged.returncode != 0:
        error = tagged.stderr.strip()
        if plan.tip is None:
            back = _run(repo, ["update-ref", "-d", ref, new])
            outcome = f"{ref} removed"
        else:
            back = _run(repo, ["update-ref", ref, old, new])
            outcome = f"{ref} moved back to {old[:12]}"
        if back.returncode != 0:
            raise RuntimeError(
                f"tag {plan.tag} failed and {ref} could not be put back: {back.stderr.strip()}; {error}"
            )
        raise ValueError(f"tag {plan.tag} failed; {outcome}: {error}")
    return new


def apply_docs_release(plan: DocsRelease) -> str:
    repo = Path(plan.repo)
    ref = f"refs/heads/{plan.release}"
    new = _commit_tree(repo, _write_tree(repo, plan.entries), plan.tip, plan.message())
    moved = _run(repo, ["update-ref", ref, new, plan.tip])
    if moved.returncode != 0:
        raise ValueError(f"{ref} could not move: it is no longer as the plan read it: {moved.stderr.strip()}")
    return new


# ---- promote publish ----------------------------------------------------------------------------


@dataclass
class Publish:
    """The one egress of the console: the release branch and, with a tag, its annotated tag object."""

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


def _ls_remote(repo: Path, remote: str, *refs: str) -> dict[str, str]:
    """`{ref: sha}` for the exact refs the remote holds among `refs`."""
    result = _run(repo, ["ls-remote", remote, *refs], timeout=_PUSH_TIMEOUT)
    if result.returncode != 0:
        raise ValueError(f"git ls-remote {remote} failed in {repo}: {result.stderr.strip()}")
    held: dict[str, str] = {}
    for line in result.stdout.splitlines():
        sha, _, name = line.partition("\t")
        if name in refs and sha:
            held[name] = sha.strip()
    return held


def _check_remote_branch(
    repo: Path, remote: str, release: str, tip: str, remote_branch: str | None
) -> None:
    if remote_branch is None:
        return
    if _run(repo, ["cat-file", "-e", f"{remote_branch}^{{commit}}"]).returncode != 0:
        raise ValueError(
            f"{remote} holds {remote_branch}, which {repo} does not hold: "
            f"fetch {remote} and look first"
        )
    if not _is_ancestor(repo, remote_branch, tip):
        raise ValueError(
            f"{remote} holds {remote_branch}, which is not an ancestor of {release}: "
            "the release branch only moves forward"
        )


def _check_docs_continuity(
    repo: Path, remote: str, release: str, tip: str, remote_branch: str | None
) -> None:
    """Every commit the remote lacks is a docs release; the newest that is not is named by its tag."""
    rev = f"{remote_branch}..{tip}" if remote_branch is not None else tip
    rows = _trailer_log(repo, rev, DOCS_SOURCE_TRAILER)  # newest first
    lacking = [commit for commit, values in rows if DOCS_SOURCE_TRAILER not in values]
    if not lacking:
        return
    newest = lacking[0]
    named = _git(repo, "tag", "--points-at", newest).split()
    tag_name = named[0] if named else "<tag>"
    raise ValueError(
        f"{newest[:12]} on {release} is a release, not a docs release, and {remote} lacks it: "
        f"publish it with its tag (promote publish --tag {tag_name} --remote {remote})"
    )


def plan_publish(repo: Path, tag: str | None, remote: str) -> Publish:
    repo = Path(repo)
    manifest = load_satellite_manifest(repo)  # the working tree's: the release tip may hold no manifest
    release, published_branch = manifest.release, manifest.published_branch
    if published_branch.startswith("-") or (
        _run(repo, ["check-ref-format", f"refs/heads/{published_branch}"]).returncode != 0
    ):  # 1
        raise ValueError(f"{published_branch!r} is not a valid branch name")
    if manifest.release_remote and remote != manifest.release_remote:  # 2
        raise ValueError(
            f"--remote {remote} is not this repository's release remote {manifest.release_remote} "
            f"([satellite] release_remote in {MANIFEST_FILENAME})"
        )
    remotes = _git(repo, "remote").split()  # 3
    if not remotes:
        raise ValueError(
            f"{repo} has no remote: the Operator adds the release remote (git remote add <name> <url>); "
            "the console never does"
        )
    if remote not in remotes:
        raise ValueError(f"{repo} has no remote {remote}: it has {', '.join(remotes)}")
    remote_url = _git(repo, "remote", "get-url", remote).strip()  # 4
    tip = _release_tip(repo, release)  # 5
    if tip is None:
        raise ValueError(f"{repo} has no release branch {release}: promote release first")
    tag_object: str | None = None
    remote_tag: str | None = None
    if tag is not None:  # 6
        tag_ref = f"refs/tags/{tag}"
        if tag.startswith("-") or _run(repo, ["rev-parse", "--verify", "--quiet", tag_ref]).returncode != 0:
            raise ValueError(f"{repo} has no tag {tag}")
        tag_object = _git(repo, "rev-parse", tag_ref).strip()
        tag_commit = _git(repo, "rev-parse", f"{tag_ref}^{{commit}}").strip()
        if not _is_ancestor(repo, tag_commit, tip):
            raise ValueError(f"{tag} ({tag_commit[:12]}) is not on {release}")
        held = _ls_remote(repo, remote, f"refs/heads/{published_branch}", tag_ref)
        remote_branch = held.get(f"refs/heads/{published_branch}")
        remote_tag = held.get(tag_ref)
        if remote_tag is not None and remote_tag != tag_object:
            raise ValueError(
                f"{remote} already has the tag {tag} at {remote_tag}, not {tag_object}: "
                "a published tag is never moved"
            )
        _check_remote_branch(repo, remote, release, tip, remote_branch)
        if remote_tag == tag_object and remote_branch != tip:
            raise ValueError(
                f"{remote} holds {tag} but its {published_branch} is "
                f"{remote_branch or 'absent'}, not the release tip {tip}: publish the newest release's tag"
            )
        if remote_branch == tip and remote_tag is None and tag_commit == tip:
            raise ValueError(
                f"{remote} holds {published_branch} at the release tip {tip} without {tag}: "
                "it changed outside promote publish"
            )
    else:  # 7
        held = _ls_remote(repo, remote, f"refs/heads/{published_branch}")
        remote_branch = held.get(f"refs/heads/{published_branch}")
        _check_remote_branch(repo, remote, release, tip, remote_branch)
        if remote_branch != tip:
            _check_docs_continuity(repo, remote, release, tip, remote_branch)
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


def apply_publish(plan: Publish) -> list[tuple[str, str | None, str]]:
    pushed = subprocess.run(
        plan.argv(),
        cwd=plan.repo,
        stdin=subprocess.DEVNULL,
        timeout=_PUSH_TIMEOUT,
    )
    if pushed.returncode != 0:
        raise RuntimeError("nothing published (the push is atomic)")
    branch_ref = f"refs/heads/{plan.published_branch}"
    expected = [(branch_ref, plan.remote_branch, plan.tip)]
    if plan.tag is not None:
        expected.append((f"refs/tags/{plan.tag}", plan.remote_tag, plan.tag_object))
    held = _ls_remote(Path(plan.repo), plan.remote, *(ref for ref, _, _ in expected))
    for ref, _, new in expected:
        if held.get(ref) != new:
            raise RuntimeError(
                f"{plan.remote} holds {ref} at {held.get(ref) or 'nothing'}, not {new}: "
                "look at the remote before publishing again"
            )
    return expected
