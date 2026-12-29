"""The same-named test comparison and `promote tests`, indexed by the carried §7.1 [Same-named
tests] cases."""

import ast
from pathlib import Path

import pytest

from delta_console.cli import main
from delta_console.same_name_tests import (
    TEST_GLOB,
    SameNameReport,
    SameNameTest,
    find_same_name_tests,
    named_tests,
    normalized,
    tree_test_files,
)

_FILE = "modules/core/tests/test_a.py"
_HEADERS = ["File", "Test", "Parent line", "Build line"]
# Deeper than the parser can go: the first overflows AST construction, the second the parser stack.
_TOO_DEEP = "x = " + "1+" * 100_000 + "1\n"
_OUT_OF_MEMORY = "x = " + "-" * 100_000 + "1\n"


@pytest.fixture(autouse=True)
def _plain_wide_terminal(monkeypatch):
    monkeypatch.setenv("COLUMNS", "250")
    for name in ("FORCE_COLOR", "TTY_COMPATIBLE"):
        monkeypatch.delenv(name, raising=False)


def write(root: Path, name: str, text: str) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def trees(root: Path, parent: str, build: str, name: str = _FILE) -> Path:
    """A framework at `root` and its build `b1`, one test file in each; returns the build."""
    build_root = root / "data" / "b1"
    write(root, name, parent)
    write(build_root, name, build)
    return build_root


def compare(root: Path, parent: str, build: str) -> SameNameReport:
    return find_same_name_tests(root, trees(root, parent, build))


def differing(report: SameNameReport) -> list[str]:
    return [test.name for test in report.differing]


def command(root: Path, build: str = "b1") -> int:
    return main(["promote", "tests", "--build", build, "--framework-root", str(root)])


def rows(output: str) -> list[list[str]]:
    """The cells of each table line, the header row included."""
    return [
        [cell.strip() for cell in line[1:-1].split(line[0])]
        for line in output.splitlines()
        if line.startswith(("┃", "│"))
    ]


def snapshot(root: Path) -> dict:
    return {
        path.relative_to(root).as_posix(): (
            path.stat().st_mtime_ns,
            path.read_bytes() if path.is_file() else None,
        )
        for path in root.rglob("*")
    }


# --- 1: a weaker body -----------------------------------------------------------------------------


def test_same_named_1_a_weaker_body_is_listed_at_both_def_lines(tmp_path):
    parent = (
        "import pytest\n"
        "\n"
        "def test_total():\n"
        "    assert total() == 3\n"
        "\n"
        "@pytest.mark.slow\n"
        "@pytest.mark.db\n"
        "def test_marked():\n"
        "    assert load() == [1]\n"
    )
    build = (
        "import pytest\n"
        "\n"
        "\n"
        "\n"
        "def test_total():\n"
        "    assert total()\n"
        "\n"
        "\n"
        "@pytest.mark.slow\n"
        "@pytest.mark.db\n"
        "def test_marked():\n"
        "    assert load()\n"
    )

    report = compare(tmp_path, parent, build)

    assert report.differing == [
        SameNameTest(_FILE, "test_total", 3, 5),
        SameNameTest(_FILE, "test_marked", 8, 11),
    ]
    assert (report.compared, report.shared_files, report.unparsed) == (2, 1, [])
    assert (report.parent_root, report.build_root) == (tmp_path, tmp_path / "data" / "b1")
    assert report.summary() == (
        "2 same-named test(s) with a different body, of 2 compared in 1 shared test file(s)"
    )


def test_same_named_1_rows_are_in_path_then_parent_line_order(tmp_path):
    parent = "def test_z():\n    assert 1\n\ndef test_a():\n    assert 1\n"
    build = "def test_a():\n    assert 2\n\ndef test_z():\n    assert 2\n"
    later = "modules/core/tests/unit/test_b.py"
    earlier = "modules/alpha/tests/test_z.py"
    trees(tmp_path, parent, build, later)
    build_root = trees(tmp_path, parent, build, earlier)

    report = find_same_name_tests(tmp_path, build_root)

    assert [(test.path, test.name) for test in report.differing] == [
        (earlier, "test_z"),
        (earlier, "test_a"),
        (later, "test_z"),
        (later, "test_a"),
    ]


