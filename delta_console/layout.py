"""The directive layout and its check (DeltaConsoleCore §4.8).

Each directive's contract declares the files it owns (§8.1) and the names it imports from other
directives (§8.2). This module reads those declarations, lists a build's files, and reports every
file under an owned root that no directive owns (coverage) and every import of another directive's
file its §8.2 does not list (the boundary).
"""

from __future__ import annotations

import ast
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from delta_console.build_records import satellite_root

_HEADING_RE = re.compile(r"^(#{2,4})\s+(\d+(?:\.\d+)*)")
_ANY_HEADING_RE = re.compile(r"^(#{1,6})\s")
_OPEN_FENCE_RE = re.compile(r"^\s*```[\w-]*\s*$")
_CLOSE_FENCE_RE = re.compile(r"^\s*```\s*$")

_DIRECTIVES_DIR = ".ai/_directives"
_CONTRACT_SUFFIX = ".contract.md"
_GIT_TIMEOUT = 30


# --------------------------------------------------------------------------------------------
# Contract parsing
# --------------------------------------------------------------------------------------------


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" \t"))


def fenced_block(contract_text: str, section: str) -> list[str] | None:
    """The first fenced block under the heading whose id is `section`; None with no such heading."""
    lines = contract_text.splitlines()
    in_fence = False
    start = None
    level = 0
    for index, line in enumerate(lines):
        if in_fence:
            if _CLOSE_FENCE_RE.match(line):
                in_fence = False
            continue
        if _OPEN_FENCE_RE.match(line):
            in_fence = True
            continue
        match = _HEADING_RE.match(line)
        if match and match.group(2) == section:
            start = index + 1
            level = len(match.group(1))
            break
    if start is None:
        return None

    for index in range(start, len(lines)):
        line = lines[index]
        heading = _ANY_HEADING_RE.match(line)
        if heading and len(heading.group(1)) <= level:
            break
        if _OPEN_FENCE_RE.match(line):
            strip = _indent(line)
            block: list[str] = []
            for inner in lines[index + 1 :]:
                if _CLOSE_FENCE_RE.match(inner):
                    break
                block.append(inner[min(strip, _indent(inner)) :])
            return block
    raise ValueError(f"§{section} has no fenced block")


def owned_paths(contract_text: str) -> list[str] | None:
    """The paths a contract's §8.1 owns; None when it has no §8.1."""
    block = fenced_block(contract_text, "8.1")
    if block is None:
        return None
    paths: list[str] = []
    for line in block:
        if not line.strip():
            continue
        path = re.split(r"\s#", line, maxsplit=1)[0].strip()
        if path:
            paths.append(path)
    return paths


def consumed_names(contract_text: str) -> list[tuple[str, str | None]] | None:
    """The `(module, name)` pairs a contract's §8.2 imports; None when it has no §8.2."""
    block = fenced_block(contract_text, "8.2")
    if block is None:
        return None
    names: list[tuple[str, str | None]] = []
    for number, line in enumerate(block, start=1):
        if not line.strip():
            continue
        code = line.split("  #", 1)[0].strip()
        error = ValueError(f"§8.2 line {number} is not one absolute import: {line!r}")
        try:
            tree = ast.parse(code)
        except SyntaxError:
            raise error from None
        if len(tree.body) != 1:
            raise error
        node = tree.body[0]
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.extend((node.module, alias.name) for alias in node.names)
        elif isinstance(node, ast.Import):
            names.extend((alias.name, None) for alias in node.names)
        else:
            raise error
    return names


@dataclass(frozen=True)
class Layout:
    """Who owns each declared path, and what each directive may import from the others."""

    owners: dict[str, str] = field(default_factory=dict)
    consumes: dict[str, frozenset[tuple[str, str | None]]] = field(default_factory=dict)

    def owner_of(self, path: str) -> str | None:
        """The stem owning `path` exactly, else the one owning a directory it sits under."""
        if path in self.owners:
            return self.owners[path]
        best: str | None = None
        for owned in self.owners:
            if owned.endswith("/") and path.startswith(owned):
                if best is None or len(owned) > len(best):
                    best = owned
        return None if best is None else self.owners[best]

    @property
    def roots(self) -> set[str]:
        """The top-level directory of every owned path that has one, with its trailing `/`."""
        return {path.split("/", 1)[0] + "/" for path in self.owners if "/" in path}


