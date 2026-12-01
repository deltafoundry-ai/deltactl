"""Scoped builds: the seed and the carried paths (DeltaConsoleCore §4.9).

A scoped build rebuilds the directives it names and carries every other directive's §8.1 files,
byte for byte, from its source checkout's `HEAD`. `plan_seed` reads what to carry (and refuses a
scope it cannot seed) before anything is made; `apply_seed` writes the files from git's objects,
never the source's working tree, lists them in `.ai/carried` and commits them as one `seed:`
commit. `carried_changes` reports each carried path that no longer matches its recorded blob.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

from delta_console.layout import owned_paths, read_contracts, read_layout

SEED_SUBJECT_PREFIX = "seed: "
SEED_SOURCE_TRAILER = "Seed-Source"
SEED_SCOPE_TRAILER = "Seed-Scope"
CARRIED_LISTING = ".ai/carried"

_GIT_TIMEOUT = 30
_HASH_TIMEOUT = 60
_EXECUTABLE_MODE = "100755"


@dataclass(frozen=True)
class SeedPlan:
    """What a scoped build carries: `(path, mode, blob)` entries of `source` at `head`, by path."""

    source: Path
    head: str
    scope: list[str]
    carried: list[tuple[str, str, str]]


@dataclass(frozen=True)
class SeedRecord:
    """A build's seed commit, the source commit it was seeded from, and its scope."""

    commit: str
    source: str
    scope: list[str]


def _run_git(cwd: Path, args: list[str], *, text: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=text,
        timeout=_GIT_TIMEOUT,
    )


def _stderr(result: subprocess.CompletedProcess) -> str:
    err = result.stderr
    if isinstance(err, bytes):
        err = err.decode("utf-8", errors="replace")
    out = result.stdout
    if isinstance(out, bytes):
        out = out.decode("utf-8", errors="replace")
    return (err or "").strip() or (out or "").strip()


def _git(cwd: Path, *args: str) -> str:
    result = _run_git(cwd, list(args))
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed in {cwd}: {_stderr(result)}")
    return result.stdout


def parse_scope(value: str) -> list[str]:
    """The stems a `--scope` value names, in first-seen order; ValueError when it names none."""
    stems: list[str] = []
    for part in value.split(","):
        stem = part.strip()
        if stem and stem not in stems:
            stems.append(stem)
    if not stems:
        raise ValueError("--scope names no directive")
    return stems


def _ls_tree(source: Path, head: str) -> list[tuple[str, str, str]]:
    """Every blob of `head` as `(path, mode, blob)`."""
    output = _git(source, "ls-tree", "-r", "-z", head)
    entries: list[tuple[str, str, str]] = []
    for record in output.split("\0"):
        if not record:
            continue
        meta, _, path = record.partition("\t")
        parts = meta.split()
        if len(parts) != 3 or parts[1] != "blob":
            continue
        mode, _, blob = parts
        entries.append((path, mode, blob))
    return entries


def plan_seed(source: Path, scope: list[str]) -> SeedPlan:
    """The files a build scoped to `scope` carries from `source` at its `HEAD`; ValueError if none can."""
    source = Path(source)
    head = _git(source, "rev-parse", "HEAD").strip()
    contracts = read_contracts(source, head)
    layout = read_layout(contracts)
    short = head[:12]

    for stem in scope:
        if stem not in contracts:
            listed = ", ".join(sorted(contracts)) or "none"
            raise ValueError(
                f"--scope names {stem}, which has no contract in {source}/.ai/_directives at "
                f"{short} (contracts: {listed})"
            )
    for stem in scope:
        if not owned_paths(contracts[stem]):
            raise ValueError(
                f"--scope names {stem}, whose contract at {short} declares no §8.1 owned files: "
                "a scoped build carries only declared files"
            )

    entries = _ls_tree(source, head)
    paths = {path for path, _, _ in entries}
    lacking: list[str] = []
    for declared, owner in layout.owners.items():
        if owner in scope:
            continue
        if declared.endswith("/"):
            present = any(path.startswith(declared) for path in paths)
        else:
            present = declared in paths
        if not present:
            lacking.append(declared)
    if lacking:
        lacking.sort()
        raise ValueError(
            f"{source} at {short} lacks {len(lacking)} file(s) a carried directive's §8.1 lists: "
            f"{', '.join(lacking)}; seed from a tree that holds them"
        )

    carried = sorted(
        (path, mode, blob)
        for path, mode, blob in entries
        if (owner := layout.owner_of(path)) is not None and owner not in scope
    )
    return SeedPlan(source=source, head=head, scope=list(scope), carried=carried)


