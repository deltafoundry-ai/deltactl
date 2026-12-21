"""§4.6 the same-named test report: `delta_console.same_name_tests`."""

import ast
import dataclasses
from pathlib import Path

import pytest

from delta_console import same_name_tests as snt
from delta_console.same_name_tests import (
    TEST_GLOB,
    SameNameReport,
    SameNameTest,
    find_same_name_tests,
    named_tests,
    normalized,
    tree_test_files,
)

REL = "modules/m/tests/test_a.py"


def write(root: Path, rel: str, text: str | bytes) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def trees(tmp_path):
    parent = tmp_path / "parent"
    build = tmp_path / "build"
    parent.mkdir()
    build.mkdir()
    return parent, build


def compare(trees, parent_src, build_src, rel=REL):
    parent, build = trees
    write(parent, rel, parent_src)
    write(build, rel, build_src)
    return find_same_name_tests(parent, build)


def fn(source: str) -> ast.AST:
    return ast.parse(source).body[0]


# ---- the data shapes --------------------------------------------------------------------------


def test_the_constants_and_dataclass_shapes():
    assert TEST_GLOB == "modules/*/tests/**/test_*.py"
    row = SameNameTest("p.py", "test_x", 1, 2)
    with pytest.raises(dataclasses.FrozenInstanceError):
        row.path = "q"
    report = SameNameReport(Path("/p"), Path("/b"))
    other = SameNameReport(Path("/p"), Path("/b"))
    report.differing.append(row)
    report.unparsed.append("x")
    assert other.differing == [] and other.unparsed == []
    assert (report.compared, report.shared_files) == (0, 0)


def test_summary_text_and_the_unparsed_suffix_only_when_present():
    report = SameNameReport(Path("/p"), Path("/b"), compared=5, shared_files=3)
    report.differing.append(SameNameTest("p.py", "test_x", 1, 2))
    assert report.summary() == "1 same-named test(s) with a different body, of 5 compared in 3 shared test file(s)"
    report.unparsed.extend(["a", "b"])
    assert report.summary().endswith("of 5 compared in 3 shared test file(s); 2 file(s) not parsed")


# ---- tree_test_files --------------------------------------------------------------------------


def test_tree_test_files_matches_the_glob_at_any_depth_and_nothing_else(tmp_path):
    write(tmp_path, "modules/m/tests/test_a.py", "")
    write(tmp_path, "modules/m/tests/sub/deep/test_b.py", "")
    write(tmp_path, "modules/m/tests/helper.py", "")
    write(tmp_path, "modules/m/src/test_c.py", "")
    write(tmp_path, "tests/test_d.py", "")
    write(tmp_path, "modules/tests/test_e.py", "")
    found = tree_test_files(tmp_path)
    assert sorted(found) == ["modules/m/tests/sub/deep/test_b.py", "modules/m/tests/test_a.py"]
    assert found["modules/m/tests/test_a.py"] == tmp_path / "modules/m/tests/test_a.py"


# ---- normalized -------------------------------------------------------------------------------


def test_normalized_ignores_docstrings_comments_formatting_and_lines():
    a = fn('def test_x():\n    """doc one"""\n    assert 1 == 1\n')
    b = fn('\n\n\ndef test_x():\n    # a comment\n    assert   1==1\n')
    assert normalized(a) == normalized(b)
    c = fn('def test_x():\n    """other"""\n    assert 1 == 2\n')
    assert normalized(a) != normalized(c)


def test_normalized_a_docstring_only_body_equals_pass():
    assert normalized(fn('def test_x():\n    """only"""\n')) == normalized(fn("def test_x():\n    pass\n"))
    assert normalized(fn('class T:\n    """only"""\n')) == normalized(fn("class T:\n    pass\n"))
    assert normalized(fn('async def test_x():\n    """only"""\n')) == normalized(fn("async def test_x():\n    pass\n"))


