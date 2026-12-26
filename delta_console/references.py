"""The dangling-citation report: Markdown citations to files a tree does not track, and the
machine-local memory wikilinks it holds.

Pure and `rich`-free; report-only, never a gate. Reading the tracked `.md` files and calling
`tracked_paths` are its only I/O.
"""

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

_DANGLING_KINDS = ("path", "name", "link")


@dataclass
class Reference:
    source_file: str
    lineno: int
    kind: str  # one of "path", "name", "link", "memory"
    target: str


@dataclass
class ReferenceReport:
    tree_root: Path
    references: list = field(default_factory=list)
    scanned: int = 0

    def of_kind(self, *kinds: str) -> list[Reference]:
        return [r for r in self.references if r.kind in kinds]

    def summary(self) -> str:
        dangling = self.of_kind(*_DANGLING_KINDS)
        memory = self.of_kind("memory")
        targets = {(r.kind, r.target) for r in dangling}
        cited_in = {r.source_file for r in dangling}
        memory_in = {r.source_file for r in memory}
        return (
            f"{len(dangling)} dangling citation(s) to {len(targets)} target(s) in "
            f"{len(cited_in)} file(s); {len(memory)} memory link(s) in {len(memory_in)} file(s)"
        )


def _is_tail_of_tracked(target: str, tracked: set[str]) -> bool:
    suffix = "/" + target
    return any(t.endswith(suffix) for t in tracked)


def _is_dir_of_tracked(resolved: str, tracked: set[str]) -> bool:
    prefix = resolved + "/"
    return any(t.startswith(prefix) for t in tracked)


def scan_text(
    source_file: str, text: str, tracked: set[str], basenames: set[str]
) -> list[Reference]:
    """The dangling citations and memory links of one file, in file offset order."""
    found: list[tuple[int, Reference]] = []

    def add(offset: int, kind: str, target: str) -> None:
        lineno = text.count("\n", 0, offset) + 1
        found.append((offset, Reference(source_file, lineno, kind, target)))

    for match in _PATH_RE.finditer(text):
        target = match.group(1)
        if _PLACEHOLDER_RE.search(target):
            continue
        if is_build_run_state(target) or target.startswith(_GATE_RUNS_DIR):
            continue
        if target in tracked or _is_tail_of_tracked(target, tracked):
            continue
        add(match.start(1), "path", target)

    for match in _NAME_RE.finditer(text):
        target = match.group(1)
        if _PLACEHOLDER_RE.search(target) or _RUN_STATE_NAME_RE.fullmatch(target):
            continue
        if target in basenames:
            continue
        add(match.start(1), "name", target)

    for match in _LINK_RE.finditer(text):
        target = match.group(1).split("#", 1)[0]
        if not target or _URL_SCHEME_RE.match(target):
            continue
        resolved = posixpath.normpath(posixpath.join(posixpath.dirname(source_file), target))
        if resolved == ".":
            continue
        if resolved in tracked or _is_dir_of_tracked(resolved, tracked):
            continue
        add(match.start(1), "link", resolved)

    for match in _WIKILINK_RE.finditer(text):
        add(match.start(), "memory", match.group(1))

    found.sort(key=lambda item: item[0])
    return [ref for _offset, ref in found]


def find_dangling(tree_root: Path) -> ReferenceReport:
    """Scan every tracked `.md` file of `tree_root` that is also on disk."""
    tree_root = Path(tree_root)
    tracked_list = tracked_paths(tree_root)
    tracked = set(tracked_list)
    basenames = {posixpath.basename(p) for p in tracked_list}
    report = ReferenceReport(tree_root=tree_root)
    for rel in tracked_list:
        if not rel.endswith(_SCANNED_SUFFIX):
            continue
        path = tree_root / rel
        if not path.is_file():
            continue
        content = path.read_text(encoding="utf-8", errors="replace")
        report.scanned += 1
        report.references.extend(scan_text(rel, content, tracked, basenames))
    return report
