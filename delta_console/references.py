"""The dangling-citation report: Markdown citations that point at nothing the tree tracks.

Pure and `rich`-free; report-only (never a gate). File reads and `tracked_paths` are its only I/O.
A citation is a cited path (`path`), a bare file name (`name`), a Markdown link (`link`) or a
machine-local memory wikilink (`memory`).
"""

import bisect
import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path

from delta_console.assets import tracked_paths
from delta_console.promote_build import is_build_run_state

_SCANNED_SUFFIX = ".md"
_CITED_TREES = (".ai", "docs", "blueprints", "scaffold", "scripts", "modules")
_PATH_RE = re.compile(
    r"(?<![\w/.<>{}*$~-])((?:"
    + "|".join(re.escape(t) for t in _CITED_TREES)
    + r")/"
    r"[\w./-]*\.(?:md|py|toml|json|ya?ml|txt))(?![\w/<>{}*$-])"
)
_NAME_RE = re.compile(
    r"(?<![\w/.<>{}*$~-])([A-Z][A-Z0-9]*(?:_[A-Za-z0-9-]+)*(?:\.[a-z]+)?\.md)(?![\w/<>{}*$-])"
)
_WIKILINK_RE = re.compile(r"(?<!`)\[\[([^\]\n]+)\]\]")
_LINK_RE = re.compile(r"\]\(([^)\s]+)\)")
_PLACEHOLDER_RE = re.compile(r"\.\.\.|(?<![A-Za-z])(?:N|NN|NNN|XX|xx|SDxx)(?![A-Za-z])")
_RUN_STATE_NAME_RE = re.compile(
    r"MILESTONE_\d+(?:\.prompt)?\.md|RETROSPECTIVE\.md|INDEX\.md|SYSTEM\.md|RUNS\.md|CLEANUP\.md"
)
_GATE_RUNS_DIR = ".ai/reports/gate_runs/"
_URL_SCHEME_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:")

_KINDS = frozenset({"path", "name", "link", "memory"})
_DANGLING_KINDS = ("path", "name", "link")


@dataclass
class Reference:
    source_file: str
    lineno: int
    kind: str
    target: str

    def __post_init__(self) -> None:
        if self.kind not in _KINDS:
            raise ValueError(f"kind must be one of {sorted(_KINDS)}, got {self.kind!r}")


@dataclass
class ReferenceReport:
    tree_root: Path
    references: list = field(default_factory=list)
    scanned: int = 0

    def of_kind(self, *kinds: str) -> list[Reference]:
        return [ref for ref in self.references if ref.kind in kinds]

    def summary(self) -> str:
        dangling = self.of_kind(*_DANGLING_KINDS)
        memory = self.of_kind("memory")
        targets = {(ref.kind, ref.target) for ref in dangling}
        files = {ref.source_file for ref in dangling}
        memory_files = {ref.source_file for ref in memory}
        return (
            f"{len(dangling)} dangling citation(s) to {len(targets)} target(s) in {len(files)} file(s); "
            f"{len(memory)} memory link(s) in {len(memory_files)} file(s)"
        )


# What `scan_text` derives from the tracked set (tails of paths, directory prefixes), computed once per
# set: a scan calls `scan_text` once per file with the same set.
_index_cache: dict[str, tuple] = {}


def _index(tracked: set[str]) -> tuple[set[str], set[str]]:
    cached = _index_cache.get("entry")
    if cached is not None:
        source, size, tails, dirs = cached
        if source is tracked and size == len(tracked):
            return tails, dirs
    tails: set[str] = set()
    dirs: set[str] = set()
    for path in tracked:
        parts = path.split("/")
        for i in range(1, len(parts)):
            tails.add("/".join(parts[i:]))
            dirs.add("/".join(parts[:i]))
    _index_cache["entry"] = (tracked, len(tracked), tails, dirs)
    return tails, dirs


def scan_text(
    source_file: str, text: str, tracked: set[str], basenames: set[str]
) -> list[Reference]:
    """The citations in `text` that dangle against `tracked` (and every memory wikilink), in file order."""
    tails, dirs = _index(tracked)
    newlines = [i for i, ch in enumerate(text) if ch == "\n"]
    found: list[tuple[int, Reference]] = []

    def add(offset: int, kind: str, target: str) -> None:
        lineno = bisect.bisect_left(newlines, offset) + 1
        found.append((offset, Reference(source_file, lineno, kind, target)))

    for match in _PATH_RE.finditer(text):
        path = match.group(1)
        if path in tracked or path in tails:
            continue
        if _PLACEHOLDER_RE.search(path):
            continue
        if is_build_run_state(path) or path.startswith(_GATE_RUNS_DIR):
            continue
        add(match.start(1), "path", path)

    for match in _NAME_RE.finditer(text):
        name = match.group(1)
        if name in basenames:
            continue
        if _PLACEHOLDER_RE.search(name) or _RUN_STATE_NAME_RE.fullmatch(name):
            continue
        add(match.start(1), "name", name)

    source_dir = posixpath.dirname(source_file)
    for match in _LINK_RE.finditer(text):
        raw = match.group(1)
        if _URL_SCHEME_RE.match(raw):
            continue
        target = raw.split("#", 1)[0]
        if not target:
            continue
        resolved = posixpath.normpath(posixpath.join(source_dir, target))
        if resolved == ".":
            continue
        if resolved in tracked or resolved in dirs:
            continue
        add(match.start(1), "link", resolved)

    for match in _WIKILINK_RE.finditer(text):
        add(match.start(), "memory", match.group(1))

    found.sort(key=lambda item: item[0])
    return [ref for _, ref in found]


def find_dangling(tree_root: Path) -> ReferenceReport:
    """Scan every tracked `.md` file on disk. Raises what `tracked_paths` raises (no `.git`, a git failure)."""
    root = Path(tree_root)
    paths = tracked_paths(root)
    tracked = set(paths)
    basenames = {posixpath.basename(path) for path in paths}
    report = ReferenceReport(tree_root=root)
    for rel in paths:
        if not rel.endswith(_SCANNED_SUFFIX):
            continue
        file = root / rel
        if not file.is_file():
            continue
        text = file.read_bytes().decode("utf-8", errors="replace")
        report.scanned += 1
        report.references.extend(scan_text(rel, text, tracked, basenames))
    return report