def test_normalized_a_string_after_the_first_statement_is_code():
    plain = fn("def test_x():\n    assert 1\n")
    later = fn('def test_x():\n    assert 1\n    "text"\n')
    assert normalized(plain) != normalized(later)
    # a string that is the first statement is the docstring even when code follows
    assert normalized(fn('def test_x():\n    "doc"\n    assert 1\n')) == normalized(plain)


def test_normalized_keeps_decorators_and_arguments():
    base = normalized(fn("def test_x(a):\n    pass\n"))
    assert normalized(fn("@d\ndef test_x(a):\n    pass\n")) != base
    assert normalized(fn("def test_x(a, b):\n    pass\n")) != base


def test_normalized_does_not_mutate_its_argument():
    node = fn('def test_x():\n    """doc"""\n    assert 1\n')
    normalized(node)
    assert isinstance(node.body[0], ast.Expr) and len(node.body) == 2


def test_normalized_removes_a_nested_docstring_too():
    a = fn('def test_x():\n    def inner():\n        """d"""\n        return 1\n')
    b = fn("def test_x():\n    def inner():\n        return 1\n")
    assert normalized(a) == normalized(b)


# ---- named_tests ------------------------------------------------------------------------------


def test_named_tests_lists_functions_async_functions_and_methods():
    source = (
        "def test_a():\n    pass\n\n"
        "def helper():\n    pass\n\n"
        "async def test_b():\n    pass\n\n"
        "class TestK:\n"
        "    def test_m(self):\n        pass\n"
        "    def other(self):\n        pass\n\n"
        "class Plain:\n"
        "    def test_p(self):\n        pass\n"
        "    def test_q(self):\n        pass\n"
    )
    assert list(named_tests(source)) == ["test_a", "test_b", "TestK::test_m", "Plain::test_p", "Plain::test_q"]


def test_named_tests_filters_on_the_methods_own_name_not_the_class():
    tests = named_tests("class TestK:\n    def check(self):\n        pass\n")
    assert tests == {}


def test_named_tests_ignores_nested_defs_and_nested_classes():
    source = "def test_a():\n    def test_inner():\n        pass\n\nclass K:\n    class TestIn:\n        def test_z(self):\n            pass\n"
    assert list(named_tests(source)) == ["test_a"]


def test_named_tests_line_is_the_def_line_not_the_decorator():
    tests = named_tests("import pytest\n\n@pytest.mark.x\n@pytest.mark.y\ndef test_a():\n    pass\n")
    assert tests["test_a"][0] == 5


def test_named_tests_the_last_definition_wins():
    tests = named_tests("def test_a():\n    assert 1\n\ndef test_a():\n    assert 2\n")
    assert tests["test_a"][0] == 4
    assert tests["test_a"][1] == normalized(fn("def test_a():\n    assert 2\n"))


def test_named_tests_raises_a_syntax_error_for_bad_source():
    with pytest.raises(SyntaxError):
        named_tests("def (:\n")


# ---- find_same_name_tests: same-named tests 1-7 ------------------------------------------------


def test_same_named_1_a_weaker_body_is_listed_with_file_name_and_both_lines(trees):
    report = compare(
        trees,
        "def test_other():\n    pass\n\ndef test_x():\n    assert compute() == 3\n",
        "\n\ndef test_x():\n    pass\n",
    )
    assert report.differing == [SameNameTest(REL, "test_x", 4, 3)]
    assert (report.compared, report.shared_files, report.unparsed) == (1, 1, [])


def test_same_named_1_a_decorated_tests_line_is_its_def_line(trees):
    report = compare(
        trees,
        "@a\n@b\ndef test_x():\n    assert 1\n",
        "\n\n@a\n@b\ndef test_x():\n    assert 2\n",
    )
    assert report.differing == [SameNameTest(REL, "test_x", 3, 5)]