# --- 2: what is not a difference ------------------------------------------------------------------


def test_same_named_2_a_moved_reformatted_or_redocumented_test_is_silent(tmp_path):
    parent = (
        "def test_moved():\n"
        "    assert move(1, 2) == {'a': 1}\n"
        "\n"
        "def test_documented():\n"
        '    """Old words."""\n'
        "    assert 1\n"
        "\n"
        "def test_undocumented():\n"
        "    assert 2\n"
        "\n"
        "def test_nested():\n"
        "    class Fake:\n"
        '        """Old."""\n'
        "        def run(self):\n"
        '            """Old."""\n'
        "            return 1\n"
        "    assert Fake().run()\n"
    )
    build = (
        "# a new comment\n"
        "def test_documented():\n"
        '    """New words,\n'
        '    on two lines."""\n'
        "    assert 1  # and a trailing one\n"
        "\n"
        "def test_undocumented():\n"
        '    """Words the parent lacks."""\n'
        "    assert 2\n"
        "\n"
        "def test_nested():\n"
        "    class Fake:\n"
        "        def run(self):\n"
        "            return 1\n"
        "    assert Fake().run()\n"
        "\n"
        "\n"
        "def test_moved():\n"
        "  assert move(\n"
        "      1,\n"
        '      2,\n'
        '  ) == {"a": 1}\n'
    )

    report = compare(tmp_path, parent, build)

    assert report.differing == []
    assert report.compared == 4


@pytest.mark.parametrize("keyword", ["def", "async def"])
def test_same_named_2_a_docstring_only_body_is_pass(tmp_path, keyword):
    documented = f'{keyword} test_x():\n    """Only words."""\n'
    passing = f"{keyword} test_x():\n    pass\n"

    assert named_tests(documented)["test_x"] == named_tests(passing)["test_x"]
    assert compare(tmp_path, passing, documented).differing == []


def test_same_named_2_normalized_drops_the_docstring_and_the_lines():
    documented = ast.parse('def test_x():\n    """Words."""\n    assert 1\n').body[0]
    moved = ast.parse("\n\ndef test_x():\n    assert 1\n").body[0]

    assert normalized(documented) == normalized(moved)
    assert "Words." not in normalized(documented)


@pytest.mark.parametrize(
    "parent_body, build_body",
    [
        ('    assert 1\n    "one"\n', '    assert 1\n    "two"\n'),
        ('    "doc"\n    "one"\n', '    "doc"\n'),
        ("    assert 1\n", '    assert 1\n    "one"\n'),
        ('    b"one"\n', "    pass\n"),
    ],
    ids=["changed", "second_after_the_docstring", "added", "bytes_are_no_docstring"],
)
def test_same_named_2_a_later_string_statement_is_code(tmp_path, parent_body, build_body):
    report = compare(tmp_path, f"def test_x():\n{parent_body}", f"def test_x():\n{build_body}")

    assert differing(report) == ["test_x"]


# --- 3: methods -----------------------------------------------------------------------------------


def test_same_named_3_a_method_is_filtered_on_its_own_name(tmp_path):
    source = (
        "class TestTotals:\n"
        "    def test_x(self):\n"
        "        assert {0} == 3\n"
        "\n"
        "    def helper(self):\n"
        "        return {0}\n"
        "\n"
        "class Plain:\n"
        "    async def test_y(self):\n"
        "        assert {0}\n"
        "\n"
        "def test_outer():\n"
        "    def test_inner():\n"
        "        pass\n"
        "\n"
        "def helper():\n"
        "    return {0}\n"
    )

    report = compare(tmp_path, source.format("3"), source.format("4"))

    assert report.differing == [
        SameNameTest(_FILE, "TestTotals::test_x", 2, 2),
        SameNameTest(_FILE, "Plain::test_y", 9, 9),
    ]
    assert report.compared == 3  # test_outer too; no helper, no nested function
    assert set(named_tests(source.format("3"))) == {
        "TestTotals::test_x",
        "Plain::test_y",
        "test_outer",
    }


