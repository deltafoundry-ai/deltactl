"""The directive layout: the files each directive owns, what it may import, and the check of both.

Everything comes from the contracts' §8.1 and §8.2 blocks. Sources are parsed, never imported.
"""

import ast
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from delta_console.build_records import satellite_root

DIRECTIVES_DIR = ".ai/_directives"
_CONTRACT_SUFFIX = ".contract.md"

_SECTION_RE = re.compile(r"^(#{2,4})\s+(\d+(?:\.\d+)*)")
_HEADING_RE = re.compile(r"^(#{1,6})\s")
_FENCE_OPEN_RE = re.compile(r"^\s*```[\w-]*\s*$")
_FENCE_CLOSE_RE = re.compile(r"^\s*```\s*$")


# --- Contract parsers ----------------------------------------------------------------------------


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def fenced_block(contract_text: str, section: str) -> list[str] | None:
    """The first fenced block under the heading numbered `section`; None with no such heading."""
    lines = iter(contract_text.splitlines())
    fenced = False
    level = 0
    for line in lines:
        if fenced:
            fenced = not _FENCE_CLOSE_RE.match(line)
        elif _FENCE_OPEN_RE.match(line):
            fenced = True
        else:
            heading = _SECTION_RE.match(line)
            if heading and heading[2] == section:
                level = len(heading[1])
                break
    else:
        return None

    for line in lines:
        if _FENCE_OPEN_RE.match(line):
            indent = _indent(line)
            block = []
            for inner in lines:
                if _FENCE_CLOSE_RE.match(inner):
                    break
                block.append(inner[min(indent, _indent(inner)) :])
            return block
        heading = _HEADING_RE.match(line)
        if heading and len(heading[1]) <= level:
            break
    raise ValueError(f"§{section} has no fenced block")


def owned_paths(contract_text: str) -> list[str] | None:
    """The paths of §8.1; a path ending in `/` owns everything under it. None with no §8.1."""
    block = fenced_block(contract_text, "8.1")
    if block is None:
        return None
    paths = (re.split(r"\s#", line, maxsplit=1)[0].strip() for line in block)
    return [path for path in paths if path]


def consumed_names(contract_text: str) -> list[tuple[str, str | None]] | None:
    """The `(module, name)` pairs of §8.2, `name` None for `import module`. None with no §8.2."""
    block = fenced_block(contract_text, "8.2")
    if block is None:
        return None
    names: list[tuple[str, str | None]] = []
    for number, line in enumerate(block, 1):
        if not line.strip():
            continue
        try:
            body = ast.parse(line.split("  #", 1)[0]).body
        except (SyntaxError, ValueError):
            body = []
        statement = body[0] if len(body) == 1 else None
        if isinstance(statement, ast.ImportFrom) and statement.level == 0:
            names += [(statement.module, alias.name) for alias in statement.names]
        elif isinstance(statement, ast.Import):
            names += [(alias.name, None) for alias in statement.names]
        else:
            raise ValueError(f"§8.2 line {number} is not one absolute import: {line!r}")
    return names


# --- The layout ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Layout:
    owners: dict[str, str]  # a path, or a directory prefix ending "/", -> directive stem
    consumes: dict[str, frozenset[tuple[str, str | None]]]  # stem -> what it may import

    def owner_of(self, path: str) -> str | None:
        if path in self.owners:
            return self.owners[path]
        return next(
            (stem for prefix, stem in self.owners.items() if _is_under(path, prefix)), None
        )

    @property
    def roots(self) -> set[str]:
        return {path.split("/", 1)[0] + "/" for path in self.owners if "/" in path}


def _is_under(path: str, prefix: str) -> bool:
    return prefix.endswith("/") and path.startswith(prefix)


def read_layout(contracts: dict[str, str]) -> Layout:
    """The layout of `{stem: contract text}`; `ValueError` when two stems claim one path."""
    owners: dict[str, str] = {}
    consumes: dict[str, frozenset[tuple[str, str | None]]] = {}
    for stem in sorted(contracts):
        for path in owned_paths(contracts[stem]) or []:
            for other, first in owners.items():
                if first == stem:
                    continue
                if path == other or _is_under(path, other):
                    raise ValueError(f"{path} is owned by both {first} and {stem}")
                if _is_under(other, path):
                    raise ValueError(f"{other} is owned by both {first} and {stem}")
            owners[path] = stem
        consumes[stem] = frozenset(consumed_names(contracts[stem]) or [])
    return Layout(owners, consumes)


# --- Git trees and contracts ---------------------------------------------------------------------


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, timeout=30
    )
    if result.returncode != 0:
        error = result.stderr.decode(errors="replace").strip()
        raise RuntimeError(f"git {args[0]} failed in {cwd}: {error}")
    return result.stdout.decode("utf-8", "surrogateescape")


def tracked_files(tree: Path) -> list[str]:
    return [name for name in _git(tree, "ls-files", "-z").split("\0") if name]


