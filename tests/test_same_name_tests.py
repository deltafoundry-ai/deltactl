"""The same-named test report (§4.6): AST comparison of tests both trees hold."""

import ast
from dataclasses import FrozenInstanceError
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

REL = "modules/core/tests/test_a.py"


def _put(root: Path, rel: str, text: str | bytes) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text, encoding="utf-8")
    return path


def _trees(tmp_path: Path, parent: str | bytes, build: str | bytes, rel: str = REL):
    parent_root = tmp_path / "parent"
    build_root = parent_root / "data" / "b1"
    _put(parent_root, rel, parent)
    _put(build_root, rel, build)
    return parent_root, build_root


def _find(tmp_path, parent, build, rel=REL) -> SameNameReport:
    return find_same_name_tests(*_trees(tmp_path, parent, build, rel))


def _fn(source: str):
    return ast.parse(source).body[0]


# --- Shapes ----------------------------------------------------------------------------------


def test_constants_and_summary_shapes(tmp_path):
    assert TEST_GLOB == "modules/*/tests/**/test_*.py"
    row = SameNameTest("p.py", "test_x", 3, 4)
    with pytest.raises(FrozenInstanceError):
        row.path = "q"
    a = SameNameReport(tmp_path, tmp_path)
    b = SameNameReport(tmp_path, tmp_path)
    a.differing.append(row)
    assert b.differing == [] and b.unparsed == []
    assert a.summary() == (
        "1 same-named test(s) with a different body, of 0 compared in 0 shared test file(s)"
    )
    a.unparsed.append("x.py")
    assert a.summary().endswith("in 0 shared test file(s); 1 file(s) not parsed")


# --- tree_test_files -------------------------------------------------------------------------


def test_tree_test_files_matches_the_glob_only(tmp_path):
    _put(tmp_path, "modules/core/tests/test_a.py", "")
    _put(tmp_path, "modules/core/tests/sub/deep/test_b.py", "")
    _put(tmp_path, "modules/core/tests/helper.py", "")
    _put(tmp_path, "modules/core/src/test_c.py", "")
    _put(tmp_path, "tests/test_d.py", "")
    found = tree_test_files(tmp_path)
    assert set(found) == {"modules/core/tests/test_a.py", "modules/core/tests/sub/deep/test_b.py"}
    assert found["modules/core/tests/test_a.py"] == tmp_path / "modules/core/tests/test_a.py"


# --- normalized / named_tests ----------------------------------------------------------------


def test_normalized_docstring_only_equals_pass():
    assert normalized(_fn('def test_x():\n    """doc"""\n')) == normalized(
        _fn("def test_x():\n    pass\n")
    )


def test_normalized_strips_docstrings_of_nested_defs_and_classes():
    plain = _fn("def test_x():\n    def h():\n        return 1\n    class C:\n        pass\n")
    documented = _fn(
        'def test_x():\n    "outer"\n    def h():\n        "inner"\n        return 1\n'
        '    class C:\n        "cls"\n'
    )
    assert normalized(plain) == normalized(documented)


def test_normalized_keeps_a_string_after_the_first_statement():
    plain = _fn("def test_x():\n    a = 1\n")
    extra = _fn("def test_x():\n    a = 1\n    'code'\n")
    assert normalized(plain) != normalized(extra)


def test_normalized_ignores_comments_formatting_and_lines():
    a = _fn("def test_x():\n    assert  (1 ==1)  # c\n")
    b = _fn("\n\n\ndef test_x():\n    assert 1 == 1\n")
    assert normalized(a) == normalized(b)


def test_normalized_does_not_mutate_its_input():
    node = _fn('def test_x():\n    """doc"""\n    return 1\n')
    normalized(node)
    assert isinstance(node.body[0], ast.Expr)


def test_normalized_includes_decorators_and_arguments():
    base = normalized(_fn("def test_x(a):\n    pass\n"))
    assert base != normalized(_fn("@pytest.mark.slow\ndef test_x(a):\n    pass\n"))
    assert base != normalized(_fn("def test_x(a, b):\n    pass\n"))
    assert normalized(_fn("async def test_x():\n    pass\n")) != normalized(
        _fn("def test_x():\n    pass\n")
    )


