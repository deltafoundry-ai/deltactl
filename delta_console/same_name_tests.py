"""The same-named test report: a parent test a build redefines under the same name with a different body.

Pure and `rich`-free; report-only (never a gate, never writes). It reads test files as text and parses
them with `ast`; it never imports one.
"""

import ast
import copy
from dataclasses import dataclass, field
from pathlib import Path

TEST_GLOB = "modules/*/tests/**/test_*.py"
_TEST_PREFIX = "test"

_FUNCTION_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)
_DOCSTRING_HOLDERS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


@dataclass(frozen=True)
class SameNameTest:
    path: str
    name: str
    parent_line: int
    build_line: int


@dataclass
class SameNameReport:
    parent_root: Path
    build_root: Path
    differing: list[SameNameTest] = field(default_factory=list)
    compared: int = 0
    shared_files: int = 0
    unparsed: list[str] = field(default_factory=list)

    def summary(self) -> str:
        text = (
            f"{len(self.differing)} same-named test(s) with a different body, "
            f"of {self.compared} compared in {self.shared_files} shared test file(s)"
        )
        if len(self.unparsed) > 0:
            text += f"; {len(self.unparsed)} file(s) not parsed"
        return text


def tree_test_files(root: Path) -> dict[str, Path]:
    """Every file under `root` matching `TEST_GLOB`, by tree-relative POSIX path."""
    root = Path(root)
    return {path.relative_to(root).as_posix(): path for path in root.glob(TEST_GLOB) if path.is_file()}


def _is_docstring(statement: ast.stmt) -> bool:
    return (
        isinstance(statement, ast.Expr)
        and isinstance(statement.value, ast.Constant)
        and isinstance(statement.value.value, str)
    )


def _strip_docstrings(node: ast.AST) -> None:
    for child in ast.walk(node):
        if isinstance(child, _DOCSTRING_HOLDERS):
            if child.body and _is_docstring(child.body[0]):
                del child.body[0]
            if not child.body:
                child.body.append(ast.Pass())


def normalized(fn: ast.AST) -> str:
    """`ast.dump` of a copy of `fn` with every docstring removed, an emptied body being `pass`."""
    clone = copy.deepcopy(fn)
    _strip_docstrings(clone)
    return ast.dump(clone, include_attributes=False)


def named_tests(source: str) -> dict[str, tuple[int, str]]:
    """Qualified test name -> (the `def` line, the normalized body); the last definition wins."""
    tests: dict[str, tuple[int, str]] = {}
    for node in ast.parse(source).body:
        if isinstance(node, _FUNCTION_NODES):
            if node.name.startswith(_TEST_PREFIX):
                tests[node.name] = (node.lineno, normalized(node))
        elif isinstance(node, ast.ClassDef):
            for member in node.body:
                if isinstance(member, _FUNCTION_NODES) and member.name.startswith(_TEST_PREFIX):
                    tests[f"{node.name}::{member.name}"] = (member.lineno, normalized(member))
    return tests


def _parse_file(path: Path) -> dict[str, tuple[int, str]]:
    text = path.read_bytes().decode("utf-8", errors="replace")
    return named_tests(text)


def find_same_name_tests(parent_root: Path, build_root: Path) -> SameNameReport:
    parent_root = Path(parent_root)
    build_root = Path(build_root)
    if not build_root.is_dir():
        raise FileNotFoundError(f"no build directory at {build_root}")
    report = SameNameReport(parent_root, build_root)
    parent_files = tree_test_files(parent_root)
    build_files = tree_test_files(build_root)
    shared = sorted(set(parent_files) & set(build_files))
    report.shared_files = len(shared)
    for rel in shared:
        try:
            parent_tests = _parse_file(parent_files[rel])
            build_tests = _parse_file(build_files[rel])
        except (SyntaxError, ValueError, RecursionError, MemoryError, OSError):
            report.unparsed.append(rel)
            continue
        rows = []
        for name, (parent_line, parent_body) in parent_tests.items():
            if name not in build_tests:
                continue
            report.compared += 1
            build_line, build_body = build_tests[name]
            if parent_body != build_body:
                rows.append(SameNameTest(rel, name, parent_line, build_line))
        rows.sort(key=lambda row: row.parent_line)
        report.differing.extend(rows)
    return report
