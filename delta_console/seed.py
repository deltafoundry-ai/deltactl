"""Scoped builds: seeding the files of unbuilt directives and holding them unchanged.

`plan_seed` reads a source checkout's contracts and tree at `HEAD`; `apply_seed` writes the files
of every directive outside the scope into a build from git objects, lists them in `.ai/carried`
and commits them once. `carried_changes` later holds the build to that listing. This module reads
files and runs `git`; it imports no factory Python.
"""

import subprocess
from dataclasses import dataclass
from pathlib import Path

from delta_console.gitflow import _reason
from delta_console.layout import owned_paths, read_contracts, read_layout

SEED_SUBJECT_PREFIX: str = "seed: "
SEED_SOURCE_TRAILER: str = "Seed-Source"
SEED_SCOPE_TRAILER: str = "Seed-Scope"
CARRIED_LISTING: str = ".ai/carried"

_GIT_TIMEOUT = 30
_HASH_TIMEOUT = 60
_EXECUTABLE_MODE = "100755"


@dataclass(frozen=True)
class SeedPlan:
    source: Path
    head: str
    scope: list[str]
    carried: list[tuple[str, str, str]]  # (path, mode, blob), sorted by path


@dataclass(frozen=True)
class SeedRecord:
    commit: str
    source: str
    scope: list[str]


def parse_scope(value: str) -> list[str]:
    stems: list[str] = []
    for token in value.split(","):
        stem = token.strip()
        if stem and stem not in stems:
            stems.append(stem)
    if not stems:
        raise ValueError("--scope names no directive")
    return stems


_ESCAPES = {"t": "\t", "n": "\n", '"': '"', "\\": "\\"}


def _unquote_path(path: str) -> str:
    """Undo git's C-style quoting of an unusual path name in `ls-tree` output."""
    if not (len(path) >= 2 and path.startswith('"') and path.endswith('"')):
        return path
    body = path[1:-1]
    raw = bytearray()
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == "\\" and i + 1 < len(body):
            nxt = body[i + 1]
            if nxt in _ESCAPES:
                raw += _ESCAPES[nxt].encode()
                i += 2
                continue
            digits = body[i + 1 : i + 4]
            if len(digits) == 3 and all(c in "01234567" for c in digits):
                raw.append(int(digits, 8))
                i += 4
                continue
        raw += ch.encode("utf-8", errors="surrogateescape")
        i += 1
    return raw.decode("utf-8", errors="surrogateescape")


def _tree_entries(source: Path) -> list[tuple[str, str, str]]:
    """Each blob at `HEAD` as `(path, mode, blob)`."""
    result = subprocess.run(
        ["git", "ls-tree", "-r", "HEAD"],
        cwd=source,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=_GIT_TIMEOUT,
    )
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git ls-tree -r HEAD failed in {source}: {stderr}")
    entries: list[tuple[str, str, str]] = []
    for record in result.stdout.decode("utf-8", errors="surrogateescape").split("\n"):
        if not record:
            continue
        meta, _, path = record.partition("\t")
        parts = meta.split()
        if len(parts) != 3 or parts[1] != "blob":
            continue
        entries.append((_unquote_path(path), parts[0], parts[2]))
    return sorted(entries)


def plan_seed(source: Path, scope: list[str]) -> SeedPlan:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=source,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT,
    )
    if result.returncode != 0:
        raise RuntimeError(f"git rev-parse HEAD failed in {source}: {result.stderr.strip()}")
    head = result.stdout.strip()

    contracts = read_contracts(source, head)
    layout = read_layout(contracts)

    for stem in scope:
        if stem not in contracts:
            listed = ", ".join(sorted(contracts)) or "none"
            raise ValueError(
                f"--scope names {stem}, which has no contract in {source}/.ai/_directives "
                f"at {head[:12]} (contracts: {listed})"
            )
    declared = {stem: owned_paths(text) or [] for stem, text in contracts.items()}
    for stem in scope:
        if not declared[stem]:
            raise ValueError(
                f"--scope names {stem}, whose contract at {head[:12]} declares no §8.1 owned "
                f"files: a scoped build carries only declared files"
            )

    entries = _tree_entries(source)
    paths = [path for path, _, _ in entries]
    missing: list[str] = []
    for stem in sorted(declared):
        if stem in scope:
            continue
        for path in declared[stem]:
            if path.endswith("/"):
                present = any(entry.startswith(path) for entry in paths)
            else:
                present = path in paths
            if not present and path not in missing:
                missing.append(path)
    if missing:
        raise ValueError(
            f"{source} at {head[:12]} lacks {len(missing)} file(s) a carried directive's §8.1 "
            f"lists: {', '.join(missing)}; seed from a tree that holds them"
        )

    carried: list[tuple[str, str, str]] = []
    for path, mode, blob in entries:
        owner = layout.owner_of(path)
        if owner is not None and owner not in scope and declared.get(owner):
            carried.append((path, mode, blob))
    return SeedPlan(source=source, head=head, scope=list(scope), carried=carried)


