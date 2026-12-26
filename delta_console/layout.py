"""The directive layout: who owns which file, and which cross-directive imports are declared.

A directive's contract holds §8.1 (the files it owns) and §8.2 (the names it consumes from other
directives). `check_layout` reads those from the source repository's contracts and holds a build's
tree to them. This module reads files and runs `git`; it imports no factory Python.
"""

import ast
import posixpath
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from delta_console.build_records import satellite_root

_TARGET_HEADING_RE = re.compile(r"^(#{2,4})\s+(\d+(?:\.\d+)*)")
_ANY_HEADING_RE = re.compile(r"^(#{1,6})\s")
_OPEN_FENCE_RE = re.compile(r"^\s*```[\w-]*\s*$")
_CLOSE_FENCE_RE = re.compile(r"^\s*```\s*$")
_GIT_TIMEOUT = 30
_DIRECTIVES_DIR = ".ai/_directives"
_CONTRACT_SUFFIX = ".contract.md"


# ---------------------------------------------------------------------------------------------
# Reading a contract
# ---------------------------------------------------------------------------------------------


def fenced_block(contract_text: str, section: str) -> list[str] | None:
    lines = contract_text.splitlines()
    heading_at = None
    level = 0
    in_fence = False
    for index, line in enumerate(lines):
        if in_fence:
            if _CLOSE_FENCE_RE.match(line):
                in_fence = False
            continue
        if line.lstrip().startswith("```"):
            in_fence = True
            continue
        match = _TARGET_HEADING_RE.match(line)
        if match and match.group(2) == section:
            heading_at = index
            level = len(match.group(1))
            break
    if heading_at is None:
        return None

    block_start = None
    indent = ""
    collected: list[str] = []
    in_fence = False
    for line in lines[heading_at + 1 :]:
        if in_fence:
            if _CLOSE_FENCE_RE.match(line):
                return collected
            if line.startswith(indent):
                collected.append(line[len(indent) :])
            else:
                collected.append(line.lstrip())
            continue
        heading = _ANY_HEADING_RE.match(line)
        if heading and len(heading.group(1)) <= level:
            break
        if _OPEN_FENCE_RE.match(line):
            in_fence = True
            block_start = True
            indent = line[: len(line) - len(line.lstrip())]
    if block_start and in_fence:
        return collected  # an unclosed fence runs to the end of its section
    raise ValueError(f"§{section} has no fenced block")


def owned_paths(contract_text: str) -> list[str] | None:
    block = fenced_block(contract_text, "8.1")
    if block is None:
        return None
    paths = []
    for line in block:
        path = re.split(r"\s#", line, maxsplit=1)[0].strip()
        if path:
            paths.append(path)
    return paths


def consumed_names(contract_text: str) -> list[tuple[str, str | None]] | None:
    block = fenced_block(contract_text, "8.2")
    if block is None:
        return None
    names: list[tuple[str, str | None]] = []
    for number, line in enumerate(block, start=1):
        text = line.split("  #", 1)[0].strip()
        if not text:
            continue
        try:
            body = ast.parse(text).body
        except (SyntaxError, ValueError):
            raise ValueError(f"§8.2 line {number} is not one absolute import: {line!r}") from None
        if len(body) == 1 and isinstance(body[0], ast.ImportFrom) and body[0].level == 0:
            node = body[0]
            names.extend((node.module, alias.name) for alias in node.names)
        elif len(body) == 1 and isinstance(body[0], ast.Import):
            names.extend((alias.name, None) for alias in body[0].names)
        else:
            raise ValueError(f"§8.2 line {number} is not one absolute import: {line!r}")
    return names


# ---------------------------------------------------------------------------------------------
# The layout
# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Layout:
    owners: dict[str, str]
    consumes: dict[str, frozenset[tuple[str, str | None]]]

    def owner_of(self, path: str) -> str | None:
        if path in self.owners:
            return self.owners[path]
        best = None
        for owned, stem in self.owners.items():
            if owned.endswith("/") and path.startswith(owned):
                if best is None or len(owned) > len(best):
                    best = owned
        return self.owners[best] if best is not None else None

    @property
    def roots(self) -> set[str]:
        return {path.split("/", 1)[0] + "/" for path in self.owners if "/" in path}


