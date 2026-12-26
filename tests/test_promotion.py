"""The promotion-gap detector: extraction, prose, suppression, scoring, layout."""

import ast
from pathlib import Path

import pytest

from delta_console import promotion
from delta_console.promotion import (
    ConstantGap,
    GapUnit,
    _score,
    build_report,
    extract_comparison_literals,
    extract_constants,
    extract_symbols,
    iter_source_files,
    load_directive_prose,
    load_suppressions,
    resolve_prose_root,
    resolve_tree_root,
)


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _tree(tmp_path: Path, source: str, prose: str, *, name: str = "root") -> Path:
    """A synthetic parent: one module source file and one directive."""
    root = tmp_path / name
    _write(root / "modules" / "core" / "src" / "mod.py", source)
    _write(root / ".ai" / "_directives" / "d.md", prose)
    return root


# --- Verdict ---------------------------------------------------------------------------------


def test_verdict_1_covered_gap_partial_and_missing():
    def gap(*covered):
        units = [GapUnit(f"unit-{i}", c) for i, c in enumerate(covered)]
        return ConstantGap("_X", "a.py", 1, "collection", units)

    assert gap(True, True).verdict == "COVERED"
    assert gap(False, False).verdict == "GAP"
    partial = gap(True, False, False)
    assert partial.verdict == "PARTIAL"
    assert partial.missing == ["unit-1", "unit-2"]
    assert gap(True).missing == []


def test_report_defaults_are_independent():
    a = promotion.PromotionGapReport(Path("a"))
    b = promotion.PromotionGapReport(Path("b"))
    a.constants.append(ConstantGap("_A", "a.py", 1, "string"))
    assert b.constants == [] and b.symbols == [] and b.prose_root is None
    assert ConstantGap("_A", "a.py", 1, "string").units == []


# --- Tier 1 ----------------------------------------------------------------------------------


def test_tier1_extraction_1_strings_regex_collections():
    source = (
        "import re\n"
        "_TEXT = '''\n  first line  \n\n  second line\n'''\n"
        "_PATTERN = re.compile(r'^abc[0-9]+$', re.I)\n"
        "_LIST = ['alpha', 'ab', 7]\n"
        "_TUPLE = ('beta1', 'gamma')\n"
        "_SET: set = {'delta'}\n"
        "_BARE = compile('shouldnt show')\n"
        "_NUM = 12345\n_FLAG = True\n_MAP = {'k': 'valuevalue'}\n"
        "lower = 'not constant'\n"
        "_ALL_SHORT = ['ab', 'cd']\n"
    )
    found = {c.name: c for c in extract_constants(source, "m.py")}
    assert set(found) == {"_TEXT", "_PATTERN", "_LIST", "_TUPLE", "_SET"}
    assert found["_TEXT"].kind == "string"
    assert [u.text for u in found["_TEXT"].units] == ["first line", "second line"]
    assert found["_TEXT"].lineno == 2
    assert found["_PATTERN"].kind == "regex"
    assert [u.text for u in found["_PATTERN"].units] == ["^abc[0-9]+$"]
    assert found["_LIST"].kind == "collection"
    assert [u.text for u in found["_LIST"].units] == ["alpha"]
    assert [u.text for u in found["_TUPLE"].units] == ["beta1", "gamma"]
    assert [u.text for u in found["_SET"].units] == ["delta"]
    assert all(u.covered is False for c in found.values() for u in c.units)
    assert all(c.source_file == "m.py" for c in found.values())


def test_tier1_extraction_1_syntax_error_returns_empty():
    assert extract_constants("_A = (", "m.py") == []
    assert extract_comparison_literals("if x ==", "m.py") == []
    assert extract_symbols("def (", "m.py") == []


def test_tier1_extraction_2_units_measured_after_stripping():
    source = "_A = '500 '\n_B = ['  ab  ', 'keep this']\n_C = '  ab \\n   xy  '\n"
    found = {c.name: c for c in extract_constants(source, "m.py")}
    assert set(found) == {"_B"}
    assert [u.text for u in found["_B"].units] == ["keep this"]
    comparison = extract_comparison_literals("def f(x):\n    return x == '  42  '\n", "m.py")
    assert comparison == []


# --- Tier 1b ---------------------------------------------------------------------------------


