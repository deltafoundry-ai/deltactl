"""The directive layout: §8.1 owned files and §8.2 consumed imports, checked against a build's tree.

Every subprocess here is `git`, a child process: no factory Python is imported.
"""

import ast
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from delta_console.build_records import satellite_root

_HEADING_RE = re.compile(r"^(#{2,4})\s+(\d+(?:\.\d+)*)")
_ANY_HEADING_RE = re.compile(r"^(#{1,6})\s")
_OPEN_FENCE_RE = re.compile(r"^\s*```[\w-]*\s*$")
_CLOSE_FENCE_RE = re.compile(r"^\s*```\s*$")
_GIT_TIMEOUT_S = 30


# ---- declarations --------------------------------------------------------------------------


def fenced_block(contract_text: str, section: str) -> list[str] | None:
    """The lines of the first fenced block under heading `section`, or None with no such heading."""
    lines = contract_text.splitlines()
    in_fence = False
    level = None
    index = 0
    # find the heading (outside any fence)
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
            level = len(match.group(1))
            break
    if level is None:
        return None

    block: list[str] | None = None
    in_fence = False
    indent = ""
    for line in lines[index + 1 :]:
        if in_fence:
            if _CLOSE_FENCE_RE.match(line):
                return block or []
            assert block is not None
            block.append(line[len(indent) :] if line.startswith(indent) else line.lstrip())
            continue
        if _OPEN_FENCE_RE.match(line):
            in_fence = True
            indent = line[: len(line) - len(line.lstrip())]
            block = []
            continue
        heading = _ANY_HEADING_RE.match(line)
        if heading and len(heading.group(1)) <= level:
            break
    if in_fence and block is not None:
        return block
    raise ValueError(f"§{section} has no fenced block")


def owned_paths(contract_text: str) -> list[str] | None:
    block = fenced_block(contract_text, "8.1")
    if block is None:
        return None
    paths = []
    for line in block:
        if not line.strip():
            continue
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
        if not line.strip():
            continue
        code = line.split("  #", 1)[0].strip()
        message = f"§8.2 line {number} is not one absolute import: {line!r}"
        try:
            body = ast.parse(code).body
        except SyntaxError as exc:
            raise ValueError(message) from exc
        if len(body) != 1:
            raise ValueError(message)
        node = body[0]
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.extend((node.module, alias.name) for alias in node.names)
        elif isinstance(node, ast.Import):
            names.extend((alias.name, None) for alias in node.names)
        else:
            raise ValueError(message)
    return names


# ---- the layout ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Layout:
    owners: dict[str, str]
    consumes: dict[str, frozenset[tuple[str, str | None]]]

    def owner_of(self, path: str) -> str | None:
        if path in self.owners:
            return self.owners[path]
        best: str | None = None
        best_len = -1
        for owned, stem in self.owners.items():
            if owned.endswith("/") and path.startswith(owned) and len(owned) > best_len:
                best, best_len = stem, len(owned)
        return best

    @property
    def roots(self) -> set[str]:
        return {owned.split("/", 1)[0] + "/" for owned in self.owners if "/" in owned}


def read_layout(contracts: dict[str, str]) -> Layout:
    owners: dict[str, str] = {}
    consumes: dict[str, frozenset[tuple[str, str | None]]] = {}
    for stem in sorted(contracts):
        paths = owned_paths(contracts[stem])
        for path in paths or []:
            claim = _claimed_by(owners, path)
            if claim is not None:
                first, file = claim
                raise ValueError(f"{file} is owned by both {first} and {stem}")
            owners[path] = stem
        names = consumed_names(contracts[stem])
        if names is not None:
            consumes[stem] = frozenset(names)
    return Layout(owners=owners, consumes=consumes)


def _claimed_by(owners: dict[str, str], path: str) -> tuple[str, str] | None:
    """`(stem, contested path)` when `path`, something under it, or a directory holding it is owned.

    The contested path is the one under the directory: `path` itself, or the owned path under it.
    """
    if path in owners:
        return owners[path], path
    for owned, stem in owners.items():
        if owned.endswith("/") and path.startswith(owned):
            return stem, path
        if path.endswith("/") and owned.startswith(path):
            return stem, owned
    return None


# ---- the tree ------------------------------------------------------------------------------


def _ls_files(tree: Path, *flags: str) -> list[str]:
    result = subprocess.run(
        ["git", "ls-files", "-z", *flags],
        cwd=tree,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=_GIT_TIMEOUT_S,
    )
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git ls-files failed in {tree}: {stderr}")
    return [p for p in result.stdout.decode("utf-8", errors="replace").split("\0") if p]


def tracked_files(tree: Path) -> list[str]:
    return _ls_files(tree)


def layout_files(tree: Path) -> list[str]:
    return sorted(set(_ls_files(tree, "--cached", "--others", "--exclude-standard")))


def coverage_violations(layout: Layout, tracked: list[str]) -> list[str]:
    roots = tuple(layout.roots)
    found = [
        path
        for path in tracked
        if path.startswith(roots) and layout.owner_of(path) is None
    ]
    return [f"{path}: no directive's §8.1 owns it" for path in sorted(found)]


