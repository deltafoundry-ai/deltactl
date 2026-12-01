"""The same-named test comparator (DeltaConsolePromote §4.6; §7.1 [Same-named tests] 1–6)."""

import ast
import os
import textwrap
from pathlib import Path

import pytest

from delta_console import same_name_tests
from delta_console.same_name_tests import (
    TEST_GLOB,
    SameNameReport,
    SameNameTest,
    find_same_name_tests,
    named_tests,
    normalized,
    tree_test_files,
)

_REL = "modules/core/tests/test_a.py"


def write(root: Path, files: dict[str, str | bytes]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(text, bytes):
            path.write_bytes(text)
        else:
            path.write_text(textwrap.dedent(text))
    return root


def trees(tmp_path: Path, parent: dict, build: dict) -> tuple[Path, Path]:
    return write(tmp_path / "parent", parent), write(tmp_path / "build", build)


def compare(tmp_path: Path, parent_src: str, build_src: str, rel: str = _REL) -> SameNameReport:
    parent, build = trees(tmp_path, {rel: parent_src}, {rel: build_src})
    return find_same_name_tests(parent, build)


def _fn(source: str) -> ast.FunctionDef:
    return ast.parse(textwrap.dedent(source)).body[0]


# --------------------------------------------------------------------------------------------
# The constants and records
# --------------------------------------------------------------------------------------------


def test_constants_and_records():
    assert TEST_GLOB == "modules/*/tests/**/test_*.py"
    assert same_name_tests._TEST_PREFIX == "test"
    row = SameNameTest("a.py", "test_x", 3, 4)
    with pytest.raises(AttributeError):
        row.name = "other"  # frozen
    one, two = SameNameReport(Path("p"), Path("b")), SameNameReport(Path("p"), Path("b"))
    one.differing.append(row)
    one.unparsed.append("x")
    assert two.differing == [] and two.unparsed == []


def test_summary_text_with_and_without_unparsed():
    report = SameNameReport(Path("p"), Path("b"), [SameNameTest("a", "t", 1, 2)], 5, 3)
    assert report.summary() == (
        "1 same-named test(s) with a different body, of 5 compared in 3 shared test file(s)"
    )
    report.unparsed.append("modules/x/tests/test_y.py")
    assert report.summary().endswith("; 1 file(s) not parsed")


def test_the_module_imports_no_rich():
    tree = ast.parse(Path(same_name_tests.__file__).read_text())
    names = [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
    names += [n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    assert not any(name.split(".")[0] == "rich" for name in names)
    assert "importlib" not in {name.split(".")[0] for name in names}


# --------------------------------------------------------------------------------------------
# §7.1 [Same-named tests] 1 — a weaker body is listed; a decorated test's line is its `def`
# --------------------------------------------------------------------------------------------


def test_1_a_weaker_body_is_listed_with_file_name_and_both_lines(tmp_path):
    parent = """\
        import pytest


        @pytest.mark.slow
        @pytest.mark.parametrize("v", [1])
        def test_strong(v):
            assert v == 1
        """
    build = """\
        import pytest
        # a line that moves the build's def down


        @pytest.mark.slow
        @pytest.mark.parametrize("v", [1])
        def test_strong(v):
            assert True
        """
    report = compare(tmp_path, parent, build)
    assert report.differing == [SameNameTest(_REL, "test_strong", 6, 7)]
    assert report.compared == 1 and report.shared_files == 1


def test_1_named_tests_records_the_def_line_not_a_decorators():
    source = "@dec\n@other\ndef test_x():\n    pass\n"
    assert named_tests(source)["test_x"][0] == 3


# --------------------------------------------------------------------------------------------
# §7.1 [Same-named tests] 2 — moved, reformatted, re-documented: silent; a later string is code
# --------------------------------------------------------------------------------------------


def test_2_a_moved_unchanged_test_is_not_listed(tmp_path):
    parent = "def test_a():\n    assert 1\n\n\ndef test_b():\n    assert 2\n"
    build = "def test_b():\n    assert 2\n\n\n\n\ndef test_a():\n    assert 1\n"
    report = compare(tmp_path, parent, build)
    assert report.differing == [] and report.compared == 2


def test_2_docstring_comment_and_formatting_differences_are_not_listed(tmp_path):
    parent = '''\
        def test_a(x,
                   y):
            """Parent's docstring."""
            assert x == (y)  # a comment

            class Inner:
                """Inner docstring."""
                v = 1
        '''
    build = '''\
        def test_a(x, y):
            """The build's rewritten docstring."""
            assert x == y

            class Inner:
                v = 1
        '''
    report = compare(tmp_path, parent, build)
    assert report.differing == [] and report.compared == 1


def test_2_a_docstring_only_body_equals_pass():
    assert normalized(_fn('def test_a():\n    """Only a docstring."""\n')) == normalized(
        _fn("def test_a():\n    pass\n")
    )


def test_2_a_string_statement_after_the_first_is_code_and_listed(tmp_path):
    parent = 'def test_a():\n    x = 1\n    assert x\n'
    build = 'def test_a():\n    x = 1\n    "a string statement"\n    assert x\n'
    report = compare(tmp_path, parent, build)
    assert [row.name for row in report.differing] == ["test_a"]


# --------------------------------------------------------------------------------------------
# §7.1 [Same-named tests] 3 — a method is `Class::test_x`, filtered on the method's own name
# --------------------------------------------------------------------------------------------


def test_3_a_method_is_listed_as_class_and_method(tmp_path):
    parent = """\
        class TestThing:
            def helper(self):
                return 1

            def test_x(self):
                assert self.helper() == 1
        """
    build = """\
        class TestThing:
            def helper(self):
                return 2

            def test_x(self):
                assert self.helper()
        """
    report = compare(tmp_path, parent, build)
    assert report.differing == [SameNameTest(_REL, "TestThing::test_x", 5, 5)]
    assert report.compared == 1  # `helper` is not a test, though its body changed


def test_3_the_method_name_is_filtered_never_the_class_name():
    source = textwrap.dedent(
        """\
        class TestA:
            def check(self):
                pass

        class Plain:
            def test_y(self):
                pass

        class test_named_like_a_test:
            def other(self):
                pass
        """
    )
    assert set(named_tests(source)) == {"Plain::test_y"}


def test_3_the_last_definition_of_a_name_wins():
    source = "def test_a():\n    pass\n\n\ndef test_a():\n    assert 1\n"
    line, body = named_tests(source)["test_a"]
    assert line == 5 and "Assert" in body


# --------------------------------------------------------------------------------------------
# §7.1 [Same-named tests] 4 — a changed decorator or argument list is listed
# --------------------------------------------------------------------------------------------


def test_4_a_changed_decorator_is_listed(tmp_path):
    parent = "import pytest\n\n\n@pytest.mark.parametrize('v', [1, 2])\ndef test_a(v):\n    assert v\n"
    build = "import pytest\n\n\n@pytest.mark.parametrize('v', [1])\ndef test_a(v):\n    assert v\n"
    report = compare(tmp_path, parent, build)
    assert report.differing == [SameNameTest(_REL, "test_a", 5, 5)]


def test_4_a_changed_argument_list_is_listed(tmp_path):
    parent = "def test_a(tmp_path, capsys):\n    assert tmp_path\n"
    build = "def test_a(tmp_path):\n    assert tmp_path\n"
    report = compare(tmp_path, parent, build)
    assert report.differing == [SameNameTest(_REL, "test_a", 1, 1)]


# --------------------------------------------------------------------------------------------
# §7.1 [Same-named tests] 5 — only shared names and files; outside TEST_GLOB is never read
# --------------------------------------------------------------------------------------------


def test_5_only_names_and_files_both_trees_hold_are_compared(tmp_path):
    parent, build = trees(
        tmp_path,
        {
            _REL: "def test_shared():\n    assert 1\n\n\ndef test_parent_only():\n    assert 1\n",
            "modules/core/tests/test_parent_file.py": "def test_z():\n    assert 1\n",
        },
        {
            _REL: "def test_shared():\n    assert 1\n\n\ndef test_build_only():\n    assert 0\n",
            "modules/core/tests/test_build_file.py": "def test_z():\n    assert 0\n",
        },
    )
    report = find_same_name_tests(parent, build)
    assert (report.shared_files, report.compared, report.differing) == (1, 1, [])


def test_5_a_file_outside_the_glob_is_not_read(tmp_path, monkeypatch):
    differing = ("def test_a():\n    assert 1\n", "def test_a():\n    assert 0\n")
    outside = [
        "tests/test_root.py",  # not under modules/*/tests
        "modules/core/test_beside.py",  # not under a tests directory
        "modules/core/tests/helper_test.py",  # not test_*.py
    ]
    inside = "modules/core/tests/deep/er/test_in.py"
    parent, build = trees(
        tmp_path,
        {**{rel: differing[0] for rel in outside}, inside: differing[0]},
        {**{rel: differing[1] for rel in outside}, inside: differing[1]},
    )
    read = []
    real = Path.read_text

    def spy(self, *args, **kwargs):
        read.append(self.relative_to(tmp_path).as_posix())
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", spy)
    report = find_same_name_tests(parent, build)
    assert [row.path for row in report.differing] == [inside]
    assert sorted(read) == [f"build/{inside}", f"parent/{inside}"]
    assert set(tree_test_files(parent)) == {inside}


def test_5_rows_follow_file_order_then_the_parents_line_order(tmp_path):
    def src(order):
        return "".join(f"def test_{n}():\n    assert {v}\n\n\n" for n, v in order)

    parent, build = trees(
        tmp_path,
        {
            "modules/b/tests/test_m.py": src([("late", 1), ("early", 1)]),
            "modules/a/tests/test_m.py": src([("one", 1)]),
        },
        {
            "modules/b/tests/test_m.py": src([("early", 0), ("late", 0)]),
            "modules/a/tests/test_m.py": src([("one", 0)]),
        },
    )
    report = find_same_name_tests(parent, build)
    assert [(row.path, row.name) for row in report.differing] == [
        ("modules/a/tests/test_m.py", "test_one"),
        ("modules/b/tests/test_m.py", "test_late"),
        ("modules/b/tests/test_m.py", "test_early"),
    ]


# --------------------------------------------------------------------------------------------
# §7.1 [Same-named tests] 6 — unparsed is reported, never raised; a missing build raises
# --------------------------------------------------------------------------------------------


def _unparsed_case(tmp_path, bad_build: str | bytes) -> SameNameReport:
    good = "def test_a():\n    assert 1\n"
    parent, build = trees(
        tmp_path,
        {_REL: good, "modules/core/tests/test_z.py": "def test_z():\n    assert 1\n"},
        {_REL: bad_build, "modules/core/tests/test_z.py": "def test_z():\n    assert 0\n"},
    )
    return find_same_name_tests(parent, build)


def test_6_a_syntax_error_is_reported_not_raised(tmp_path):
    report = _unparsed_case(tmp_path, "def test_a(:\n")
    assert report.unparsed == [_REL]
    assert [row.name for row in report.differing] == ["test_z"]  # the next file is still compared
    assert (report.shared_files, report.compared) == (2, 1)


def test_6_a_source_nested_too_deep_is_a_recursion_error_reported(tmp_path):
    deep = "def test_a():\n    x = " + "+".join(["1"] * 200000) + "\n"
    with pytest.raises(RecursionError):
        named_tests(deep)  # the fixture really raises it
    report = _unparsed_case(tmp_path, deep)
    assert report.unparsed == [_REL]


def test_6_a_parse_out_of_memory_is_reported(tmp_path, monkeypatch):
    real = ast.parse
    marker = "# parse-runs-out-of-memory"

    def parse(source, *args, **kwargs):
        if marker in source:
            raise MemoryError()
        return real(source, *args, **kwargs)

    monkeypatch.setattr(same_name_tests.ast, "parse", parse)
    report = _unparsed_case(tmp_path, f"{marker}\ndef test_a():\n    assert 1\n")
    assert report.unparsed == [_REL]


def test_6_a_value_error_is_reported(tmp_path, monkeypatch):
    def boom(source):
        raise ValueError("a parse-time ValueError")

    monkeypatch.setattr(same_name_tests, "named_tests", boom)
    report = _unparsed_case(tmp_path, "def test_a():\n    assert 1\n")
    assert report.unparsed == [_REL, "modules/core/tests/test_z.py"]


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root reads anything")
def test_6_a_file_that_cannot_be_read_is_reported(tmp_path):
    parent, build = trees(
        tmp_path, {_REL: "def test_a():\n    assert 1\n"}, {_REL: "def test_a():\n    assert 0\n"}
    )
    unreadable = build / _REL
    unreadable.chmod(0)
    try:
        with pytest.raises(OSError):
            unreadable.read_text()
        report = find_same_name_tests(parent, build)
    finally:
        unreadable.chmod(0o644)
    assert report.unparsed == [_REL] and report.differing == []
    assert report.summary().endswith("; 1 file(s) not parsed")


def test_6_an_undecodable_byte_is_compared_never_unparsed(tmp_path):
    parent = b"def test_a():\n    assert 1  # caf\xc3\xa9\n"
    build = b"def test_a():\n    assert 0  # caf\xff\n"
    report = compare(tmp_path, parent, build)
    assert report.unparsed == []
    assert [row.name for row in report.differing] == ["test_a"]


def test_6_a_missing_build_raises(tmp_path):
    parent = write(tmp_path / "parent", {_REL: "def test_a():\n    pass\n"})
    with pytest.raises(FileNotFoundError):
        find_same_name_tests(parent, tmp_path / "no-such-build")