@pytest.mark.parametrize("weak_first", [True, False])
def test_same_named_3_the_last_definition_wins(tmp_path, weak_first):
    weak, strong = "def test_x():\n    assert 1\n", "def test_x():\n    assert total() == 1\n"
    build = weak + strong if weak_first else strong + weak

    report = compare(tmp_path, strong, build)

    assert report.differing == ([] if weak_first else [SameNameTest(_FILE, "test_x", 1, 3)])


# --- 4: decorators and arguments ------------------------------------------------------------------


@pytest.mark.parametrize(
    "parent, build",
    [
        ("def test_x():\n    pass\n", "@pytest.mark.skip\ndef test_x():\n    pass\n"),
        ("@cases([1, 2])\ndef test_x():\n    pass\n", "@cases([1])\ndef test_x():\n    pass\n"),
        ("def test_x(tmp_path):\n    pass\n", "def test_x():\n    pass\n"),
        ("def test_x(n=2):\n    pass\n", "def test_x(n=1):\n    pass\n"),
        ("def test_x():\n    pass\n", "async def test_x():\n    pass\n"),
    ],
    ids=["decorator_added", "decorator_changed", "argument", "default", "made_async"],
)
def test_same_named_4_decorators_and_arguments_are_compared(tmp_path, parent, build):
    assert differing(compare(tmp_path, parent, build)) == ["test_x"]


# --- 5: what is shared ----------------------------------------------------------------------------


def test_same_named_5_only_shared_files_and_names_are_compared(tmp_path):
    build_root = trees(
        tmp_path,
        "def test_shared():\n    assert 1\n\ndef test_parent_only():\n    assert 1\n",
        "def test_shared():\n    assert 1\n\ndef test_build_only():\n    assert 2\n",
    )
    write(tmp_path, "modules/core/tests/test_dropped.py", "def test_x():\n    assert 1\n")
    write(build_root, "modules/core/tests/test_added.py", "def test_x():\n    assert 2\n")
    # The same name in another file is another test.
    write(tmp_path, "modules/core/tests/test_from.py", "def test_m():\n    assert 1\n")
    write(build_root, "modules/core/tests/test_to.py", "def test_m():\n    assert 2\n")

    report = find_same_name_tests(tmp_path, build_root)

    assert (report.differing, report.compared, report.shared_files) == ([], 1, 1)


def test_same_named_5_a_file_outside_the_glob_is_not_read(tmp_path):
    build_root = trees(tmp_path, "", "")
    outside = [
        "tests/test_top.py",
        "modules/test_loose.py",
        "modules/core/test_beside.py",
        "modules/core/src/test_source.py",
        "modules/core/tests/conftest.py",
        "modules/core/tests/helper_test.py",
        "modules/core/tests/test_data.txt",
        "modules/a/b/tests/test_deep_module.py",
    ]
    for name in outside:
        for root in (tmp_path, build_root):
            write(root, name, "def broken(:\n")

    report = find_same_name_tests(tmp_path, build_root)

    assert TEST_GLOB == "modules/*/tests/**/test_*.py"
    assert (report.shared_files, report.unparsed) == (1, [])
    assert tree_test_files(tmp_path) == {_FILE: tmp_path / _FILE}


# --- 6: what cannot be read -----------------------------------------------------------------------


@pytest.mark.parametrize("broken_side", ["parent", "build"])
@pytest.mark.parametrize(
    "source",
    ["def test_x(:\n", "x = 1\x00\n", _TOO_DEEP, _OUT_OF_MEMORY],
    ids=["syntax", "null_byte", "recursion", "memory"],
)
def test_same_named_6_a_file_that_does_not_parse_is_listed(tmp_path, source, broken_side):
    sound = "def test_x():\n    assert 1\n"
    pair = (source, sound) if broken_side == "parent" else (sound, source)
    build_root = trees(tmp_path, *pair)
    trees(tmp_path, sound, "def test_x():\n    assert 2\n", "modules/core/tests/test_z.py")

    report = find_same_name_tests(tmp_path, build_root)

    assert report.unparsed == [_FILE]
    assert (report.shared_files, report.compared, differing(report)) == (2, 1, ["test_x"])


