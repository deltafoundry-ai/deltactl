"""The same-named test report: tests the parent and a build both hold under one name, in one test
file, whose bodies differ.

Pure and `rich`-free; report-only, never a gate. A test file is read as text and parsed with
`ast.parse`, never imported.
"""

import ast
import copy
from dataclasses import dataclass, field
from pathlib import Path

TEST_GLOB = "modules/*/tests/**/test_*.py"
_TEST_PREFIX = "test"

_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_DOCSTRING_OWNERS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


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
    differing: list = field(default_factory=list)
    compared: int = 0
    shared_files: int = 0
    unparsed: list = field(default_factory=list)

    def summary(self) -> str:
        text = (
            f"{len(self.differing)} same-named test(s) with a different body, "
            f"of {self.compared} compared in {self.shared_files} shared test file(s)"
        )
        if self.unparsed:
            text += f"; {len(self.unparsed)} file(s) not parsed"
        return text


def tree_test_files(root: Path) -> dict[str, Path]:
    """Tree-relative POSIX path -> absolute path, for every file under `root` matching TEST_GLOB."""
    root = Path(root)
    return {
        path.relative_to(root).as_posix(): path
        for path in root.glob(TEST_GLOB)
        if path.is_file()
    }


def _is_docstring(statement: ast.stmt) -> bool:
    return (
        isinstance(statement, ast.Expr)
        and isinstance(statement.value, ast.Constant)
        and isinstance(statement.value.value, str)
    )


def normalized(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    """`ast.dump` of a copy of `fn` with every docstring removed; an emptied body is `pass`."""
    node = copy.deepcopy(fn)
    for owner in ast.walk(node):
        if not isinstance(owner, _DOCSTRING_OWNERS):
            continue
        if owner.body and _is_docstring(owner.body[0]):
            owner.body = owner.body[1:] or [ast.Pass()]
    return ast.dump(node, include_attributes=False)


def named_tests(source: str) -> dict[str, tuple[int, str]]:
    """Qualified test name -> (the `def` line, normalized dump); the last definition of a name wins."""
    tree = ast.parse(source)
    found: dict[str, tuple[int, str]] = {}
    for node in tree.body:
        if isinstance(node, _FUNCTIONS) and node.name.startswith(_TEST_PREFIX):
            found[node.name] = (node.lineno, normalized(node))
        elif isinstance(node, ast.ClassDef):
            for member in node.body:
                if isinstance(member, _FUNCTIONS) and member.name.startswith(_TEST_PREFIX):
                    found[f"{node.name}::{member.name}"] = (member.lineno, normalized(member))
    return found


def _tests_of(path: Path) -> dict[str, tuple[int, str]] | None:
    """The file's named tests, or None when it cannot be read or parsed."""
    try:
        source = path.read_text(encoding="utf-8", errors="replace")
        return named_tests(source)
    except (SyntaxError, ValueError, RecursionError, MemoryError, OSError):
        return None


def find_same_name_tests(parent_root: Path, build_root: Path) -> SameNameReport:
    parent_root, build_root = Path(parent_root), Path(build_root)
    if not build_root.is_dir():
        raise FileNotFoundError(f"no build at {build_root}")
    report = SameNameReport(parent_root=parent_root, build_root=build_root)
    parent_files = tree_test_files(parent_root)
    build_files = tree_test_files(build_root)
    shared = sorted(set(parent_files) & set(build_files))
    report.shared_files = len(shared)

    for rel in shared:
        parent_tests = _tests_of(parent_files[rel])
        build_tests = _tests_of(build_files[rel])
        if parent_tests is None or build_tests is None:
            report.unparsed.append(rel)
            continue
        rows = []
        for name, (parent_line, parent_dump) in parent_tests.items():
            if name not in build_tests:
                continue
            report.compared += 1
            build_line, build_dump = build_tests[name]
            if parent_dump != build_dump:
                rows.append(SameNameTest(rel, name, parent_line, build_line))
        rows.sort(key=lambda row: row.parent_line)
        report.differing.extend(rows)
    return report
