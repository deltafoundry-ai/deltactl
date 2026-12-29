"""Tests the parent and a build both name, in the same file, whose bodies differ: a report, never
a gate.

Test files are parsed, never imported.
"""

import ast
from dataclasses import dataclass, field
from pathlib import Path

TEST_GLOB = "modules/*/tests/**/test_*.py"  # relative to each tree's root
_TEST_PREFIX = "test"
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


@dataclass(frozen=True)
class SameNameTest:
    path: str  # tree-relative, the same in both trees
    name: str  # `test_x`, or `Class::test_x`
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
            f"{len(self.differing)} same-named test(s) with a different body, of "
            f"{self.compared} compared in {self.shared_files} shared test file(s)"
        )
        if self.unparsed:
            text += f"; {len(self.unparsed)} file(s) not parsed"
        return text


def tree_test_files(root: Path) -> dict[str, Path]:
    """Every file under `root` that `TEST_GLOB` matches, by its tree-relative POSIX path."""
    root = Path(root).absolute()
    return {
        path.relative_to(root).as_posix(): path
        for path in root.glob(TEST_GLOB)
        if path.is_file()
    }


def _is_docstring(statement: ast.AST) -> bool:
    return (
        isinstance(statement, ast.Expr)
        and isinstance(statement.value, ast.Constant)
        and isinstance(statement.value.value, str)
    )


def normalized(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    """The dump of a test with every docstring removed, its own and any nested one.

    The node is changed in place.
    """
    for node in ast.walk(fn):
        if isinstance(node, (*_FUNCTIONS, ast.ClassDef)) and _is_docstring(node.body[0]):
            node.body = node.body[1:] or [ast.Pass()]
    return ast.dump(fn, include_attributes=False)


def named_tests(source: str) -> dict[str, tuple[int, str]]:
    """Each test of a module's source: its qualified name, `def` line and normalized dump."""
    found = {}
    for node in ast.parse(source).body:
        if isinstance(node, ast.ClassDef):
            members = [(f"{node.name}::", member) for member in node.body]
        else:
            members = [("", node)]
        for prefix, member in members:
            if isinstance(member, _FUNCTIONS) and member.name.startswith(_TEST_PREFIX):
                found[prefix + member.name] = (member.lineno, normalized(member))
    return found


def _read_tests(path: Path) -> dict[str, tuple[int, str]]:
    return named_tests(path.read_text(encoding="utf-8", errors="replace"))


def find_same_name_tests(parent_root: Path, build_root: Path) -> SameNameReport:
    """Compare the tests of the files both trees hold; a file that cannot be parsed is listed."""
    if not Path(build_root).is_dir():
        raise FileNotFoundError(f"build not found: {build_root}")
    report = SameNameReport(Path(parent_root), Path(build_root))
    parent_files = tree_test_files(parent_root)
    build_files = tree_test_files(build_root)
    for path in sorted(parent_files.keys() & build_files.keys()):
        report.shared_files += 1
        try:
            parent_tests = _read_tests(parent_files[path])
            build_tests = _read_tests(build_files[path])
        except (SyntaxError, ValueError, RecursionError, MemoryError, OSError):
            report.unparsed.append(path)
            continue
        for name, (line, body) in sorted(parent_tests.items(), key=lambda item: item[1][0]):
            if name not in build_tests:
                continue
            build_line, build_body = build_tests[name]
            report.compared += 1
            if body != build_body:
                report.differing.append(SameNameTest(path, name, line, build_line))
    return report