def _build_git(build_dir: Path, step: str, args: list[str]) -> None:
    result = subprocess.run(
        ["git", *args],
        cwd=build_dir,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT,
    )
    if result.returncode != 0:
        raise RuntimeError(f"git {step} failed in {build_dir}: {_reason(result)}")


def apply_seed(build_dir: Path, plan: SeedPlan) -> str:
    build_dir = Path(build_dir)
    for path, mode, blob in plan.carried:
        shown = subprocess.run(
            ["git", "cat-file", "blob", blob],
            cwd=plan.source,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=_GIT_TIMEOUT,
        )
        if shown.returncode != 0:
            stderr = shown.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"git cat-file blob {blob} failed in {plan.source}: {stderr}")
        target = build_dir / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(shown.stdout)
        target.chmod(0o755 if mode == _EXECUTABLE_MODE else 0o644)

    listing = build_dir / CARRIED_LISTING
    listing.parent.mkdir(parents=True, exist_ok=True)
    listing.write_text(
        "".join(f"{blob}  {path}\n" for path, _, blob in plan.carried), encoding="utf-8"
    )

    scope = ",".join(plan.scope)
    _build_git(build_dir, "add", ["add", "--", CARRIED_LISTING, *[p for p, _, _ in plan.carried]])
    subject = f"{SEED_SUBJECT_PREFIX}carry {len(plan.carried)} file(s) for {scope}"
    trailers = f"{SEED_SOURCE_TRAILER}: {plan.head}\n{SEED_SCOPE_TRAILER}: {scope}"
    _build_git(build_dir, "commit", ["commit", "-m", subject, "-m", trailers])

    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=build_dir,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT,
    )
    if head.returncode != 0:
        raise RuntimeError(f"git rev-parse failed in {build_dir}: {_reason(head)}")
    return head.stdout.strip()


def carried_paths(build_dir: Path) -> list[tuple[str, str]]:
    listing = Path(build_dir) / CARRIED_LISTING
    if not listing.is_file():
        return []
    entries: list[tuple[str, str]] = []
    for line in listing.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        blob, _, path = line.partition("  ")
        entries.append((blob.strip(), path.strip()))
    return entries


def carried_changes(build_dir: Path) -> list[str]:
    build_dir = Path(build_dir)
    entries = carried_paths(build_dir)
    if not entries:
        return []
    changes: list[str] = []
    present: list[tuple[str, str]] = []
    for blob, path in entries:
        if (build_dir / path).is_file():
            present.append((blob, path))
        else:
            changes.append(f"{path} (missing)")
    if present:
        result = subprocess.run(
            ["git", "hash-object", "--stdin-paths"],
            cwd=build_dir,
            input="".join(f"{path}\n" for _, path in present),
            capture_output=True,
            text=True,
            timeout=_HASH_TIMEOUT,
        )
        if result.returncode != 0:
            raise RuntimeError(f"git hash-object failed: {result.stderr.strip()}")
        hashes = result.stdout.split()
        for (blob, path), computed in zip(present, hashes):
            if computed != blob:
                changes.append(path)
    return sorted(changes)


def check_carried(build_dir: Path) -> tuple[int, list[str]]:
    return len(carried_paths(build_dir)), carried_changes(build_dir)


def seed_record(build_dir: Path) -> SeedRecord | None:
    result = subprocess.run(
        [
            "git",
            "log",
            "--format=%x1e%H%x1f%s%x1f%(trailers:key=Seed-Source,valueonly)"
            "%x1f%(trailers:key=Seed-Scope,valueonly)",
            "HEAD",
        ],
        cwd=build_dir,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT,
    )
    if result.returncode != 0:
        raise RuntimeError(f"git log failed in {build_dir}: {_reason(result)}")
    for record in result.stdout.split("\x1e"):
        fields = record.split("\x1f")
        if len(fields) != 4:
            continue
        commit, subject, source, scope = (field.strip() for field in fields)
        if subject.startswith(SEED_SUBJECT_PREFIX) and source:
            return SeedRecord(commit=commit, source=source, scope=parse_scope(scope))
    return None