def test_same_named_1_rows_come_in_the_order_of_the_parents_line(trees):
    report = compare(
        trees,
        "def test_z():\n    assert 1\n\ndef test_a():\n    assert 1\n",
        "def test_a():\n    assert 2\n\ndef test_z():\n    assert 2\n",
    )
    assert [row.name for row in report.differing] == ["test_z", "test_a"]
    assert [row.parent_line for row in report.differing] == [1, 4]


def test_same_named_2_a_moved_or_reformatted_or_redocumented_test_is_silent(trees):
    report = compare(
        trees,
        'def test_x():\n    """parent doc"""\n    # note\n    assert foo(1,2)==3\n\ndef test_y():\n    pass\n',
        'def test_y():\n    """now documented"""\n\n\ndef test_x():\n    assert foo( 1, 2 ) == 3\n',
    )
    assert report.differing == []
    assert report.compared == 2


def test_same_named_2_a_string_statement_after_the_first_is_code_and_listed(trees):
    report = compare(
        trees,
        "def test_x():\n    assert 1\n",
        'def test_x():\n    assert 1\n    "extra"\n',
    )
    assert [row.name for row in report.differing] == ["test_x"]


def test_same_named_3_a_method_of_a_test_class_is_listed_as_class_colon_name(trees):
    report = compare(
        trees,
        "class TestK:\n    def test_m(self):\n        assert 1\n    def helper(self):\n        assert 1\n",
        "class TestK:\n    def test_m(self):\n        pass\n    def helper(self):\n        pass\n",
    )
    assert report.differing == [SameNameTest(REL, "TestK::test_m", 2, 2)]
    assert report.compared == 1


def test_same_named_3_a_class_of_another_name_with_test_methods_is_still_compared(trees):
    report = compare(
        trees,
        "class Checks:\n    def test_m(self):\n        assert 1\n",
        "class Checks:\n    def test_m(self):\n        assert 2\n",
    )
    assert [row.name for row in report.differing] == ["Checks::test_m"]


def test_same_named_4_a_changed_decorator_or_argument_list_is_listed(trees):
    report = compare(
        trees,
        "@pytest.mark.parametrize('a', [1])\ndef test_x(a):\n    pass\n\ndef test_y(a):\n    pass\n",
        "@pytest.mark.parametrize('a', [1, 2])\ndef test_x(a):\n    pass\n\ndef test_y(a, b):\n    pass\n",
    )
    assert [row.name for row in report.differing] == ["test_x", "test_y"]


def test_same_named_5_only_shared_names_and_files_are_compared(trees):
    parent, build = trees
    write(parent, REL, "def test_old():\n    assert 1\n\ndef test_both():\n    pass\n")
    write(build, REL, "def test_new():\n    assert 2\n\ndef test_both():\n    pass\n")
    write(parent, "modules/m/tests/test_parent_only.py", "def test_q():\n    assert 1\n")
    write(build, "modules/m/tests/test_build_only.py", "def test_q():\n    assert 2\n")
    report = find_same_name_tests(parent, build)
    assert report.differing == [] and report.compared == 1 and report.shared_files == 1


def test_same_named_5_a_file_outside_the_glob_is_not_read(trees, monkeypatch):
    parent, build = trees
    write(parent, "tests/test_a.py", "def test_x():\n    assert 1\n")
    write(build, "tests/test_a.py", "def test_x():\n    assert 2\n")
    write(parent, "modules/m/src/test_b.py", "def (:\n")
    write(build, "modules/m/src/test_b.py", "def (:\n")
    report = find_same_name_tests(parent, build)
    assert (report.differing, report.compared, report.shared_files, report.unparsed) == ([], 0, 0, [])