def test_tier1b_extraction_1_function_body_scopes_and_dedup():
    source = (
        "def outer(x):\n"
        "    if x == 'outer value':\n"
        "        pass\n"
        "    def inner(y):\n"
        "        return y != 'inner value' or y == 'inner value' or y in 'ab'\n"
        "    return x in 'outer value'\n"
        "if MODE == 'module value':\n"
        "    pass\n"
        "class K:\n"
        "    ok = MODE == 'class value'\n"
        "f = lambda z: z == 'lambda value'\n"
        "n = 3 == 3\n"
        "q = x < 'not compared op'\n"
    )
    gaps = extract_comparison_literals(source, "m.py")
    by_name = {g.name: g for g in gaps}
    assert set(by_name) == {"outer", "inner", "<module>"}
    assert all(g.kind == "comparison" for g in gaps)
    assert [u.text for u in by_name["outer"].units] == ["outer value"]
    assert [u.text for u in by_name["inner"].units] == ["inner value"]
    assert [u.text for u in by_name["<module>"].units] == [
        "module value", "class value", "lambda value",
    ]
    assert by_name["outer"].lineno == 2 and by_name["inner"].lineno == 5
    assert by_name["<module>"].lineno == 7


def test_tier1b_extraction_2_collection_elements():
    source = (
        "def f(reason):\n"
        "    return reason not in ('MAX_TOKENS', 'LENGTH', 5, 'ab')\n"
        "def g(x):\n"
        "    return x in [1, 2, 3]\n"
        "def h(x):\n"
        "    return x == {'ONE_ITEM', 'ONE_ITEM'}\n"
    )
    by_name = {g.name: g for g in extract_comparison_literals(source, "m.py")}
    assert [u.text for u in by_name["f"].units] == ["MAX_TOKENS", "LENGTH"]
    assert "g" not in by_name
    assert [u.text for u in by_name["h"].units] == ["ONE_ITEM"]


def test_tier1b_extraction_2_a_chain_with_one_matching_operator_yields_every_operand():
    source = "def f(x):\n    return 'low end' < x == 'top end'\n"
    (gap,) = extract_comparison_literals(source, "m.py")
    assert [u.text for u in gap.units] == ["low end", "top end"]


def test_tier1b_extraction_3_same_named_functions_are_two_gaps(tmp_path):
    source = (
        "class A:\n"
        "    def run(self, x):\n"
        "        return x == 'literal in a'\n"
        "class B:\n"
        "    def run(self, x):\n"
        "        return x == 'literal in b'\n"
    )
    gaps = extract_comparison_literals(source, "m.py")
    assert [(g.name, g.lineno) for g in gaps] == [("run", 3), ("run", 6)]
    root = _tree(tmp_path, source, "unrelated prose")
    _write(root / "promotion-gaps.toml", '[allow]\nrun = "reviewed"\n')
    report = build_report(root)
    runs = [c for c in report.constants if c.name == "run"]
    assert len(runs) == 2
    assert all(c.suppressed and c.suppress_reason == "reviewed" for c in runs)
    assert report.gaps == [] and not report.has_findings


def test_tier1b_extraction_4_lineno_is_first_in_source_order():
    source = (
        "import pytest\n"                                                    # 1
        "\n"                                                                 # 2
        "@pytest.mark.skipif(MODE == 'decorator value', reason='r')\n"       # 3
        "def f(x):\n"                                                        # 4
        "    if x == 'body value':\n"                                        # 5
        "        pass\n"
        "\n"
        "def g(x):\n"                                                        # 8
        "    def deep(y):\n"                                                 # 9
        "        return y == 'deep value'\n"                                 # 10
        "    return x == 'shallow later'\n"                                  # 11
        "\n"
        "def h(x, d=('default one' == x)):\n"                                # 13
        "    return x == 'h body'\n"                                         # 14
    )
    by_name = {g.name: g for g in extract_comparison_literals(source, "m.py")}
    assert by_name["f"].lineno == 3
    assert [u.text for u in by_name["f"].units] == ["decorator value", "body value"]
    assert "<module>" not in by_name
    assert by_name["g"].lineno == 11
    assert by_name["deep"].lineno == 10
    assert by_name["h"].lineno == 13
    assert by_name["h"].units[0].text == "default one"