def layout_files(tree: Path) -> list[str]:
    """The tracked files and the untracked ones git does not ignore."""
    listing = _git(tree, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    return sorted({name for name in listing.split("\0") if name})


def plan_source_commit(build_dir: Path) -> str | None:
    """The `Source-Commit` of the newest `plan: ` commit that carries one, or None."""
    log = _git(
        build_dir, "log", "--format=%x1e%s%x1f%(trailers:key=Source-Commit,valueonly)", "HEAD"
    )
    for entry in log.split("\x1e"):
        subject, _, values = entry.partition("\x1f")
        found = [value.strip() for value in values.splitlines() if value.strip()]
        # A hand-edit with no trailer names no source: an older plan commit still does.
        if subject.startswith("plan: ") and found:
            return found[0]
    return None


def layout_source(build_dir: Path, framework_root: Path) -> tuple[Path, str | None]:
    """The repository holding the build's directives, and the commit it was planned from."""
    satellite = satellite_root(build_dir)
    repo = framework_root if satellite is None else satellite
    return repo, plan_source_commit(build_dir)


def read_contracts(repo: Path, commit: str | None) -> dict[str, str]:
    """`{stem: text}` of the contracts at `commit`, or in the working tree with no commit."""
    if commit is None:
        paths = (repo / DIRECTIVES_DIR).glob(f"*{_CONTRACT_SUFFIX}")
        return {
            path.name.removesuffix(_CONTRACT_SUFFIX): path.read_text(encoding="utf-8")
            for path in sorted(paths)
            if path.is_file()
        }
    listing = _git(repo, "ls-tree", "--name-only", commit, f"{DIRECTIVES_DIR}/")
    return {
        PurePosixPath(name).name.removesuffix(_CONTRACT_SUFFIX): _git(
            repo, "show", f"{commit}:{name}"
        )
        for name in listing.splitlines()
        if name.endswith(_CONTRACT_SUFFIX)
    }


# --- Coverage and boundaries ---------------------------------------------------------------------


def coverage_violations(layout: Layout, tracked: list[str]) -> list[str]:
    """Each file under a layout root that no directive owns."""
    roots = tuple(layout.roots)
    return [
        f"{path}: no directive's §8.1 owns it"
        for path in sorted(set(tracked))
        if path.startswith(roots) and layout.owner_of(path) is None
    ]


def _module_file(module: str, files: set[str]) -> str | None:
    """The file of the dotted `module`, looked up from the tree's root."""
    base = module.replace(".", "/")
    return next((p for p in (f"{base}.py", f"{base}/__init__.py") if p in files), None)


def _imports(node: ast.AST, package: list[str]) -> list[tuple[str, str | None, bool]]:
    """`(absolute module, name or None, written relative)` of each import `node` makes."""
    if isinstance(node, ast.Import):
        return [(alias.name, None, False) for alias in node.names]
    if not isinstance(node, ast.ImportFrom):
        return []
    module = node.module or ""
    if node.level:
        base = package[: max(len(package) - (node.level - 1), 0)]
        module = ".".join([*base, module] if module else base)
    return [(module, alias.name, node.level > 0) for alias in node.names]


def boundary_violations(tree: Path, layout: Layout, tracked: list[str]) -> list[str]:
    """Each import, in an owned file, of another directive's code that §8.2 does not list."""
    files = set(tracked)
    found: list[tuple[str, int, str]] = []  # (path, line, message)
    for path in sorted(files):
        stem = layout.owner_of(path)
        if stem is None or not path.endswith(".py") or not (tree / path).is_file():
            continue
        try:
            parsed = ast.parse((tree / path).read_bytes(), filename=path)
        except (SyntaxError, ValueError) as exc:
            found.append((path, 0, f"{path}: does not parse: {exc}"))
            continue
        package = path.split("/")[:-1]
        allowed = layout.consumes.get(stem, frozenset())
        for node in ast.walk(parsed):
            for module, name, relative in _imports(node, package):
                target = None
                if name not in (None, "*"):  # `from m import n` of a submodule n
                    target = _module_file(f"{module}.{name}" if module else name, files)
                target = target or _module_file(module, files)
                where = f"{path}:{getattr(node, 'lineno', 0)}:"
                if target is None:
                    if relative or not package:
                        continue
                    beside = ".".join([*package, module])
                    local = _module_file(beside, files)
                    if local is not None and layout.owner_of(local) is not None:
                        message = (
                            f"{where} {module} resolves only beside the importer; "
                            f"import it as {beside}"
                        )
                        found.append((path, node.lineno, message))
                    continue
                owner = layout.owner_of(target)
                if owner is None or owner == stem or (module, name) in allowed:
                    continue
                written = f"import {module}" if name is None else f"from {module} import {name}"
                message = f"{where} {written} reaches {owner}; {stem}'s §8.2 does not list it"
                found.append((path, node.lineno, message))
    found.sort(key=lambda violation: violation[:2])
    return list(dict.fromkeys(message for _, _, message in found))


# --- The whole check -----------------------------------------------------------------------------


@dataclass
class LayoutResult:
    source: str
    directives: list[str]  # the stems that declare §8.1
    owned: int
    violations: list[str]


def check_layout(build_dir: Path, framework_root: Path) -> LayoutResult:
    """Hold the build's tracked files to the layout of the directives it was planned from."""
    repo, commit = layout_source(build_dir, framework_root)
    contracts = read_contracts(repo, commit)
    layout = read_layout(contracts)
    tracked = tracked_files(build_dir)
    return LayoutResult(
        source=f"{repo} at {commit[:12]}" if commit else f"{repo} (working tree)",
        directives=sorted(s for s, text in contracts.items() if owned_paths(text) is not None),
        owned=len(layout.owners),
        violations=coverage_violations(layout, tracked)
        + boundary_violations(build_dir, layout, tracked),
    )