def test_named_tests_functions_methods_and_lines():
    source = (
        "def helper():\n    pass\n\n"
        "@deco\n@deco2\ndef test_one():\n    pass\n\n"
        "async def test_two():\n    pass\n\n"
        "class TestK:\n"
        "    def helper(self):\n        pass\n"
        "    @deco\n    def test_m(self):\n        pass\n"
        "class Plain:\n    def test_n(self):\n        pass\n"
        "def outer():\n    def test_nested():\n        pass\n"
    )
    found = named_tests(source)
    assert set(found) == {"test_one", "test_two", "TestK::test_m", "Plain::test_n"}
    assert found["test_one"][0] == 6  # the def line, not a decorator's
    assert found["test_two"][0] == 9
    assert found["TestK::test_m"][0] == 16  # the def line, below its decorator


def test_named_tests_prefix_is_a_prefix_not_a_word():
    assert set(named_tests("def testing():\n    pass\ndef not_test():\n    pass\n")) == {"testing"}


def test_named_tests_last_definition_wins():
    found = named_tests("def test_x():\n    return 1\n\ndef test_x():\n    return 2\n")
    assert found["test_x"][0] == 4
    assert "2" in found["test_x"][1] and "1" not in found["test_x"][1]


# --- find_same_name_tests --------------------------------------------------------------------
# §7.1 [Same-named tests] 1


def test_same_named_1_weaker_body_listed_with_file_name_and_both_lines(tmp_path):
    parent = "import x\n\n\ndef test_a():\n    assert x.f() == 1\n    assert x.g()\n"
    build = "import x\n\n\n\ndef test_a():\n    assert True\n"
    report = _find(tmp_path, parent, build)
    assert report.differing == [SameNameTest(REL, "test_a", 4, 5)]
    assert (report.compared, report.shared_files) == (1, 1)


def test_same_named_1_decorated_test_line_is_the_def_line(tmp_path):
    parent = "@d\n@e\ndef test_a():\n    return 1\n"
    build = "\n\n@d\n@e\ndef test_a():\n    return 2\n"
    assert _find(tmp_path, parent, build).differing == [SameNameTest(REL, "test_a", 3, 5)]


def test_same_named_1_rows_come_in_parent_line_order(tmp_path):
    parent = "def test_z():\n    return 1\n\ndef test_a():\n    return 1\n"
    build = "def test_a():\n    return 2\n\ndef test_z():\n    return 2\n"
    report = _find(tmp_path, parent, build)
    assert [r.name for r in report.differing] == ["test_z", "test_a"]


def test_same_named_1_files_are_processed_in_path_order(tmp_path):
    parent_root, build_root = _trees(tmp_path, "def test_a():\n    return 1\n", "def test_a():\n    return 2\n", "modules/z/tests/test_a.py")
    for root, body in ((parent_root, 1), (build_root, 2)):
        _put(root, "modules/a/tests/test_a.py", f"def test_a():\n    return {body}\n")
    report = find_same_name_tests(parent_root, build_root)
    assert [r.path for r in report.differing] == [
        "modules/a/tests/test_a.py",
        "modules/z/tests/test_a.py",
    ]


# §7.1 [Same-named tests] 2


def test_same_named_2_moved_unchanged_test_is_silent(tmp_path):
    parent = "def test_a():\n    return 1\n\ndef test_b():\n    return 2\n"
    build = "def test_b():\n    return 2\n\n\n\ndef test_a():\n    return 1\n"
    report = _find(tmp_path, parent, build)
    assert report.differing == [] and report.compared == 2


def test_same_named_2_docstring_comment_formatting_differences_are_silent(tmp_path):
    parent = 'def test_a():\n    """old doc"""\n    assert  f( 1 )==2\n'
    build = "def test_a():\n    # a comment\n    assert f(1) == 2\n"
    assert _find(tmp_path, parent, build).differing == []


def test_same_named_2_docstring_only_equals_pass(tmp_path):
    report = _find(tmp_path, 'def test_a():\n    """just a doc"""\n', "def test_a():\n    pass\n")
    assert report.differing == [] and report.compared == 1


def test_same_named_2_a_string_after_the_first_statement_is_code(tmp_path):
    parent = "def test_a():\n    x = 1\n"
    build = "def test_a():\n    x = 1\n    'now code'\n"
    assert [r.name for r in _find(tmp_path, parent, build).differing] == ["test_a"]
    # and a first-statement string is a docstring, not code
    assert _find(tmp_path / "again", "def test_a():\n    x = 1\n", "def test_a():\n    'doc'\n    x = 1\n").differing == []