@pytest.mark.parametrize(
    "source, error", [(_TOO_DEEP, RecursionError), (_OUT_OF_MEMORY, MemoryError)]
)
def test_same_named_6_the_deep_sources_raise_what_they_claim(source, error):
    with pytest.raises(error):
        ast.parse(source)


def test_same_named_6_a_value_error_is_listed(tmp_path, monkeypatch):
    def refuse(source):
        raise ValueError("refused")

    build_root = trees(tmp_path, "", "")
    monkeypatch.setattr(ast, "parse", refuse)

    assert find_same_name_tests(tmp_path, build_root).unparsed == [_FILE]


def test_same_named_6_a_file_that_cannot_be_read_is_listed(tmp_path, monkeypatch):
    build_root = trees(tmp_path, "def test_x():\n    pass\n", "def test_x():\n    pass\n")
    read_text = Path.read_text

    def unreadable(self, *args, **kwargs):
        if self == build_root / _FILE:
            raise PermissionError("cannot read")
        return read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", unreadable)

    report = find_same_name_tests(tmp_path, build_root)

    assert (report.unparsed, report.compared, report.shared_files) == ([_FILE], 0, 1)


def test_same_named_6_an_undecodable_byte_is_compared(tmp_path):
    build_root = trees(tmp_path, "", "")
    (tmp_path / _FILE).write_bytes(b"# \xff\ndef test_x():\n    assert name() == '\xff'\n")
    (build_root / _FILE).write_bytes(b"def test_x():\n    assert name()\n")

    report = find_same_name_tests(tmp_path, build_root)

    assert report.unparsed == []
    assert report.differing == [SameNameTest(_FILE, "test_x", 2, 1)]


@pytest.mark.parametrize("kind", ["absent", "a_file"])
def test_same_named_6_a_missing_build_raises_and_exits_2(tmp_path, capsys, kind):
    missing = tmp_path / "data" / "no-such-build"
    if kind == "a_file":
        write(tmp_path, "data/no-such-build", "")

    with pytest.raises(FileNotFoundError, match="no-such-build"):
        find_same_name_tests(tmp_path, missing)

    assert command(tmp_path, "no-such-build") == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("error: ")
    assert "no-such-build" in captured.err


def test_same_named_6_a_missing_build_flag_exits_2(tmp_path, capsys):
    with pytest.raises(SystemExit) as exit_info:
        main(["promote", "tests", "--framework-root", str(tmp_path)])

    assert exit_info.value.code == 2
    assert "--build" in capsys.readouterr().err


# --- 7: the command -------------------------------------------------------------------------------


def test_same_named_7_rows_and_summary_and_nothing_written(tmp_path, capsys):
    trees(tmp_path, "def test_x():\n    assert f() == 1\n", "\ndef test_x():\n    assert f()\n")
    before = snapshot(tmp_path)

    assert command(tmp_path) == 0
    output = capsys.readouterr().out

    root = tmp_path.resolve()
    assert f"Same-named tests — {root} against {root / 'data' / 'b1'}" in output.splitlines()
    assert rows(output) == [_HEADERS, [_FILE, "test_x", "1", "2"]]
    assert output.splitlines()[-1] == (
        "1 same-named test(s) with a different body, of 1 compared in 1 shared test file(s)"
    )
    assert "not parsed:" not in output
    assert snapshot(tmp_path) == before


def test_same_named_7_no_table_and_a_whole_summary_line(tmp_path, monkeypatch, capsys):
    trees(tmp_path, "def test_x(:\n", "def test_x():\n    pass\n")
    before = snapshot(tmp_path)
    monkeypatch.setenv("COLUMNS", "40")

    assert command(tmp_path) == 0
    lines = capsys.readouterr().out.splitlines()

    assert lines[1:] == [
        f"not parsed: {_FILE}",
        "0 same-named test(s) with a different body, of 0 compared in 1 shared test file(s); "
        "1 file(s) not parsed",
    ]
    assert snapshot(tmp_path) == before