def apply_seed(build_dir: Path, plan: SeedPlan) -> str:
    """Write the carried files and `.ai/carried` into `build_dir`, commit them; return the commit."""
    build_dir = Path(build_dir)
    for path, mode, blob in plan.carried:
        result = _run_git(plan.source, ["cat-file", "blob", blob], text=False)
        if result.returncode != 0:
            raise RuntimeError(
                f"git cat-file blob {blob} failed in {plan.source}: {_stderr(result)}"
            )
        target = build_dir / path
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_symlink():
            target.unlink()
        target.write_bytes(result.stdout)
        current = target.stat().st_mode
        if mode == _EXECUTABLE_MODE:
            target.chmod(current | 0o111)
        else:
            target.chmod(current & ~0o111)

    listing = build_dir / CARRIED_LISTING
    listing.parent.mkdir(parents=True, exist_ok=True)
    listing.write_text(
        "".join(f"{blob}  {path}\n" for path, _, blob in plan.carried), encoding="utf-8"
    )

    scope = ",".join(plan.scope)
    subject = f"{SEED_SUBJECT_PREFIX}carry {len(plan.carried)} file(s) for {scope}"
    trailers = f"{SEED_SOURCE_TRAILER}: {plan.head}\n{SEED_SCOPE_TRAILER}: {scope}"
    steps = (
        ("add", ["add", "--", CARRIED_LISTING, *(path for path, _, _ in plan.carried)]),
        ("commit", ["commit", "-m", subject, "-m", trailers]),
    )
    for step, args in steps:
        result = _run_git(build_dir, args)
        if result.returncode != 0:
            raise RuntimeError(f"git {step} failed in {build_dir}: {_stderr(result)}")
    return _git(build_dir, "rev-parse", "HEAD").strip()


def carried_paths(build_dir: Path) -> list[tuple[str, str]]:
    """The `(blob, path)` pairs `.ai/carried` lists; `[]` when the build has no listing."""
    listing = Path(build_dir) / CARRIED_LISTING
    if not listing.is_file():
        return []
    pairs: list[tuple[str, str]] = []
    for line in listing.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        blob, _, path = line.partition("  ")
        pairs.append((blob.strip(), path.strip()))
    return pairs


def carried_changes(build_dir: Path) -> list[str]:
    """Each carried path whose bytes differ from its recorded blob, or `<path> (missing)`, sorted."""
    build_dir = Path(build_dir)
    listed = carried_paths(build_dir)
    if not listed:
        return []
    present = [(blob, path) for blob, path in listed if (build_dir / path).is_file()]
    changes = [f"{path} (missing)" for _, path in listed if not (build_dir / path).is_file()]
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
        computed = result.stdout.split()
        changes += [path for (blob, path), got in zip(present, computed) if got != blob]
    return sorted(changes)


def check_carried(build_dir: Path) -> tuple[int, list[str]]:
    """The number of carried paths, and those that changed since the seed."""
    return len(carried_paths(build_dir)), carried_changes(build_dir)


def seed_record(build_dir: Path) -> SeedRecord | None:
    """The newest `seed: ` commit reachable from `HEAD` that names its source; None without one."""
    output = _git(
        Path(build_dir),
        "log",
        f"--format=%x1e%H%x1f%s%x1f%(trailers:key={SEED_SOURCE_TRAILER},valueonly)"
        f"%x1f%(trailers:key={SEED_SCOPE_TRAILER},valueonly)",
        "HEAD",
    )
    for record in output.split("\x1e"):
        fields = record.split("\x1f")
        if len(fields) != 4:
            continue
        commit, subject, source, scope = (field.strip() for field in fields)
        if not subject.startswith(SEED_SUBJECT_PREFIX):
            continue
        source = source.splitlines()[0].strip() if source else ""
        if not source:
            continue
        return SeedRecord(commit=commit, source=source, scope=parse_scope(scope.replace("\n", ",")))
    return None