def read_layout(contracts: dict[str, str]) -> Layout:
    owners: dict[str, str] = {}
    consumes: dict[str, frozenset[tuple[str, str | None]]] = {}
    for stem in sorted(contracts):
        text = contracts[stem]
        for path in owned_paths(text) or []:
            _claim(owners, path, stem)
        consumes[stem] = frozenset(consumed_names(text) or [])
    return Layout(owners=owners, consumes=consumes)


def _claim(owners: dict[str, str], path: str, stem: str) -> None:
    if path.endswith("/"):
        for other, holder in owners.items():
            if holder != stem and other.startswith(path):
                raise ValueError(f"{other} is owned by both {holder} and {stem}")
        for other, holder in owners.items():
            if holder != stem and other.endswith("/") and path.startswith(other):
                raise ValueError(f"{path} is owned by both {holder} and {stem}")
    else:
        for other, holder in owners.items():
            if holder == stem:
                continue
            if other == path or (other.endswith("/") and path.startswith(other)):
                raise ValueError(f"{path} is owned by both {holder} and {stem}")
    owners.setdefault(path, stem)


# ---------------------------------------------------------------------------------------------
# Git file queries
# ---------------------------------------------------------------------------------------------


def _ls_files(tree: Path, *flags: str) -> list[str]:
    result = subprocess.run(
        ["git", "ls-files", "-z", *flags],
        cwd=tree,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=_GIT_TIMEOUT,
    )
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git ls-files failed in {tree}: {stderr}")
    return [
        name for name in result.stdout.decode("utf-8", errors="replace").split("\0") if name
    ]


def tracked_files(tree: Path) -> list[str]:
    return _ls_files(tree)


def layout_files(tree: Path) -> list[str]:
    return sorted(set(_ls_files(tree, "--cached", "--others", "--exclude-standard")))


# ---------------------------------------------------------------------------------------------
# Violations
# ---------------------------------------------------------------------------------------------


def coverage_violations(layout: Layout, tracked: list[str]) -> list[str]:
    roots = tuple(layout.roots)
    missing = sorted(
        path for path in tracked if path.startswith(roots) and layout.owner_of(path) is None
    )
    return [f"{path}: no directive's §8.1 owns it" for path in missing]


def _module_file(module: str, files: set[str]) -> str | None:
    base = module.replace(".", "/")
    for candidate in (f"{base}.py", f"{base}/__init__.py"):
        if candidate in files:
            return candidate
    return None


def _beside_file(module: str, directory: str, files: set[str]) -> str | None:
    base = module.replace(".", "/")
    prefix = f"{directory}/" if directory else ""
    for candidate in (f"{prefix}{base}.py", f"{prefix}{base}/__init__.py"):
        if candidate in files:
            return candidate
    return None


def _absolute_module(path: str, node: ast.ImportFrom) -> str | None:
    parts = [part for part in posixpath.dirname(path).split("/") if part]
    drop = node.level - 1
    if drop > len(parts):
        return None
    parts = parts[: len(parts) - drop]
    if node.module:
        parts.append(node.module)
    return ".".join(parts) if parts else None


