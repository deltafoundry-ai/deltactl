"""The promotion-gap detector, one test per carried case."""

import ast
from pathlib import Path

import pytest

from delta_console import promotion
from delta_console.promotion import (
    ConstantGap,
    GapUnit,
    build_report,
    extract_comparison_literals,
    extract_constants,
    extract_symbols,
    iter_source_files,
    load_directive_prose,
    load_suppressions,
    resolve_prose_root,
)

_SOURCE = "modules/core/src/app.py"


def write(root: Path, name: str, text: str = "") -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def make_tree(root: Path, source: str, prose: str = "nothing relevant") -> Path:
    write(root, _SOURCE, source)
    write(root, ".ai/_directives/d.md", prose)
    return root


def units(gap) -> list[str]:
    return [unit.text for unit in gap.units]


def by_name(gaps) -> dict:
    return {gap.name: gap for gap in gaps}


def relative(root: Path) -> list[str]:
    return [str(path.relative_to(root)) for path in iter_source_files(root)]


# --- Verdict and extraction ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "covered, verdict, missing",
    [
        ((True, True), "COVERED", []),
        ((False, False), "GAP", ["first", "second"]),
        ((True, False), "PARTIAL", ["second"]),
        ((False, True), "PARTIAL", ["first"]),
    ],
)
def test_verdict_1(covered, verdict, missing):
    gap = ConstantGap(
        "_A", "f.py", 1, "collection", [GapUnit("first", covered[0]), GapUnit("second", covered[1])]
    )
    assert (gap.verdict, gap.missing) == (verdict, missing)


def test_tier1_extraction_1_kinds_and_ignored_values():
    source = (
        "import re\n"
        "_STRING = '''line one\n\n   line two   \n'''\n"
        "_REGEX = re.compile(r'^abc+\\d$', re.I)\n"
        "_LIST = ['list item']\n"
        "_TUPLE: tuple = ('tuple item',)\n"
        "_SET = {'set item'}\n"
        "PUBLIC_NAME = 'public value'\n"
        "_lower = 'lower value'\n"
        "_NUMBER = 123456\n"
        "_BOOL = True\n"
        "_DICT = {'dict key': 'dict value'}\n"
        "_BARE = compile('bare compile')\n"
        "_SHORT = 'abc'\n"
        "def f():\n    _LOCAL = 'local value'\n"
    )
    gaps = extract_constants(source, "f.py")

    assert [(g.name, g.kind, units(g)) for g in gaps] == [
        ("_STRING", "string", ["line one", "line two"]),
        ("_REGEX", "regex", ["^abc+\\d$"]),
        ("_LIST", "collection", ["list item"]),
        ("_TUPLE", "collection", ["tuple item"]),
        ("_SET", "collection", ["set item"]),
    ]
    assert (gaps[0].source_file, gaps[0].lineno) == ("f.py", 2)
    assert extract_constants("_A = 'never closed", "f.py") == []


def test_tier1_extraction_2_units_are_measured_stripped():
    source = "_STATUS = '500 '\n_ITEMS = ['  ab  ', '  abcd  ']\n"
    assert [units(g) for g in extract_constants(source, "f.py")] == [["abcd"]]

    compared = extract_comparison_literals("x == '  42  '\nx == '  4242  '\n", "f.py")
    assert [units(g) for g in compared] == [["4242"]]


def test_tier1b_extraction_1_scopes_operators_and_dedupe():
    source = (
        "flag = mode == 'module literal'\n"
        "def outer(z):\n"
        "    def inner():\n"
        "        return z == 'inner literal'\n"
        "    return z == 'outer literal' or z == 'outer literal' or z == 'abc'\n"
        "async def waiter(z): return z == 'async literal'\n"
        "def not_equal(x): return x != 'one operand'\n"
        "def inside(x): return x in 'inside operand'\n"
        "def outside(x): return x not in 'outside operand'\n"
        "def ordered(x): return x < 'ordered operand'\n"
    )
    gaps = extract_comparison_literals(source, "f.py")

    assert {g.name: units(g) for g in gaps} == {
        "<module>": ["module literal"],
        "inner": ["inner literal"],
        "outer": ["outer literal"],
        "waiter": ["async literal"],
        "not_equal": ["one operand"],
        "inside": ["inside operand"],
        "outside": ["outside operand"],
    }
    assert {g.kind for g in gaps} == {"comparison"}
    assert extract_comparison_literals("x == 'never closed", "f.py") == []


