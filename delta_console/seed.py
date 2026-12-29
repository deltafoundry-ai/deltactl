"""The seed of a scoped build, and the paths it carries.

A scoped build rebuilds the directives of its scope. It carries the owned files of every other
directive byte for byte from its source's `HEAD`, in one `seed: ` commit, and lists them in
`.ai/carried`. Nothing here writes into the source.
"""

import subprocess
from dataclasses import dataclass
from pathlib import Path

from delta_console.gitflow import _git, _reason
from delta_console.layout import owned_paths, read_contracts, read_layout

SEED_SUBJECT_PREFIX = "seed: "
SEED_SOURCE_TRAILER = "Seed-Source"
SEED_SCOPE_TRAILER = "Seed-Scope"
CARRIED_LISTING = ".ai/carried"

_SEED_LOG_FORMAT = (
    "%x1e%H%x1f%s"
    f"%x1f%(trailers:key={SEED_SOURCE_TRAILER},valueonly)"
    f"%x1f%(trailers:key={SEED_SCOPE_TRAILER},valueonly)"
)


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


def _git_bytes(cwd: Path, *args: str) -> bytes:
    """The raw standard output of a `git` command that only reads."""
    result = subprocess.run(
        ["git", *args], cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, timeout=30
    )
    if result.returncode != 0:
        error = result.stderr.decode(errors="replace").strip()
        raise RuntimeError(f"git {' '.join(args[:2])} failed in {cwd}: {error}")
    return result.stdout


def _git_text(cwd: Path, *args: str) -> str:
    return _git_bytes(cwd, *args).decode("utf-8", "surrogateescape")


def parse_scope(value: str) -> list[str]:
    """The stems of a comma-separated `--scope`, each once, in written order."""
    stems = list(dict.fromkeys(part.strip() for part in value.split(",") if part.strip()))
    if not stems:
        raise ValueError("--scope names no directive")
    return stems


def plan_seed(source: Path, scope: list[str]) -> SeedPlan:
    """What a build of `scope` carries from `source`'s `HEAD`; `ValueError` for a refusal."""
    head = _git_text(source, "rev-parse", "HEAD").strip()
    contracts = read_contracts(source, head)
    layout = read_layout(contracts)

    for stem in scope:
        if stem not in contracts:
            raise ValueError(
                f"--scope names {stem}, which has no contract in {source}/.ai/_directives at "
                f"{head[:12]} (contracts: {', '.join(sorted(contracts)) or 'none'})"
            )
    for stem in scope:
        if owned_paths(contracts[stem]) is None:
            raise ValueError(
                f"--scope names {stem}, whose contract at {head[:12]} declares no §8.1 owned "
                "files: a scoped build carries only declared files"
            )

    entries = []  # (mode, type, blob, path)
    for record in _git_text(source, "ls-tree", "-r", "-z", "HEAD").split("\0"):
        if record:
            meta, _, path = record.partition("\t")
            entries.append((*meta.split(), path))
    paths = [entry[3] for entry in entries]

    def held(owned: str) -> bool:
        if owned.endswith("/"):
            return any(path.startswith(owned) for path in paths)
        return owned in paths

    missing = sorted(
        owned for owned, stem in layout.owners.items() if stem not in scope and not held(owned)
    )
    if missing:
        raise ValueError(
            f"{source} at {head[:12]} lacks {len(missing)} file(s) a carried directive's §8.1 "
            f"lists: {', '.join(missing)}; seed from a tree that holds them"
        )

    carried = sorted(
        (path, mode, blob)
        for mode, kind, blob, path in entries
        if kind == "blob" and layout.owner_of(path) not in (None, *scope)
    )
    return SeedPlan(source=source, head=head, scope=scope, carried=carried)


def apply_seed(build_dir: Path, plan: SeedPlan) -> str:
    """Write the carried files and their listing into the build, commit them, return the commit."""
    for path, mode, blob in plan.carried:
        content = _git_bytes(plan.source, "cat-file", "blob", blob)
        target = build_dir / path
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_symlink() or target.is_file():
            target.unlink()  # never write through a link the template left
        target.write_bytes(content)
        target.chmod(0o755 if mode == "100755" else 0o644)

    listing = build_dir / CARRIED_LISTING
    listing.parent.mkdir(parents=True, exist_ok=True)
    lines = "".join(f"{blob}  {path}\n" for path, _, blob in plan.carried)
    listing.write_bytes(lines.encode("utf-8", "surrogateescape"))

    stems = ",".join(plan.scope)
    subject = f"{SEED_SUBJECT_PREFIX}carry {len(plan.carried)} file(s) for {stems}"
    trailers = f"{SEED_SOURCE_TRAILER}: {plan.head}\n{SEED_SCOPE_TRAILER}: {stems}"
    for step, args in (
        ("add", ["add", "--", CARRIED_LISTING, *(path for path, _, _ in plan.carried)]),
        ("commit", ["commit", "-m", subject, "-m", trailers]),
    ):
        result = _git(build_dir, args)
        if result.returncode != 0:
            raise RuntimeError(f"git {step} failed in {build_dir}: {_reason(result)}")
    return _git_text(build_dir, "rev-parse", "HEAD").strip()


def carried_paths(build_dir: Path) -> list[tuple[str, str]]:
    """The `(blob, path)` pairs of the build's `.ai/carried`; `[]` with no listing."""
    listing = build_dir / CARRIED_LISTING
    if not listing.is_file():
        return []
    pairs = []
    for line in listing.read_text(encoding="utf-8", errors="surrogateescape").splitlines():
        if line.strip():
            blob, _, path = line.partition("  ")
            pairs.append((blob.strip(), path.strip()))
    return pairs


def carried_changes(build_dir: Path) -> list[str]:
    """Each carried path whose bytes differ from its blob, or `<path> (missing)`; sorted."""
    changes: list[str] = []
    present: list[tuple[str, str]] = []
    for blob, path in carried_paths(build_dir):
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
            encoding="utf-8",
            errors="surrogateescape",
            timeout=60,
        )
        if result.returncode != 0:
            raise RuntimeError(f"git hash-object failed: {result.stderr.strip()}")
        hashed = zip(present, result.stdout.split(), strict=True)
        changes += [path for (blob, path), actual in hashed if actual != blob]
    return sorted(changes)


def check_carried(build_dir: Path) -> tuple[int, list[str]]:
    """How many paths the build carries, and which of them changed."""
    return len(carried_paths(build_dir)), carried_changes(build_dir)


def seed_record(build_dir: Path) -> SeedRecord | None:
    """The newest seed commit on the build's `HEAD`, or None for a build that is not scoped."""
    log = _git_text(build_dir, "log", f"--format={_SEED_LOG_FORMAT}", "HEAD")
    for entry in log.split("\x1e")[1:]:
        commit, subject, source, scope = entry.split("\x1f")
        if subject.startswith(SEED_SUBJECT_PREFIX) and source.strip():
            return SeedRecord(commit=commit, source=source.strip(), scope=parse_scope(scope.strip()))
    return None