def test_tier1b_through_1_build_report_scores_comparisons(tmp_path):
    source = "def classify(reason):\n    return reason == 'content_filtered'\n"
    root = _tree(tmp_path, source, "the directive says nothing relevant")
    report = build_report(root)
    assert [(c.name, c.kind, c.missing) for c in report.gaps] == [
        ("classify", "comparison", ["content_filtered"])
    ]
    assert report.gaps[0].verdict == "GAP" and report.has_findings
    _write(root / ".ai" / "_directives" / "d.md", "the stop reason content_filtered is handled")
    flipped = build_report(root)
    assert [c.verdict for c in flipped.constants if c.name == "classify"] == ["COVERED"]
    assert flipped.gaps == []


# --- Tier 2 ----------------------------------------------------------------------------------


def test_tier2_1_symbols():
    source = (
        "def pub(): pass\n"
        "async def apub(): pass\n"
        "def _priv(): pass\n"
        "def __dunder__(): pass\n"
        "class Shown:\n"
        "    def run(self): pass\n"
        "    def _hidden(self): pass\n"
        "    def __init__(self): pass\n"
        "    async def go(self): pass\n"
        "class _Hidden: pass\n"
        "x = 1\n"
    )
    leads = extract_symbols(source, "m.py")
    assert [(s.name, s.kind) for s in leads] == [
        ("pub", "function"),
        ("apub", "function"),
        ("_priv", "private function"),
        ("Shown", "class"),
        ("run", "method"),
        ("go", "method"),
        ("_Hidden", "private class"),
    ]
    assert leads[0].source_file == "m.py" and leads[0].lineno == 1


# --- Prose and suppressions ------------------------------------------------------------------


def test_prose_1_union_and_missing_or_empty(tmp_path):
    root = tmp_path / "t"
    with pytest.raises(FileNotFoundError):
        load_directive_prose(root)
    (root / ".ai" / "_directives").mkdir(parents=True)
    with pytest.raises(FileNotFoundError):
        load_directive_prose(root)
    _write(root / ".ai" / "_directives" / "a.md", "alpha   text\n\nhere")
    _write(root / ".ai" / "_directives" / "b.md", "beta\ttext")
    _write(root / ".ai" / "_directives" / "c.txt", "ignored words")
    prose = load_directive_prose(root)
    assert "alpha text here" in prose and "beta text" in prose
    assert "ignored" not in prose


def test_prose_2_archive_prescribes_nothing(tmp_path):
    source = "_ONLY_ARCHIVED = 'only the archive states this'\n"
    root = _tree(tmp_path, source, "live prose")
    _write(root / ".ai" / "_directives" / "archive" / "old.md", "only the archive states this")
    prose = load_directive_prose(root)
    assert "only the archive" not in prose
    assert [c.name for c in build_report(root).gaps] == ["_ONLY_ARCHIVED"]


def test_prose_3_suppression_loading(tmp_path):
    assert load_suppressions(tmp_path) == {}
    _write(tmp_path / "promotion-gaps.toml", '[allow]\n_A = "  reviewed  "\n_B = "other"\n')
    assert load_suppressions(tmp_path) == {"_A": "reviewed", "_B": "other"}
    _write(tmp_path / "promotion-gaps.toml", "")
    assert load_suppressions(tmp_path) == {}


@pytest.mark.parametrize(
    "text",
    ['[allow]\n_A = ""\n', '[allow]\n_A = "   "\n', "[allow]\n_A = 3\n", 'allow = "x"\n'],
)
def test_prose_3_bad_allow_raises(tmp_path, text):
    _write(tmp_path / "promotion-gaps.toml", text)
    with pytest.raises(ValueError):
        load_suppressions(tmp_path)


@pytest.mark.parametrize(
    "text, key",
    [
        ('[allowed]\n_A = "ok"\n', "allowed"),
        ('_A = "ok"\n', "_A"),
        ('[allow]\n_A = "ok"\n[extra]\nx = "y"\n', "extra"),
    ],
)
def test_prose_4_other_top_level_keys_raise_naming_the_key(tmp_path, text, key):
    _write(tmp_path / "promotion-gaps.toml", text)
    with pytest.raises(ValueError, match=key):
        load_suppressions(tmp_path)


# --- Detector --------------------------------------------------------------------------------