# §7.1 [Same-named tests] 3


def test_same_named_3_method_of_a_module_level_class_is_class_colon_colon_name(tmp_path):
    parent = "class TestK:\n    def helper(self):\n        return 1\n    def test_m(self):\n        return 1\n"
    build = "class TestK:\n    def helper(self):\n        return 2\n    def test_m(self):\n        return 2\n"
    report = _find(tmp_path, parent, build)
    assert report.differing == [SameNameTest(REL, "TestK::test_m", 4, 4)]
    assert report.compared == 1  # the method's own name is filtered: `helper` is not compared


def test_same_named_3_class_name_is_never_the_filter(tmp_path):
    parent = "class Anything:\n    def test_m(self):\n        return 1\n"
    build = "class Anything:\n    def test_m(self):\n        return 2\n"
    assert [r.name for r in _find(tmp_path, parent, build).differing] == ["Anything::test_m"]
    parent = "class TestK:\n    def check(self):\n        return 1\n"
    build = "class TestK:\n    def check(self):\n        return 2\n"
    report = _find(tmp_path / "two", parent, build)
    assert report.differing == [] and report.compared == 0


def test_same_named_3_a_function_and_a_method_of_one_name_are_distinct(tmp_path):
    parent = "def test_m():\n    return 1\nclass TestK:\n    def test_m(self):\n        return 1\n"
    build = "def test_m():\n    return 1\nclass TestK:\n    def test_m(self):\n        return 2\n"
    assert [r.name for r in _find(tmp_path, parent, build).differing] == ["TestK::test_m"]


# §7.1 [Same-named tests] 4


def test_same_named_4_changed_decorator_is_listed(tmp_path):
    parent = "@pytest.mark.slow\ndef test_a():\n    return 1\n"
    build = "@pytest.mark.fast\ndef test_a():\n    return 1\n"
    assert [r.name for r in _find(tmp_path, parent, build).differing] == ["test_a"]
    assert [r.name for r in _find(tmp_path / "n", parent, "def test_a():\n    return 1\n").differing] == ["test_a"]


def test_same_named_4_changed_argument_list_is_listed(tmp_path):
    parent = "def test_a(tmp_path):\n    return 1\n"
    build = "def test_a(tmp_path, capsys):\n    return 1\n"
    assert [r.name for r in _find(tmp_path, parent, build).differing] == ["test_a"]


# §7.1 [Same-named tests] 5


def test_same_named_5_only_names_both_trees_hold_are_compared(tmp_path):
    parent = "def test_a():\n    return 1\ndef test_only_parent():\n    return 1\n"
    build = "def test_a():\n    return 1\ndef test_only_build():\n    return 9\n"
    report = _find(tmp_path, parent, build)
    assert report.differing == [] and report.compared == 1


def test_same_named_5_only_files_both_trees_hold_are_compared(tmp_path):
    parent_root, build_root = _trees(tmp_path, "def test_a():\n    return 1\n", "def test_a():\n    return 1\n")
    _put(parent_root, "modules/core/tests/test_only_parent.py", "def test_p():\n    return 1\n")
    _put(build_root, "modules/core/tests/test_only_build.py", "def test_b(:\n")  # would not parse
    report = find_same_name_tests(parent_root, build_root)
    assert (report.shared_files, report.compared, report.unparsed) == (1, 1, [])


def test_same_named_5_a_file_outside_the_glob_is_not_read(tmp_path, monkeypatch):
    parent_root, build_root = _trees(tmp_path, "def test_a():\n    return 1\n", "def test_a():\n    return 1\n")
    outside = "modules/core/src/test_a.py"
    _put(parent_root, outside, "def test_a():\n    return 1\n")
    _put(build_root, outside, "def test_a():\n    return 2\n")
    read = []
    original = Path.read_text

    def spy(self, *args, **kwargs):
        read.append(self.as_posix())
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", spy)
    report = find_same_name_tests(parent_root, build_root)
    assert report.differing == [] and report.shared_files == 1
    assert not any(p.endswith(outside) for p in read) and len(read) == 2


# §7.1 [Same-named tests] 6


def test_same_named_6_a_file_that_does_not_parse_is_reported_not_raised(tmp_path):
    report = _find(tmp_path, "def test_a(:\n", "def test_a():\n    return 1\n")
    assert report.unparsed == [REL]
    assert report.differing == [] and report.compared == 0 and report.shared_files == 1