def boundary_violations(tree: Path, layout: Layout, tracked: list[str]) -> list[str]:
    files = set(tracked)
    found: list[tuple[str, int, str]] = []
    for path in tracked:
        if not path.endswith(".py"):
            continue
        stem = layout.owner_of(path)
        if stem is None:
            continue
        source_path = tree / path
        if not source_path.is_file():
            continue
        try:
            module_tree = ast.parse(source_path.read_text(encoding="utf-8"))
        except (SyntaxError, ValueError) as exc:
            found.append((path, 0, f"{path}: does not parse: {exc}"))
            continue
        consumed = layout.consumes.get(stem, frozenset())
        directory = posixpath.dirname(path)
        for node in ast.walk(module_tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    _check_import(
                        found, layout, files, consumed, stem, path, node.lineno,
                        directory, alias.name, None, relative=False,
                    )
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    module = _absolute_module(path, node)
                    if module is None:
                        continue
                else:
                    module = node.module
                for alias in node.names:
                    _check_import(
                        found, layout, files, consumed, stem, path, node.lineno,
                        directory, module, alias.name, relative=bool(node.level),
                    )
    found.sort(key=lambda item: (item[0], item[1]))
    return [message for _, _, message in found]


def _check_import(
    found, layout, files, consumed, stem, path, lineno, directory, module, name, *, relative
) -> None:
    target = None
    if name is not None and name != "*":
        target = _module_file(f"{module}.{name}", files)
    if target is None:
        target = _module_file(module, files)
    if target is None:
        if not relative:
            beside = _beside_file(module, directory, files)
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
    owner = layout.owner_of(target)
    if owner is None or owner == stem:
        return
    if (module, name) in consumed:
        return
    if name is None:
        message = f"{path}:{lineno}: import {module} reaches {owner}; {stem}'s §8.2 does not list it"
    else:
        message = (
            f"{path}:{lineno}: from {module} import {name} reaches {owner}; "
            f"{stem}'s §8.2 does not list it"
        )
    found.append((path, lineno, message))


# ---------------------------------------------------------------------------------------------
# Where the contracts come from
# ---------------------------------------------------------------------------------------------


def plan_source_commit(build_dir: Path) -> str | None:
    result = subprocess.run(
        ["git", "log", "--format=%x1e%s%x1f%(trailers:key=Source-Commit,valueonly)", "HEAD"],
        cwd=build_dir,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr)
    for entry in result.stdout.split("\x1e"):
        subject, _, trailer = entry.partition("\x1f")
        if not subject.startswith("plan: "):
            continue
        for value in trailer.splitlines():
            if value.strip():
                return value.strip()
    return None


def layout_source(build_dir: Path, framework_root: Path) -> tuple[Path, str | None]:
    satellite = satellite_root(build_dir)
    if satellite is not None:
        return satellite, plan_source_commit(build_dir)
    return framework_root, plan_source_commit(build_dir)


def read_contracts(repo: Path, commit: str | None) -> dict[str, str]:
    contracts: dict[str, str] = {}
    if commit:
        listing = subprocess.run(
            ["git", "ls-tree", "--name-only", commit, f"{_DIRECTIVES_DIR}/"],
            cwd=repo,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT,
        )
        if listing.returncode != 0:
            raise RuntimeError(listing.stderr)
        for name in listing.stdout.splitlines():
            if posixpath.dirname(name) != _DIRECTIVES_DIR or not name.endswith(_CONTRACT_SUFFIX):
                continue
            shown = subprocess.run(
                ["git", "show", f"{commit}:{name}"],
                cwd=repo,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=_GIT_TIMEOUT,
            )
            if shown.returncode != 0:
                raise RuntimeError(shown.stderr)
            contracts[posixpath.basename(name)[: -len(_CONTRACT_SUFFIX)]] = shown.stdout
        return contracts
    directory = repo / _DIRECTIVES_DIR
    if directory.is_dir():
        for path in sorted(directory.glob(f"*{_CONTRACT_SUFFIX}")):
            if path.is_file():
                contracts[path.name[: -len(_CONTRACT_SUFFIX)]] = path.read_text(encoding="utf-8")
    return contracts


# ---------------------------------------------------------------------------------------------
# The check
# ---------------------------------------------------------------------------------------------


@dataclass
class LayoutResult:
    source: str
    directives: list[str]
    owned: int
    violations: list[str]


def check_layout(build_dir: Path, framework_root: Path) -> LayoutResult:
    repo, commit = layout_source(build_dir, framework_root)
    contracts = read_contracts(repo, commit)
    layout = read_layout(contracts)
    tracked = tracked_files(build_dir)
    violations = coverage_violations(layout, tracked) + boundary_violations(
        build_dir, layout, tracked
    )
    source = f"{repo} at {commit[:12]}" if commit else f"{repo} (working tree)"
    return LayoutResult(
        source=source,
        directives=sorted(
            stem for stem, text in contracts.items() if owned_paths(text) is not None
        ),
        owned=len(layout.owners),
        violations=violations,
    )