def test_detector_1_self_validation_flip(tmp_path):
    source = "_STATED = 'the stated literal'\n_MISSING = 'a literal nobody wrote'\n"
    root = _tree(tmp_path, source, "prose with the stated literal inside")
    report = build_report(root)
    verdicts = {c.name: c.verdict for c in report.constants}
    assert verdicts == {"_STATED": "COVERED", "_MISSING": "GAP"}
    assert [c.name for c in report.gaps] == ["_MISSING"]
    assert report.constants[1].source_file == "modules/core/src/mod.py"
    assert report.tree_root == root and report.prose_root == root

    _write(
        root / ".ai" / "_directives" / "d.md",
        "prose with the stated literal inside and a literal nobody wrote",
    )
    flipped = build_report(root)
    assert {c.name: c.verdict for c in flipped.constants}["_MISSING"] == "COVERED"
    assert flipped.gaps == []


def test_detector_2_suppressed_gap_leaves_report_gaps(tmp_path):
    root = _tree(tmp_path, "_MISSING = 'a literal nobody wrote'\n", "prose")
    assert build_report(root).has_findings
    _write(root / "promotion-gaps.toml", '[allow]\n_MISSING = "reviewed: internal"\n')
    report = build_report(root)
    (constant,) = report.constants
    assert constant.suppressed and constant.suppress_reason == "reviewed: internal"
    assert constant.verdict == "GAP"
    assert report.gaps == [] and not report.has_findings


def test_detector_3_tier2_lead_iff_name_absent_from_prose(tmp_path):
    source = "def named_function(): pass\ndef unnamed_function(): pass\n"
    root = _tree(tmp_path, source, "the named_function is described")
    assert [s.name for s in build_report(root).symbols] == ["unnamed_function"]
    _write(root / ".ai" / "_directives" / "d.md", "named_function and unnamed_function")
    assert build_report(root).symbols == []


def test_detector_4_score_normalizes_whitespace():
    units = [GapUnit("multi    word   literal"), GapUnit("not   there")]
    _score(units, promotion._normalize("it says multi word literal here"))
    assert [u.covered for u in units] == [True, False]
    assert promotion._normalize("  a \n\t b  ") == "a b"


def test_detector_4_multi_space_literal_through_build_report(tmp_path):
    root = _tree(tmp_path, "_SPACED = 'multi    word   literal'\n", "it says multi word\nliteral")
    assert build_report(root).gaps == []


def test_detector_5_promotion_module_imports_no_rich():
    tree = ast.parse(Path(promotion.__file__).read_text(encoding="utf-8"))
    roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.split(".")[0])
    assert "rich" not in roots
    assert not roots & {"anthropic", "pydantic", "app", "delta", "modules"}


def test_build_report_sorts_by_file_and_line(tmp_path):
    root = tmp_path / "root"
    _write(root / ".ai" / "_directives" / "d.md", "prose")
    _write(root / "modules" / "m" / "src" / "b.py", "_ZZZZ = 'zzzz value'\n")
    _write(root / "modules" / "m" / "src" / "a.py", "\n\n_LATE = 'late value'\n_EARLY = 'early value'\n")
    report = build_report(root)
    assert [(c.source_file, c.lineno) for c in report.constants] == [
        ("modules/m/src/a.py", 3), ("modules/m/src/a.py", 4), ("modules/m/src/b.py", 1),
    ]


# --- The build's prose root ------------------------------------------------------------------


def _parent_with_build(tmp_path: Path, build_has_directives: bool) -> Path:
    root = tmp_path / "parent"
    _write(root / ".ai" / "_directives" / "d.md", "parent prose names parent_named_value")
    _write(root / "promotion-gaps.toml", '[allow]\n_ALLOWED = "parent reviewed"\n')
    build = root / "data" / "b1"
    _write(
        build / "modules" / "m" / "src" / "x.py",
        "_NAMED = 'parent_named_value'\n_ALLOWED = 'allowed value'\n_OTHER = 'other value'\n",
    )
    if build_has_directives:
        _write(build / ".ai" / "_directives" / "own.md", "own prose names own_value only")
    return root