def test_same_named_6_a_file_that_does_not_parse_is_reported_in_either_tree(trees):
    parent, build = trees
    write(parent, REL, "def test_x():\n    pass\n")
    write(build, REL, "def (:\n")
    write(parent, "modules/m/tests/test_b.py", "def (:\n")
    write(build, "modules/m/tests/test_b.py", "def test_x():\n    pass\n")
    write(parent, "modules/m/tests/test_c.py", "def test_x():\n    assert 1\n")
    write(build, "modules/m/tests/test_c.py", "def test_x():\n    assert 2\n")
    report = find_same_name_tests(parent, build)
    assert report.unparsed == [REL, "modules/m/tests/test_b.py"]
    assert report.shared_files == 3 and report.compared == 1
    assert [row.path for row in report.differing] == ["modules/m/tests/test_c.py"]


def test_same_named_6_an_undecodable_byte_is_compared_never_unparsed(trees):
    parent, build = trees
    write(parent, REL, b"def test_x():\n    assert '\xff' == 1\n")
    write(build, REL, b"def test_x():\n    assert '\xff' == 2\n")
    report = find_same_name_tests(parent, build)
    assert report.unparsed == []
    assert report.compared == 1 and len(report.differing) == 1


def test_same_named_6_a_missing_build_raises(tmp_path):
    parent = tmp_path / "p"
    parent.mkdir()
    with pytest.raises(FileNotFoundError):
        find_same_name_tests(parent, tmp_path / "absent")
    afile = tmp_path / "afile"
    afile.write_text("x")
    with pytest.raises(FileNotFoundError):
        find_same_name_tests(parent, afile)


@pytest.mark.parametrize("error", [RecursionError, MemoryError, ValueError])
def test_same_named_6_a_parse_that_raises_is_unparsed_not_raised(trees, monkeypatch, error):
    parent, build = trees
    write(parent, REL, "def test_x():\n    assert 1\n")
    write(build, REL, "BOOM = 1\n")
    write(parent, "modules/m/tests/test_b.py", "def test_x():\n    assert 1\n")
    write(build, "modules/m/tests/test_b.py", "def test_x():\n    assert 2\n")
    real = ast.parse

    def parse(source, *args, **kwargs):
        if "BOOM" in source:
            raise error("simulated")
        return real(source, *args, **kwargs)

    monkeypatch.setattr(snt.ast, "parse", parse)
    report = find_same_name_tests(parent, build)
    assert report.unparsed == [REL]
    assert [row.path for row in report.differing] == ["modules/m/tests/test_b.py"]


def test_same_named_6_a_file_that_cannot_be_read_is_unparsed_not_raised(trees, monkeypatch):
    parent, build = trees
    write(parent, REL, "def test_x():\n    assert 1\n")
    write(build, REL, "def test_x():\n    assert 2\n")
    write(parent, "modules/m/tests/test_b.py", "def test_x():\n    assert 1\n")
    write(build, "modules/m/tests/test_b.py", "def test_x():\n    assert 2\n")
    real = Path.read_bytes

    def read_bytes(self):
        if self == build / REL:
            raise PermissionError("denied")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    report = find_same_name_tests(parent, build)
    assert report.unparsed == [REL]
    assert [row.path for row in report.differing] == ["modules/m/tests/test_b.py"]


def test_the_report_roots_are_the_given_roots_and_nothing_is_written(trees):
    parent, build = trees
    write(parent, REL, "def test_x():\n    assert 1\n")
    write(build, REL, "def test_x():\n    assert 2\n")
    before = sorted(p.relative_to(parent.parent).as_posix() for p in parent.parent.rglob("*"))
    report = find_same_name_tests(parent, build)
    after = sorted(p.relative_to(parent.parent).as_posix() for p in parent.parent.rglob("*"))
    assert before == after
    assert (report.parent_root, report.build_root) == (parent, build)


def test_a_test_file_is_never_imported(trees):
    parent, build = trees
    marker = "IMPORTED_MARKER_xyz"
    source = f"import builtins\nbuiltins.{marker} = 1\ndef test_x():\n    pass\n"
    write(parent, REL, source)
    write(build, REL, source)
    import builtins

    find_same_name_tests(parent, build)
    assert not hasattr(builtins, marker)