def read_layout(contracts: dict[str, str]) -> Layout:
    """The layout of `stem -> contract text`; ValueError when two stems own one path."""
    owners: dict[str, str] = {}
    consumes: dict[str, frozenset[tuple[str, str | None]]] = {}
    for stem in sorted(contracts):
        text = contracts[stem]
        for path in owned_paths(text) or []:
            if path in owners:
                if owners[path] != stem:
                    raise ValueError(f"{path} is owned by both {owners[path]} and {stem}")
                continue
            for owned, owner in owners.items():
                if owner == stem:
                    continue
                if owned.endswith("/") and path.startswith(owned):
                    raise ValueError(f"{path} is owned by both {owner} and {stem}")
                if path.endswith("/") and owned.startswith(path):
                    raise ValueError(f"{owned} is owned by both {owner} and {stem}")
            owners[path] = stem
        names = consumed_names(text)
        if names is not None:
            consumes[stem] = frozenset(names)
    return Layout(owners=owners, consumes=consumes)


# --------------------------------------------------------------------------------------------
# A build's files and the two checks
# --------------------------------------------------------------------------------------------


def _ls_files(tree: Path | str, *flags: str) -> list[str]:
    result = subprocess.run(
        ["git", "ls-files", "-z", *flags],
        cwd=tree,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT,
    )
    if result.returncode != 0:
        raise RuntimeError(f"git ls-files failed in {tree}: {result.stderr.strip()}")
    return [item for item in result.stdout.split("\0") if item]


def tracked_files(tree: Path | str) -> list[str]:
    """Every file git tracks in `tree`."""
    return _ls_files(tree)


def layout_files(tree: Path | str) -> list[str]:
    """Every tracked file and every untracked one git does not ignore, sorted."""
    return sorted(set(_ls_files(tree, "--cached", "--others", "--exclude-standard")))


def coverage_violations(layout: Layout, tracked: list[str]) -> list[str]:
    """Each file under an owned root that no directive's §8.1 owns."""
    roots = layout.roots
    violations = [
        f"{path}: no directive's §8.1 owns it"
        for path in tracked
        if any(path.startswith(root) for root in roots) and layout.owner_of(path) is None
    ]
    return sorted(violations)


def _module_file(module: str, files: set[str], base: str = "") -> str | None:
    """The tracked file a dotted module reaches from `base` (the tree's root by default)."""
    stem = module.replace(".", "/")
    prefix = f"{base}/" if base else ""
    for candidate in (f"{prefix}{stem}.py", f"{prefix}{stem}/__init__.py"):
        if candidate in files:
            return candidate
    return None


def _absolute_module(path: str, node: ast.ImportFrom) -> str:
    """The dotted module an `ImportFrom` names, a relative one resolved from the importer's path."""
    if node.level == 0:
        return node.module or ""
    parts = path.split("/")[:-1]
    keep = len(parts) - (node.level - 1)
    base = parts[: max(keep, 0)]
    if node.module:
        base = base + [node.module]
    return ".".join(base)