def test_same_named_6_a_build_side_parse_failure_is_reported_too(tmp_path):
    report = _find(tmp_path, "def test_a():\n    return 1\n", "def test_a(:\n")
    assert report.unparsed == [REL]


def test_same_named_6_a_null_byte_value_error_is_unparsed(tmp_path, monkeypatch):
    def boom(source):
        raise ValueError("source code string cannot contain null bytes")

    monkeypatch.setattr(snt.ast, "parse", boom)
    assert _find(tmp_path, "x", "y").unparsed == [REL]


def test_same_named_6_an_undecodable_byte_is_compared_never_unparsed(tmp_path):
    parent = b"def test_a():\n    x = '\xff'\n    return 1\n"
    build = b"def test_a():\n    x = '\xfe'\n    return 1\n"
    report = _find(tmp_path, parent, build)
    assert report.unparsed == []
    assert report.compared == 1
    # replacement makes both bytes U+FFFD: identical bodies are silent
    assert report.differing == []
    # and a real difference beside an undecodable byte is still found
    build2 = b"def test_a():\n    x = '\xfe'\n    return 2\n"
    assert [r.name for r in _find(tmp_path / "t2", parent, build2).differing] == ["test_a"]


def test_same_named_6_a_missing_build_raises(tmp_path):
    parent_root = tmp_path / "parent"
    parent_root.mkdir()
    with pytest.raises(FileNotFoundError):
        find_same_name_tests(parent_root, parent_root / "data" / "nope")
    afile = tmp_path / "afile"
    afile.write_text("x")
    with pytest.raises(FileNotFoundError):
        find_same_name_tests(parent_root, afile)


@pytest.mark.parametrize("exc", [RecursionError, MemoryError])
def test_same_named_6_parse_failures_by_resource_are_unparsed(tmp_path, monkeypatch, exc):
    parent_root, build_root = _trees(tmp_path, "def test_a():\n    return 1\n", "def test_a():\n    return 1\n")

    def boom(source):
        raise exc()

    monkeypatch.setattr(snt.ast, "parse", boom)
    report = find_same_name_tests(parent_root, build_root)
    assert report.unparsed == [REL] and report.differing == []


def test_same_named_6_a_source_nested_too_deep_is_unparsed(tmp_path):
    deep = "def test_a():\n    return " + "(" * 100000 + "1" + ")" * 100000 + "\n"
    report = _find(tmp_path, deep, "def test_a():\n    return 1\n")
    assert report.unparsed == [REL]


def test_same_named_6_a_file_that_cannot_be_read_is_unparsed(tmp_path, monkeypatch):
    parent_root, build_root = _trees(tmp_path, "def test_a():\n    return 1\n", "def test_a():\n    return 1\n")
    original = Path.read_text

    def flaky(self, *args, **kwargs):
        if self.is_relative_to(build_root):
            raise PermissionError("denied")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", flaky)
    report = find_same_name_tests(parent_root, build_root)
    assert report.unparsed == [REL] and report.compared == 0


def test_same_named_6_one_bad_file_does_not_stop_the_others(tmp_path):
    parent_root, build_root = _trees(tmp_path, "def test_a(:\n", "def test_a(:\n", "modules/a/tests/test_a.py")
    _put(parent_root, "modules/b/tests/test_b.py", "def test_b():\n    return 1\n")
    _put(build_root, "modules/b/tests/test_b.py", "def test_b():\n    return 2\n")
    report = find_same_name_tests(parent_root, build_root)
    assert report.unparsed == ["modules/a/tests/test_a.py"]
    assert [r.path for r in report.differing] == ["modules/b/tests/test_b.py"]
    assert report.summary() == (
        "1 same-named test(s) with a different body, of 1 compared in 2 shared test file(s); "
        "1 file(s) not parsed"
    )


def test_a_test_file_is_never_imported(tmp_path):
    marker = tmp_path / "imported"
    body = f"open({str(marker)!r}, 'w').write('x')\ndef test_a():\n    return 1\n"
    _find(tmp_path, body, body)
    assert not marker.exists()


def test_module_is_rich_free_and_pure():
    tree = ast.parse(Path(snt.__file__).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    assert imported <= {"ast", "copy", "dataclasses", "pathlib"}
