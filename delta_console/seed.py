"""Scoped builds: the seed commit that carries other directives' files, and the check that they stay.

Every subprocess here is `git`, a child process: no factory Python is imported. Carried bytes come
from the source's git objects, never from its working tree, and nothing is written into the source.
"""

import subprocess
from dataclasses import dataclass
from pathlib import Path

from delta_console.layout import read_contracts, read_layout

SEED_SUBJECT_PREFIX = "seed: "
SEED_SOURCE_TRAILER = "Seed-Source"
SEED_SCOPE_TRAILER = "Seed-Scope"
CARRIED_LISTING = ".ai/carried"

_GIT_TIMEOUT_S = 30
_HASH_TIMEOUT_S = 60


@dataclass(frozen=True)
class SeedPlan:
    source: Path
    head: str
    scope: list[str]
    carried: list[tuple[str, str, str]]


@dataclass(frozen=True)
class SeedRecord:
    commit: str
    source: str
    scope: list[str]


def parse_scope(value: str) -> list[str]:
    stems: list[str] = []
    for part in value.split(","):
        stem = part.strip()
        if stem and stem not in stems:
            stems.append(stem)
    if not stems:
        raise ValueError("--scope names no directive")
    return stems


def _run(cwd: Path, args: list[str], *, timeout: int = _GIT_TIMEOUT_S, **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=timeout,
        **kwargs,
    )


def _text(source: Path, args: list[str]) -> str:
    result = _run(source, args, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed in {source}: {result.stderr.strip()}")
    return result.stdout


def _entries(source: Path) -> list[tuple[str, str, str, str]]:
    """`(mode, type, blob, path)` of every entry `git ls-tree -r HEAD` lists."""
    entries = []
    for line in _text(source, ["ls-tree", "-r", "HEAD"]).splitlines():
        meta, _, path = line.partition("\t")
        parts = meta.split()
        if len(parts) == 3 and path:
            entries.append((parts[0], parts[1], parts[2], path))
    return entries


def plan_seed(source: Path, scope: list[str]) -> SeedPlan:
    head = _text(source, ["rev-parse", "HEAD"]).strip()
    contracts = read_contracts(source, head)
    layout = read_layout(contracts)
    short = head[:12]

    declared: dict[str, list[str]] = {}
    for path, owner in layout.owners.items():
        declared.setdefault(owner, []).append(path)

    for stem in scope:
        if stem not in contracts:
            listed = ", ".join(sorted(contracts)) or "none"
            raise ValueError(
                f"--scope names {stem}, which has no contract in {source}/.ai/_directives at "
                f"{short} (contracts: {listed})"
            )
    for stem in scope:
        if stem not in declared:
            raise ValueError(
                f"--scope names {stem}, whose contract at {short} declares no §8.1 owned files: "
                "a scoped build carries only declared files"
            )

    entries = _entries(source)
    present = [path for _, _, _, path in entries]
    lacking: list[str] = []
    for stem in sorted(contracts):
        if stem in scope:
            continue
        for wanted in declared.get(stem, []):
            if wanted.endswith("/"):
                found = any(path.startswith(wanted) for path in present)
            else:
                found = wanted in present
            if not found:
                lacking.append(wanted)
    if lacking:
        raise ValueError(
            f"{source} at {short} lacks {len(lacking)} file(s) a carried directive's §8.1 lists: "
            f"{', '.join(lacking)}; seed from a tree that holds them"
        )

    carried = sorted(
        (path, mode, blob)
        for mode, kind, blob, path in entries
        if kind == "blob" and layout.owner_of(path) is not None and layout.owner_of(path) not in scope
    )
    return SeedPlan(source=source, head=head, scope=list(scope), carried=carried)


def _reason(result: subprocess.CompletedProcess) -> str:
    stderr = result.stderr.strip() if isinstance(result.stderr, str) else result.stderr.decode("utf-8", "replace").strip()
    if stderr:
        return stderr
    stdout = result.stdout.strip() if isinstance(result.stdout, str) else result.stdout.decode("utf-8", "replace").strip()
    return stdout


def apply_seed(build_dir: Path, plan: SeedPlan) -> str:
    for path, mode, blob in plan.carried:
        result = _run(plan.source, ["cat-file", "blob", blob])
        if result.returncode != 0:
            reason = result.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"git cat-file blob {blob} failed in {plan.source}: {reason}")
        target = build_dir / path
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_symlink() or target.exists():
            target.unlink()
        target.write_bytes(result.stdout)
        if mode == "100755":
            target.chmod(0o755)
    listing = build_dir / CARRIED_LISTING
    listing.parent.mkdir(parents=True, exist_ok=True)
    listing.write_text("".join(f"{blob}  {path}\n" for path, _, blob in plan.carried), encoding="utf-8")

    scope = ",".join(plan.scope)
    result = _run(build_dir, ["add", "--", CARRIED_LISTING, *[path for path, _, _ in plan.carried]], text=True)
    if result.returncode != 0:
        raise RuntimeError(f"git add failed in {build_dir}: {_reason(result)}")
    subject = f"{SEED_SUBJECT_PREFIX}carry {len(plan.carried)} file(s) for {scope}"
    trailers = f"{SEED_SOURCE_TRAILER}: {plan.head}\n{SEED_SCOPE_TRAILER}: {scope}"
    result = _run(build_dir, ["commit", "-m", subject, "-m", trailers], text=True)
    if result.returncode != 0:
        raise RuntimeError(f"git commit failed in {build_dir}: {_reason(result)}")
    return _text(build_dir, ["rev-parse", "HEAD"]).strip()


def carried_paths(build_dir: Path) -> list[tuple[str, str]]:
    listing = build_dir / CARRIED_LISTING
    if not listing.is_file():
        return []
    entries = []
    for line in listing.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        blob, _, path = line.partition("  ")
        entries.append((blob.strip(), path.strip()))
    return entries


def carried_changes(build_dir: Path) -> list[str]:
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
            timeout=_HASH_TIMEOUT_S,
        )
        if result.returncode != 0:
            raise RuntimeError(f"git hash-object failed: {result.stderr.strip()}")
        actual = result.stdout.split()
        changes += [path for (blob, path), got in zip(present, actual) if got != blob]
    return sorted(changes)


def check_carried(build_dir: Path) -> tuple[int, list[str]]:
    return len(carried_paths(build_dir)), carried_changes(build_dir)


def seed_record(build_dir: Path) -> SeedRecord | None:
    stdout = _text(
        build_dir,
        [
            "log",
            "--format=%x1e%H%x1f%s%x1f%(trailers:key=Seed-Source,valueonly)"
            "%x1f%(trailers:key=Seed-Scope,valueonly)",
            "HEAD",
        ],
    )
    for record in stdout.split("\x1e"):
        parts = record.split("\x1f")
        if len(parts) < 4:
            continue
        commit, subject, source, scope = (part.strip() for part in parts[:4])
        if subject.startswith(SEED_SUBJECT_PREFIX) and source:
            return SeedRecord(commit=commit, source=source, scope=parse_scope(scope))
    return None