def boundary_violations(tree: Path | str, layout: Layout, tracked: list[str]) -> list[str]:
    """Each import of another directive's file that the importer's §8.2 does not list."""
    tree = Path(tree)
    files = set(tracked)
    found: list[tuple[str, int, str]] = []
    for path in sorted(files):
        if not path.endswith(".py"):
            continue
        stem = layout.owner_of(path)
        if stem is None:
            continue
        source = tree / path
        if not source.is_file():
            continue
        try:
            module_tree = ast.parse(source.read_bytes(), filename=path)
        except (SyntaxError, ValueError) as exc:
            found.append((path, 0, f"{path}: does not parse: {exc}"))
            continue
        allowed = layout.consumes.get(stem, frozenset())
        importer_dir = path.rsplit("/", 1)[0] if "/" in path else ""

        def check(lineno: int, module: str, reached: str | None, key, text: str) -> None:
            if reached is None:
                beside = _module_file(module, files, importer_dir) if importer_dir else None
                if beside is not None and layout.owner_of(beside) is not None:
                    dotted = beside[: -len(".py")].replace("/", ".")
                    found.append(
                        (
                            path,
                            lineno,
                            f"{path}:{lineno}: {module} resolves only beside the importer; "
                            f"import it as {dotted}",
                        )
                    )
                return
            owner = layout.owner_of(reached)
            if owner is None or owner == stem or key in allowed:
                return
            found.append(
                (path, lineno, f"{path}:{lineno}: {text} reaches {owner}; {stem}'s §8.2 does not list it")
            )

        for node in ast.walk(module_tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    module = alias.name
                    check(
                        node.lineno,
                        module,
                        _module_file(module, files),
                        (module, None),
                        f"import {module}",
                    )
            elif isinstance(node, ast.ImportFrom):
                module = _absolute_module(path, node)
                if not module:
                    continue
                module_reached = _module_file(module, files)
                if module_reached is None and not any(
                    alias.name != "*" and _module_file(f"{module}.{alias.name}", files)
                    for alias in node.names
                ):
                    check(node.lineno, module, None, None, "")
                    continue
                for alias in node.names:
                    name = alias.name
                    submodule = (
                        _module_file(f"{module}.{name}", files) if name != "*" else None
                    )
                    check(
                        node.lineno,
                        module,
                        submodule or module_reached,
                        (module, name),
                        f"from {module} import {name}",
                    )
    found.sort(key=lambda item: (item[0], item[1]))
    return [text for _, _, text in found]


# --------------------------------------------------------------------------------------------
# Where the contracts come from, and the check
# --------------------------------------------------------------------------------------------


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"git {' '.join(args)} failed in {cwd} (exit {result.returncode}): "
            f"{result.stderr.strip()}"
        )
    return result.stdout


def plan_source_commit(build_dir: Path) -> str | None:
    """The `Source-Commit` trailer of the build's newest `plan: ` commit that carries one."""
    output = _git(
        Path(build_dir),
        "log",
        "--format=%x1e%s%x1f%(trailers:key=Source-Commit,valueonly)",
        "HEAD",
    )
    for record in output.split("\x1e"):
        subject, _, trailer = record.partition("\x1f")
        if not subject.startswith("plan: "):
            continue
        values = [value.strip() for value in trailer.splitlines() if value.strip()]
        if values:
            return values[0]
    return None


def layout_source(build_dir: Path, framework_root: Path) -> tuple[Path, str | None]:
    """The repository holding the build's directives, and the commit to read them at."""
    satellite = satellite_root(build_dir)
    repo = Path(satellite) if satellite is not None else Path(framework_root)
    return repo, plan_source_commit(build_dir)


def read_contracts(repo: Path, commit: str | None) -> dict[str, str]:
    """`stem -> contract text` of `.ai/_directives/*.contract.md`, at `commit` or the working tree."""
    repo = Path(repo)
    contracts: dict[str, str] = {}
    if commit is not None:
        listing = _git(repo, "ls-tree", "--name-only", commit, f"{_DIRECTIVES_DIR}/")
        for path in listing.splitlines():
            parent, _, name = path.strip().rpartition("/")
            if parent != _DIRECTIVES_DIR or not name.endswith(_CONTRACT_SUFFIX):
                continue
            contracts[name[: -len(_CONTRACT_SUFFIX)]] = _git(repo, "show", f"{commit}:{path.strip()}")
        return contracts
    directory = repo / _DIRECTIVES_DIR
    if directory.is_dir():
        for path in sorted(directory.glob(f"*{_CONTRACT_SUFFIX}")):
            if path.is_file():
                contracts[path.name[: -len(_CONTRACT_SUFFIX)]] = path.read_text(encoding="utf-8")
    return contracts


@dataclass
class LayoutResult:
    """What `check_layout` read and found."""

    source: str
    directives: list[str] = field(default_factory=list)
    owned: int = 0
    violations: list[str] = field(default_factory=list)


def check_layout(build_dir: Path, framework_root: Path) -> LayoutResult:
    """The build's tracked files checked against its directives' declared layout."""
    repo, commit = layout_source(build_dir, framework_root)
    contracts = read_contracts(repo, commit)
    layout = read_layout(contracts)
    tracked = tracked_files(build_dir)
    violations = coverage_violations(layout, tracked) + boundary_violations(
        build_dir, layout, tracked
    )
    source = f"{repo} at {commit[:12]}" if commit is not None else f"{repo} (working tree)"
    return LayoutResult(
        source=source,
        directives=sorted(set(layout.owners.values())),
        owned=len(layout.owners),
        violations=violations,
    )
