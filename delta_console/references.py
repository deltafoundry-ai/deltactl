"""Dangling citations and memory links in a tree's tracked Markdown: a report, never a gate.

A citation is checked against what git tracks, never against the disk.
"""

import posixpath
import re
from bisect import bisect_left
from dataclasses import dataclass, field
from pathlib import Path

from delta_console.assets import tracked_paths
from delta_console.promote_build import is_build_run_state

_SCANNED_SUFFIX = ".md"
_CITED_TREES = (".ai", "docs", "blueprints", "scaffold", "scripts", "modules")
_PATH_RE = re.compile(
    r"(?<![\w/.<>{}*$~-])((?:" + "|".join(re.escape(t) for t in _CITED_TREES) + r")/"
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


@dataclass
class Reference:
    source_file: str
    lineno: int
    kind: str  # "path", "name", "link" or "memory"
    target: str


@dataclass
class ReferenceReport:
    tree_root: Path
    references: list[Reference] = field(default_factory=list)
    scanned: int = 0

    def of_kind(self, *kinds: str) -> list[Reference]:
        return [reference for reference in self.references if reference.kind in kinds]

    def summary(self) -> str:
        dangling = self.of_kind("path", "name", "link")
        memory = self.of_kind("memory")
        return (
            f"{len(dangling)} dangling citation(s) to "
            f"{len({(r.kind, r.target) for r in dangling})} target(s) in "
            f"{len({r.source_file for r in dangling})} file(s); "
            f"{len(memory)} memory link(s) in {len({r.source_file for r in memory})} file(s)"
        )


def _dangling_path(path: str, tracked: set[str]) -> bool:
    """Whether a cited path is worth reporting: no placeholder, no run state, and not held."""
    if _PLACEHOLDER_RE.search(path) or is_build_run_state(path):
        return False
    if path.startswith(_GATE_RUNS_DIR) or path in tracked:
        return False
    # A module-relative shorthand is held as the tail of a tracked path.
    return not any(held.endswith("/" + path) for held in tracked)


def _dangling_name(name: str, basenames: set[str]) -> bool:
    if _PLACEHOLDER_RE.search(name) or _RUN_STATE_NAME_RE.fullmatch(name):
        return False
    return name not in basenames


def _dangling_link(source_file: str, target: str, tracked: set[str]) -> str | None:
    """The path a link's target resolves to, when the tree does not hold it."""
    target = target.partition("#")[0]
    if not target or _URL_SCHEME_RE.match(target):
        return None
    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(source_file), target))
    if resolved == "." or resolved in tracked:
        return None
    if any(held.startswith(resolved + "/") for held in tracked):
        return None
    return resolved


def scan_text(
    source_file: str, text: str, tracked: set[str], basenames: set[str]
) -> list[Reference]:
    """The dangling citations and the memory links of one file's text, in file order."""
    # Each rule reads the whole text by itself: a link's target that also reads as a cited path or
    # name is reported by both. The placeholder and run-state rules are those of paths and names.
    found = [
        (match.start(), "path", match[1])
        for match in _PATH_RE.finditer(text)
        if _dangling_path(match[1], tracked)
    ]
    found += [
        (match.start(), "name", match[1])
        for match in _NAME_RE.finditer(text)
        if _dangling_name(match[1], basenames)
    ]
    found += [
        (match.start(), "link", resolved)
        for match in _LINK_RE.finditer(text)
        if (resolved := _dangling_link(source_file, match[1], tracked)) is not None
    ]
    found += [(match.start(), "memory", match[1]) for match in _WIKILINK_RE.finditer(text)]

    newlines = [match.start() for match in re.finditer("\n", text)]
    return [
        Reference(source_file, bisect_left(newlines, offset) + 1, kind, target)
        for offset, kind, target in sorted(found)
    ]


def find_dangling(tree_root: Path) -> ReferenceReport:
    """Scan every tracked Markdown file of the repository rooted at `tree_root`."""
    tree_root = Path(tree_root)
    paths = tracked_paths(tree_root)
    tracked = set(paths)
    basenames = {posixpath.basename(path) for path in paths}
    report = ReferenceReport(tree_root)
    for rel in paths:
        if not rel.endswith(_SCANNED_SUFFIX):
            continue
        path = tree_root / rel
        # A link is no regular file: its target is scanned under its own name, if tracked.
        if path.is_symlink() or not path.is_file():
            continue
        text = path.read_bytes().decode("utf-8", errors="replace")
        report.scanned += 1
        report.references += scan_text(rel, text, tracked, basenames)
    return report