def test_tier1b_extraction_2_collections_and_chains():
    source = (
        "def a(x): return x not in ('MAX_TOKENS', 'LENGTH', 12345)\n"
        "def b(x): return x in ['list_one', 'list_two']\n"
        "def c(x): return 'low end' < x == 'top end'\n"
        "def d(x): return x in {'set_one'}\n"
    )
    assert {g.name: units(g) for g in extract_comparison_literals(source, "f.py")} == {
        "a": ["MAX_TOKENS", "LENGTH"],
        "b": ["list_one", "list_two"],
        "c": ["low end", "top end"],
        "d": ["set_one"],
    }


def test_tier1b_extraction_3_same_named_functions(tmp_path):
    source = (
        "class A:\n"
        "    def run(self, x):\n"
        "        return x == 'alpha literal'\n"
        "class B:\n"
        "    def run(self, x):\n"
        "        return x == 'beta literal'\n"
    )
    make_tree(tmp_path, source)
    assert [(g.name, g.lineno) for g in build_report(tmp_path).gaps] == [("run", 3), ("run", 6)]

    write(tmp_path, "promotion-gaps.toml", '[allow]\nrun = "reviewed"\n')
    report = build_report(tmp_path)

    assert [(g.suppressed, g.suppress_reason) for g in report.constants] == [(True, "reviewed")] * 2
    assert report.gaps == []


def test_tier1b_extraction_4_line_is_first_in_source_order():
    deeper_first = (
        "def f(x):\n"
        "    if x:\n"
        "        if x:\n"
        "            x == 'deep literal'\n"
        "    x == 'shallow literal'\n"
    )
    (gap,) = extract_comparison_literals(deeper_first, "f.py")
    assert (gap.lineno, units(gap)) == (4, ["deep literal", "shallow literal"])

    decorated = (
        "@pytest.mark.skipif(MODE == 'decorator value', reason='r')\n"
        "def f(x, y=MODE == 'default value') -> (MODE == 'return value'):\n"
        "    return x == 'body value'\n"
    )
    (gap,) = extract_comparison_literals(decorated, "f.py")
    assert (gap.name, gap.lineno) == ("f", 1)
    assert units(gap) == ["decorator value", "default value", "return value", "body value"]


def test_tier1b_class_bodies_and_lambdas_form_no_scope():
    source = (
        "class C:\n    flag = MODE == 'class body'\n"
        "def f():\n    return lambda x: x == 'lambda body'\n"
    )
    assert {g.name: units(g) for g in extract_comparison_literals(source, "f.py")} == {
        "<module>": ["class body"],
        "f": ["lambda body"],
    }


def test_tier1b_through_build_report_1(tmp_path):
    make_tree(tmp_path, "def poll(out):\n    return 'quota exhausted' in out\n")

    report = build_report(tmp_path)

    (gap,) = report.gaps
    assert (gap.name, gap.kind, gap.missing) == ("poll", "comparison", ["quota exhausted"])

    write(tmp_path, ".ai/_directives/d.md", "Stop on quota exhausted.")
    flipped = build_report(tmp_path)

    assert [(g.name, g.verdict) for g in flipped.constants] == [("poll", "COVERED")]
    assert flipped.gaps == []


def test_tier2_1_symbols():
    source = (
        "def public(): pass\n"
        "async def _hidden():\n    def nested(): pass\n"
        "def __getattr__(name): pass\n"
        "x = 1\n"
        "class Shown:\n"
        "    def run(self): pass\n"
        "    async def wait(self): pass\n"
        "    def _secret(self): pass\n"
        "    def __init__(self): pass\n"
        "class _Quiet: pass\n"
    )
    assert [(s.name, s.kind, s.lineno) for s in extract_symbols(source, "f.py")] == [
        ("public", "function", 1),
        ("_hidden", "private function", 2),
        ("Shown", "class", 6),
        ("run", "method", 7),
        ("wait", "method", 8),
        ("_Quiet", "private class", 11),
    ]
    assert extract_symbols("def (", "f.py") == []