def test_prose_root_1_build_without_directives_uses_the_roots(tmp_path):
    root = _parent_with_build(tmp_path, False)
    report = build_report(root, build="b1")
    assert report.tree_root == root / "data" / "b1" and report.prose_root == root
    verdicts = {c.name: (c.verdict, c.suppressed) for c in report.constants}
    assert verdicts == {
        "_NAMED": ("COVERED", False), "_ALLOWED": ("GAP", True), "_OTHER": ("GAP", False),
    }
    assert [c.name for c in report.gaps] == ["_OTHER"]
    assert resolve_prose_root(root, root / "data" / "b1") == root


def test_prose_root_2_build_with_directives_uses_its_own(tmp_path):
    root = _parent_with_build(tmp_path, True)
    report = build_report(root, build="b1")
    assert report.prose_root == root / "data" / "b1"
    assert {c.name: c.verdict for c in report.constants}["_NAMED"] == "GAP"
    assert not any(c.suppressed for c in report.constants)


def test_resolve_tree_root(tmp_path):
    assert resolve_tree_root(tmp_path, None) == tmp_path
    (tmp_path / "data" / "b1").mkdir(parents=True)
    assert resolve_tree_root(tmp_path, "b1") == tmp_path / "data" / "b1"
    with pytest.raises(FileNotFoundError):
        resolve_tree_root(tmp_path, "nope")


# --- Flat layout and iter_source_files -------------------------------------------------------


def test_modules_layout_scans_src_and_scripts(tmp_path):
    root = tmp_path / "r"
    for rel in (
        "modules/a/src/pkg/one.py",
        "modules/a/src/pkg/tests/skip.py",
        "modules/a/src/pkg/__pycache__/c.py",
        "modules/a/scripts/run.py",
        "modules/a/scripts/sub/nested.py",
        "modules/a/other/no.py",
        "modules/b/src/two.py",
    ):
        _write(root / rel, "x = 1\n")
    rels = [p.relative_to(root).as_posix() for p in iter_source_files(root)]
    assert rels == sorted(
        ["modules/a/src/pkg/one.py", "modules/a/scripts/run.py", "modules/b/src/two.py"]
    )


def test_flat_layout_1_root_under_tests_still_scans(tmp_path):
    root = tmp_path / "tests" / "root"
    _write(root / "modules" / "m" / "src" / "mod.py", "x = 1\n")
    _write(root / "modules" / "m" / "src" / "tests" / "t.py", "x = 1\n")
    assert [p.name for p in iter_source_files(root)] == ["mod.py"]


def test_flat_layout_2_top_level_packages(tmp_path):
    root = tmp_path / "tests" / "flat"
    _write(root / "pkg" / "__init__.py", "")
    _write(root / "pkg" / "mod.py", "x = 1\n")
    _write(root / "pkg" / "sub" / "deep.py", "x = 1\n")
    _write(root / "pkg" / "__pycache__" / "junk.py", "x = 1\n")
    _write(root / "pkg" / "tests" / "test_x.py", "x = 1\n")
    _write(root / ".hidden" / "__init__.py", "")
    _write(root / ".hidden" / "h.py", "x = 1\n")
    _write(root / "noinit" / "n.py", "x = 1\n")
    _write(root / "scaffold" / "console" / "pkg" / "__init__.py", "")
    _write(root / "scaffold" / "console" / "pkg" / "nested.py", "x = 1\n")
    _write(root / "loose.py", "x = 1\n")
    rels = [p.relative_to(root).as_posix() for p in iter_source_files(root)]
    assert rels == ["pkg/__init__.py", "pkg/mod.py", "pkg/sub/deep.py"]


def test_flat_layout_3_modules_wins_over_a_package(tmp_path):
    root = tmp_path / "r"
    _write(root / "modules" / "m" / "src" / "mod.py", "x = 1\n")
    _write(root / "pkg" / "__init__.py", "")
    _write(root / "pkg" / "other.py", "x = 1\n")
    assert [p.relative_to(root).as_posix() for p in iter_source_files(root)] == [
        "modules/m/src/mod.py"
    ]


def test_flat_layout_4_neither_raises(tmp_path):
    root = tmp_path / "empty"
    _write(root / "loose.py", "x = 1\n")
    _write(root / "dir" / "a.py", "x = 1\n")
    with pytest.raises(FileNotFoundError, match="no modules/ directory and no top-level package"):
        iter_source_files(root)