def _module_file(module: str, tracked: set[str]) -> str | None:
    base = module.replace(".", "/")
    for candidate in (base + ".py", base + "/__init__.py"):
        if candidate in tracked:
            return candidate
    return None


def _importer_package(path: str) -> list[str]:
    return path.split("/")[:-1]


def boundary_violations(tree: Path, layout: Layout, tracked: list[str]) -> list[str]:
    tracked_set = set(tracked)
    found: list[tuple[str, int, str]] = []
    for path in sorted(tracked_set):
        stem = layout.owner_of(path)
        if not path.endswith(".py") or stem is None:
            continue
        file = tree / path
        if not file.is_file():
            continue
        try:
            module_tree = ast.parse(file.read_text(encoding="utf-8"), filename=path)
        except (SyntaxError, ValueError, UnicodeDecodeError) as exc:
            found.append((path, 0, f"{path}: does not parse: {exc}"))
            continue
        for node in ast.walk(module_tree):
            if isinstance(node, ast.ImportFrom):
                found.extend(_check_from(path, stem, node, layout, tracked_set))
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    found.extend(
                        _check_target(path, stem, node.lineno, alias.name, None, layout, tracked_set)
                    )
    found.sort(key=lambda item: (item[0], item[1]))
    return [message for _, _, message in found]


def _check_from(
    path: str, stem: str, node: ast.ImportFrom, layout: Layout, tracked: set[str]
) -> list[tuple[str, int, str]]:
    if node.level > 0:
        package = _importer_package(path)
        drop = node.level - 1
        parts = package[: len(package) - drop] if drop else package
        if drop > len(package):
            return []
        module = ".".join(parts + ([node.module] if node.module else []))
    else:
        module = node.module or ""
    if not module:
        return []
    found: list[tuple[str, int, str]] = []
    for alias in node.names:
        found.extend(
            _check_target(path, stem, node.lineno, module, alias.name, layout, tracked)
        )
    return found


def _check_target(
    path: str,
    stem: str,
    lineno: int,
    module: str,
    name: str | None,
    layout: Layout,
    tracked: set[str],
) -> list[tuple[str, int, str]]:
    target_module = module
    if name is not None and name != "*":
        base = module.replace(".", "/") + "/" + name
        if base + ".py" in tracked or base + "/__init__.py" in tracked:
            target_module = f"{module}.{name}"
    target = _module_file(target_module, tracked)
    if target is None:
        beside = "/".join(_importer_package(path) + [module.replace(".", "/")])
        beside_file = None
        if "/" in path:
            for candidate in (beside + ".py", beside + "/__init__.py"):
                if candidate in tracked:
                    beside_file = candidate
                    break
        if beside_file is not None and layout.owner_of(beside_file) is not None:
            dotted = beside_file[: -len(".py")].replace("/", ".")
            return [(path, lineno, f"{path}:{lineno}: {module} resolves only beside the importer; import it as {dotted}")]
        return []
    owner = layout.owner_of(target)
    if owner is None or owner == stem:
        return []
    listed = layout.consumes.get(stem, frozenset())
    if (module, name) in listed:
        return []
    if name is None:
        message = f"{path}:{lineno}: import {module} reaches {owner}; {stem}'s §8.2 does not list it"
    else:
        message = f"{path}:{lineno}: from {module} import {name} reaches {owner}; {stem}'s §8.2 does not list it"
    return [(path, lineno, message)]


# ---- contract sourcing ---------------------------------------------------------------------


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=repo,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT_S,
    )
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed in {repo}: {result.stderr.strip()}")
    return result.stdout


def plan_source_commit(build_dir: Path) -> str | None:
    stdout = _git(
        build_dir, "log", "--format=%x1e%s%x1f%(trailers:key=Source-Commit,valueonly)", "HEAD"
    )
    for record in stdout.split("\x1e"):
        subject, _, trailer = record.partition("\x1f")
        if subject.startswith("plan: ") and trailer.strip():
            return trailer.strip()
    return None


def layout_source(build_dir: Path, framework_root: Path) -> tuple[Path, str | None]:
    satellite = satellite_root(build_dir)
    repo = satellite if satellite is not None else framework_root
    return repo, plan_source_commit(build_dir)


def read_contracts(repo: Path, commit: str | None) -> dict[str, str]:
    suffix = ".contract.md"
    contracts: dict[str, str] = {}
    if commit is not None:
        listing = _git(repo, "ls-tree", "--name-only", commit, ".ai/_directives/")
        for name in listing.splitlines():
            if name.endswith(suffix) and name.count("/") == 2:
                stem = name.rsplit("/", 1)[1][: -len(suffix)]
                contracts[stem] = _git(repo, "show", f"{commit}:{name}")
        return contracts
    for file in sorted((repo / ".ai" / "_directives").glob(f"*{suffix}")):
        contracts[file.name[: -len(suffix)]] = file.read_text(encoding="utf-8")
    return contracts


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
    declaring = sorted(stem for stem, text in contracts.items() if owned_paths(text) is not None)
    return LayoutResult(
        source=f"{repo} at {commit[:12]}" if commit else f"{repo} (working tree)",
        directives=declaring,
        owned=sum(len(owned_paths(contracts[stem]) or []) for stem in declaring),
        violations=coverage_violations(layout, tracked)
        + boundary_violations(build_dir, layout, tracked),
    )