# --- Prose and suppressions ----------------------------------------------------------------------


def test_prose_1_union_and_missing(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_directive_prose(tmp_path)
    (tmp_path / ".ai/_directives").mkdir(parents=True)
    with pytest.raises(FileNotFoundError):
        load_directive_prose(tmp_path)

    write(tmp_path, ".ai/_directives/b.md", "beta")
    write(tmp_path, ".ai/_directives/a.md", "here")

    assert load_directive_prose(tmp_path) == "here beta"


def test_prose_2_archive_prescribes_nothing(tmp_path):
    make_tree(tmp_path, "_A = 'archived literal'\n")
    write(tmp_path, ".ai/_directives/archive/old.md", "archived literal")

    assert "archived literal" not in load_directive_prose(tmp_path)
    assert [g.name for g in build_report(tmp_path).gaps] == ["_A"]


def test_prose_3_suppression_file(tmp_path):
    assert load_suppressions(tmp_path) == {}

    write(tmp_path, "promotion-gaps.toml", '[allow]\n_A = "reviewed"\n')
    assert load_suppressions(tmp_path) == {"_A": "reviewed"}

    for bad in ('[allow]\n_A = "  "\n', "[allow]\n_A = 3\n", 'allow = "yes"\n'):
        write(tmp_path, "promotion-gaps.toml", bad)
        with pytest.raises(ValueError):
            load_suppressions(tmp_path)


@pytest.mark.parametrize(
    "text, key",
    [
        ('[allowed]\n_A = "ok"\n', "allowed"),
        ('_A = "ok"\n', "_A"),
        ('[allow]\n_A = "ok"\n[extra]\n_B = "ok"\n', "extra"),
    ],
    ids=["prose_4_allowed", "prose_4_bare_key", "prose_4_extra_table"],
)
def test_prose_4_unknown_keys(tmp_path, text, key):
    write(tmp_path, "promotion-gaps.toml", text)

    with pytest.raises(ValueError) as error:
        load_suppressions(tmp_path)

    assert repr(key) in str(error.value)


def test_a_suppression_file_without_an_allow_table_raises(tmp_path):
    write(tmp_path, "promotion-gaps.toml", "# nothing allowed yet\n")

    with pytest.raises(ValueError):
        load_suppressions(tmp_path)


# --- The detector --------------------------------------------------------------------------------


def test_detector_1_writing_the_literal_flips_the_verdict(tmp_path):
    make_tree(tmp_path, "_KNOWN = 'stated value'\n_LOST = 'unstated value'\n", "a stated value")

    report = build_report(tmp_path)

    found = by_name(report.constants)
    assert (found["_KNOWN"].verdict, found["_LOST"].verdict) == ("COVERED", "GAP")
    assert report.gaps == [found["_LOST"]]
    assert (report.tree_root, report.prose_root) == (tmp_path, tmp_path)
    assert found["_LOST"].source_file == _SOURCE

    write(tmp_path, ".ai/_directives/d.md", "a stated value and an unstated value")
    assert by_name(build_report(tmp_path).constants)["_LOST"].verdict == "COVERED"


def test_detector_2_suppression_stops_the_gate(tmp_path):
    make_tree(tmp_path, "_LOST = 'unstated value'\n")
    assert build_report(tmp_path).has_findings is True

    write(tmp_path, "promotion-gaps.toml", '[allow]\n_LOST = "local detail"\n')
    report = build_report(tmp_path)

    (constant,) = report.constants
    assert (constant.suppressed, constant.suppress_reason) == (True, "local detail")
    assert report.gaps == []
    assert report.has_findings is False


def test_detector_3_leads_are_names_the_prose_lacks(tmp_path):
    source = (
        "def named_function(): pass\ndef unnamed_function(): pass\ndef absent_function(): pass\n"
    )
    make_tree(tmp_path, source, "`named_function()` and unnamed_functions")

    assert [s.name for s in build_report(tmp_path).symbols] == ["absent_function"]


def test_detector_4_score_normalizes_the_unit():
    unit = GapUnit("multi    word   literal")

    promotion._score([unit], "a multi word literal here")

    assert unit.covered is True


def test_detector_5_no_rich_import():
    tree = ast.parse(Path(promotion.__file__).read_text(encoding="utf-8"))
    roots = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots += [alias.name.split(".")[0] for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            roots.append(node.module.split(".")[0])

    assert roots
    assert not {"rich", "pydantic", "anthropic"} & set(roots)


def test_detector_6_both_tiers_sort_together(tmp_path):
    source = "def f(x):\n    return x == 'compared value'\n_A = 'constant value'\n"
    make_tree(tmp_path, source)
    write(tmp_path, "modules/core/scripts/zz.py", "_Z = 'script value'\n")
    write(tmp_path, "modules/aaa/src/first.py", "\n\n\n\n_B = 'other value'\n")

    assert [(g.source_file, g.lineno) for g in build_report(tmp_path).constants] == [
        ("modules/aaa/src/first.py", 5),
        ("modules/core/scripts/zz.py", 1),
        (_SOURCE, 2),
        (_SOURCE, 3),
    ]


# --- The build's prose root ----------------------------------------------------------------------


def test_build_prose_root_2_a_build_with_directives_uses_its_own(tmp_path):
    make_tree(tmp_path, "_ROOT = 'root source'\n", "build literal stated by the root")
    write(tmp_path, "promotion-gaps.toml", '[allow]\n_A = "the root allows it"\n')
    build = tmp_path / "data" / "b1"
    write(build, _SOURCE, "_A = 'build literal'\n")
    write(build, ".ai/_directives/own.md", "says nothing")

    report = build_report(tmp_path, build="b1")

    assert report.prose_root == build
    assert [g.name for g in report.gaps] == ["_A"]

    (build / ".ai/_directives/own.md").unlink()
    assert resolve_prose_root(tmp_path, build) == build
    with pytest.raises(FileNotFoundError):
        build_report(tmp_path, build="b1")


def test_a_build_that_does_not_exist_is_named(tmp_path):
    make_tree(tmp_path, "_A = 'root source'\n")

    with pytest.raises(FileNotFoundError, match="no-such-build"):
        build_report(tmp_path, build="no-such-build")


# --- The flat layout -----------------------------------------------------------------------------


def test_flat_layout_1_root_under_tests(tmp_path):
    root = tmp_path / "tests" / "tree"
    write(root, "modules/core/src/app.py")
    write(root, "modules/core/src/tests/test_app.py")

    assert relative(root) == ["modules/core/src/app.py"]


def test_flat_layout_2_top_level_packages_only(tmp_path):
    root = tmp_path / "tests" / "tree"
    for name in (
        "pkg/__init__.py",
        "pkg/sub/deep.py",
        "pkg/__pycache__/cached.py",
        "pkg/tests/test_pkg.py",
        "other/__init__.py",
        ".hidden/__init__.py",
        "plain/module.py",
        "scaffold/console/pkg/__init__.py",
        "loose.py",
    ):
        write(root, name)

    assert relative(root) == ["other/__init__.py", "pkg/__init__.py", "pkg/sub/deep.py"]


def test_flat_layout_3_modules_wins(tmp_path):
    write(tmp_path, "modules/core/src/app.py")
    write(tmp_path, "modules/core/scripts/run.py")
    write(tmp_path, "pkg/__init__.py")

    assert relative(tmp_path) == ["modules/core/scripts/run.py", "modules/core/src/app.py"]


def test_flat_layout_4_neither_layout_raises(tmp_path):
    write(tmp_path, "loose.py")

    with pytest.raises(FileNotFoundError) as error:
        iter_source_files(tmp_path)

    assert str(error.value) == f"no modules/ directory and no top-level package under {tmp_path}"
