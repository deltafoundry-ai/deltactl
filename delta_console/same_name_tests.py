"""The same-named test report (DeltaConsolePromote §4.6): report-only, `rich`-free.

A build that keeps a parent test's name but changes its body would overwrite the parent's guard on
promotion without notice. This module compares the test files both trees hold, by name, on the
normalized AST alone: a moved, reformatted or re-documented test is silent; a changed body,
decorator or argument list is listed. Test files are parsed from their source, never imported.
"""

from __future__ import annotations

import ast
import copy
from dataclasses import dataclass, field
from pathlib import Path

TEST_GLOB = "modules/*/tests/**/test_*.py"
_TEST_PREFIX = "test"

# Whatever reading or parsing a file raises, the file is listed, never raised (§4.6).
_UNPARSED_ERRORS = (SyntaxError, ValueError, RecursionError, MemoryError, OSError)


@dataclass(frozen=True)
class SameNameTest:
    """A test both trees name in the same file, whose normalized body differs."""

    path: str
    name: str
    parent_line: int
    build_line: int


@dataclass
class SameNameReport:
    parent_root: Path
    build_root: Path
    differing: list = field(default_factory=list)
    compared: int = 0
    shared_files: int = 0
    unparsed: list = field(default_factory=list)

    def summary(self) -> str:
        text = (
            f"{len(self.differing)} same-named test(s) with a different body, of {self.compared} "
            f"compared in {self.shared_files} shared test file(s)"
        )
        if self.unparsed:
            text += f"; {len(self.unparsed)} file(s) not parsed"
        return text


def tree_test_files(root: Path) -> dict[str, Path]:
    """Every file under `root` matching `TEST_GLOB`, keyed by its POSIX path relative to `root`."""
    root = Path(root)
    return {
        path.relative_to(root).as_posix(): path
        for path in root.glob(TEST_GLOB)
        if path.is_file()
    }


def _is_docstring(node: ast.stmt) -> bool:
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    )


def normalized(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    """The function's AST dump, without positions and with every docstring removed.

    A docstring is the first statement of a `def`, `async def` or `class` body, and only when it
    is a string expression; a later string statement is code. A body the removal empties is
    `pass`. The decorators and arguments stay part of what is compared.
    """
    node = copy.deepcopy(fn)
    for scope in ast.walk(node):
        if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if scope.body and _is_docstring(scope.body[0]):
                scope.body = scope.body[1:] or [ast.Pass()]
    return ast.dump(node, include_attributes=False)


def _is_test(node: ast.stmt) -> bool:
    return isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
        _TEST_PREFIX
    )


def named_tests(source: str) -> dict[str, tuple[int, str]]:
    """Each test the source defines: `test_x` or `Class::test_x` → (its `def` line, its body)."""
    tests: dict[str, tuple[int, str]] = {}
    for node in ast.parse(source).body:
        if _is_test(node):
            tests[node.name] = (node.lineno, normalized(node))
        elif isinstance(node, ast.ClassDef):
            for member in node.body:
                if _is_test(member):
                    tests[f"{node.name}::{member.name}"] = (member.lineno, normalized(member))
    return tests


def _read_tests(path: Path) -> dict[str, tuple[int, str]]:
    return named_tests(path.read_text(encoding="utf-8", errors="replace"))


def find_same_name_tests(parent_root: Path, build_root: Path) -> SameNameReport:
    """Compare the test files both trees hold; list each same-named test whose body differs."""
    parent_root, build_root = Path(parent_root), Path(build_root)
    if not build_root.is_dir():
        raise FileNotFoundError(f"no build at {build_root}")
    report = SameNameReport(parent_root, build_root)
    parent_files = tree_test_files(parent_root)
    build_files = tree_test_files(build_root)
    for rel in sorted(parent_files.keys() & build_files.keys()):
        report.shared_files += 1
        try:
            parent_tests = _read_tests(parent_files[rel])
            build_tests = _read_tests(build_files[rel])
        except _UNPARSED_ERRORS:
            report.unparsed.append(rel)
            continue
        common = parent_tests.keys() & build_tests.keys()
        report.compared += len(common)
        rows = [
            SameNameTest(rel, name, parent_tests[name][0], build_tests[name][0])
            for name in common
            if parent_tests[name][1] != build_tests[name][1]
        ]
        report.differing.extend(sorted(rows, key=lambda row: (row.parent_line, row.name)))
    return report
