"""The dangling-citation report (DeltaConsolePromote §4.5).

Report-only and `rich`-free. A tree's tracked Markdown is scanned for citations of files the tree
does not track: a cited path (`path`), a bare file name (`name`) and a Markdown link (`link`), each
checked against the TRACKED files, never the disk. Memory wikilinks (`memory`) are listed always:
memory is per-machine and never resolves in a tree. Placeholders and a build's run state, the
gate's run records included, are never reported. File reads and `tracked_paths` are the only I/O.
"""

from __future__ import annotations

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
    kind: str  # "path", "name", "link" or "memory"
    target: str


@dataclass
class ReferenceReport:
    tree_root: Path
    references: list[Reference] = field(default_factory=list)
    scanned: int = 0

    def of_kind(self, *kinds: str) -> list[Reference]:
        return [ref for ref in self.references if ref.kind in kinds]

    def summary(self) -> str:
        dangling = self.of_kind(*_DANGLING_KINDS)
        memory = self.of_kind("memory")
        targets = len({(ref.kind, ref.target) for ref in dangling})
        files = len({ref.source_file for ref in dangling})
        memory_files = len({ref.source_file for ref in memory})
        return (
            f"{len(dangling)} dangling citation(s) to {targets} target(s) in {files} file(s); "
            f"{len(memory)} memory link(s) in {memory_files} file(s)"
        )


# --------------------------------------------------------------------------------------------
# Classification
# --------------------------------------------------------------------------------------------


def _path_dangles(target: str, tracked: set[str]) -> bool:
    if _PLACEHOLDER_RE.search(target) or is_build_run_state(target):
        return False
    if target.startswith(_GATE_RUNS_DIR):
        return False
    if target in tracked:
        return False
    tail = "/" + target
    return not any(path.endswith(tail) for path in tracked)


def _name_dangles(target: str, basenames: set[str]) -> bool:
    if _PLACEHOLDER_RE.search(target) or _RUN_STATE_NAME_RE.fullmatch(target):
        return False
    return target not in basenames


def _link_dangling_target(source_file: str, raw: str, tracked: set[str]) -> str | None:
    """The resolved path of a dangling link, or None when the link is skipped or held."""
    target = raw.split("#", 1)[0]
    if not target or _URL_SCHEME_RE.match(target):
        return None
    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(source_file), target))
    if resolved == ".":
        return None
    if resolved in tracked:
        return None
    prefix = resolved + "/"
    if any(path.startswith(prefix) for path in tracked):
        return None
    return resolved


def scan_text(
    source_file: str, text: str, tracked: set[str], basenames: set[str]
) -> list[Reference]:
    """Every dangling citation and every memory link in `text`, in file order, 1-based lines."""
    found: list[tuple[int, str, str]] = []
    for match in _PATH_RE.finditer(text):
        target = match.group(1)
        if _path_dangles(target, tracked):
            found.append((match.start(1), "path", target))
    for match in _NAME_RE.finditer(text):
        target = match.group(1)
        if _name_dangles(target, basenames):
            found.append((match.start(1), "name", target))
    for match in _LINK_RE.finditer(text):
        resolved = _link_dangling_target(source_file, match.group(1), tracked)
        if resolved is not None:
            found.append((match.start(1), "link", resolved))
    for match in _WIKILINK_RE.finditer(text):
        found.append((match.start(1), "memory", match.group(1)))
    found.sort(key=lambda item: item[0])
    return [
        Reference(source_file, text.count("\n", 0, offset) + 1, kind, target)
        for offset, kind, target in found
    ]


def find_dangling(tree_root: Path) -> ReferenceReport:
    """Scan every tracked `.md` of `tree_root` present on disk against its tracked files."""
    root = Path(tree_root)
    paths = tracked_paths(root)
    tracked = set(paths)
    basenames = {posixpath.basename(path) for path in paths}
    report = ReferenceReport(root)
    for rel in paths:
        if not rel.endswith(_SCANNED_SUFFIX):
            continue
        file = root / rel
        if not file.is_file():
            continue
        text = file.read_text(encoding="utf-8", errors="replace")
        report.scanned += 1
        report.references.extend(scan_text(rel, text, tracked, basenames))
    return report
