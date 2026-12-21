"""§4.1 the promotion-gap detector: `delta_console.promotion` (§7.1 Verdict ... Flat layout)."""

import ast
from pathlib import Path

import pytest

from delta_console.promotion import (
    ConstantGap,
    GapUnit,
    PromotionGapReport,
    SymbolLead,
    _normalize,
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


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def make_tree(root: Path, source: str, prose: str, *, allow: str | None = None) -> Path:
    """A modular synthetic tree holding one source file and one directive."""
    write(root / "modules" / "m" / "src" / "mod.py", source)
    write(root / ".ai" / "_directives" / "d.md", prose)
    if allow is not None:
        write(root / "promotion-gaps.toml", allow)
    return root


def units(extracted: list[ConstantGap], name: str) -> list[str]:
    return [u.text for gap in extracted if gap.name == name for u in gap.units]


# ---- Verdict 1 ---------------------------------------------------------------------------------


def test_verdict_1_covered_gap_partial_and_missing():
    def gap(*flags):
        return ConstantGap("_X", "f.py", 1, "collection", [GapUnit(f"unit{i}", c) for i, c in enumerate(flags)])

    assert gap(True, True).verdict == "COVERED"
    assert gap(False, False).verdict == "GAP"
    assert gap(True, False).verdict == "PARTIAL"
    assert gap(False, True, False).missing == ["unit0", "unit2"]
    assert gap(True).missing == []


def test_verdict_1_defaults_are_independent_per_instance():
    a, b = ConstantGap("_A", "f", 1, "string"), ConstantGap("_B", "f", 1, "string")
    a.units.append(GapUnit("abcd"))
    assert b.units == []
    r1, r2 = PromotionGapReport(Path("x")), PromotionGapReport(Path("y"))
    r1.constants.append(a)
    assert r2.constants == [] and r2.symbols == [] and r2.prose_root is None


# ---- Tier 1 extraction -------------------------------------------------------------------------


def test_t1_1_string_regex_collection_and_what_is_ignored():
    source = (
        'import re\n'
        '_MSG = "first line\\n\\n  second line  \\nab"\n'
        '_PAT = re.compile(r"^[a-z]+-\\d+$", re.I)\n'
        '_NAMES = ["alpha", "be", "gamma"]\n'
        '_TUP: tuple = ("delta!", 5)\n'
        '_SET = {"epsilon"}\n'
        '_BARE = compile("not a regex")\n'
        '_NUM = 12345\n'
        '_FLAG = True\n'
        '_MAP = {"key": "value"}\n'
        'lower_name = "ignored text"\n'
        'Camel = "ignored text"\n'
    )
    got = extract_constants(source, "a.py")
    by_name = {g.name: g for g in got}
    assert set(by_name) == {"_MSG", "_PAT", "_NAMES", "_TUP", "_SET"}
    assert by_name["_MSG"].kind == "string"
    assert units(got, "_MSG") == ["first line", "second line"]
    assert by_name["_PAT"].kind == "regex" and units(got, "_PAT") == ["^[a-z]+-\\d+$"]
    assert by_name["_NAMES"].kind == "collection" and units(got, "_NAMES") == ["alpha", "gamma"]
    assert units(got, "_TUP") == ["delta!"]
    assert units(got, "_SET") == ["epsilon"]
    assert by_name["_MSG"].lineno == 2 and by_name["_PAT"].lineno == 3
    assert extract_constants("def broken(:\n", "a.py") == []


def test_t1_1_a_function_local_constant_and_a_zero_unit_constant_are_skipped():
    source = '_SHORT = "abc"\ndef f():\n    _LOCAL = "local value"\n'
    assert extract_constants(source, "a.py") == []


def test_t1_2_units_are_measured_after_stripping():
    source = '_CODE = "500 "\n_ELEMS = ["  ab  ", "  abcd  "]\n_KEEP = "   abcd   "\n'
    got = extract_constants(source, "a.py")
    assert [g.name for g in got] == ["_ELEMS", "_KEEP"]
    assert units(got, "_ELEMS") == ["abcd"]
    assert units(got, "_KEEP") == ["abcd"]
    assert extract_comparison_literals('def f(x):\n    return x == "  42  "\n', "a.py") == []
    kept = extract_comparison_literals('def f(x):\n    return x == "  4242  "\n', "a.py")
    assert units(kept, "f") == ["4242"]


# ---- Tier 1b extraction ------------------------------------------------------------------------


def test_t1b_1_function_bodies_module_level_nested_scopes_and_dedup():
    source = (
        'MODE = "module literal"\n'
        'if MODE == "module literal":\n'
        '    pass\n'
        'def outer(x):\n'
        '    if x != "outer value" and x == "outer value":\n'
        '        pass\n'
        '    def inner(y):\n'
        '        return y in "inner value" or y == "tin"\n'
        '    return x == "outer two"\n'
        'class K:\n'
        '    def m(self, z):\n'
        '        return z == "method value"\n'
        '    flag = (lambda q: q == "lambda value")\n'
        'bad = 3 == 3\n'
    )
    got = extract_comparison_literals(source, "a.py")
    by_name = {g.name: g for g in got}
    assert set(by_name) == {"<module>", "outer", "inner", "m"}
    assert all(g.kind == "comparison" for g in got)
    assert units(got, "<module>") == ["module literal", "lambda value"]
    assert units(got, "outer") == ["outer value", "outer two"]
    assert units(got, "inner") == ["inner value"]
    assert units(got, "m") == ["method value"]
    assert extract_comparison_literals("def broken(:\n", "a.py") == []


def test_t1b_1_a_non_comparison_operator_yields_nothing():
    assert extract_comparison_literals('def f(x):\n    return x < "abcdef"\n', "a.py") == []


def test_t1b_2_collection_operands_yield_each_string_element():
    source = (
        'def f(reason, n):\n'
        '    if reason not in ("MAX_TOKENS", "LENGTH", 7, n):\n'
        '        return reason in ["list_one", "list_two"] or reason in {"set_one"}\n'
    )
    got = extract_comparison_literals(source, "a.py")
    assert units(got, "f") == ["MAX_TOKENS", "LENGTH", "list_one", "list_two", "set_one"]
    assert extract_comparison_literals('def f(x):\n    return x in (1, 2, None)\n', "a.py") == []


def test_t1b_3_same_named_functions_are_two_gaps_and_one_allowlist_entry_suppresses_both(tmp_path):
    source = (
        'class A:\n'
        '    def run(self, x):\n'
        '        return x == "alpha value"\n'
        '\n'
        'class B:\n'
        '    def run(self, x):\n'
        '        return x == "beta value"\n'
    )
    got = extract_comparison_literals(source, "a.py")
    assert [(g.name, g.lineno) for g in got] == [("run", 3), ("run", 7)]
    root = make_tree(tmp_path, source, "nothing relevant here", allow='[allow]\nrun = "reviewed"\n')
    report = build_report(root)
    runs = [c for c in report.constants if c.name == "run"]
    assert len(runs) == 2 and all(c.suppressed and c.suppress_reason == "reviewed" for c in runs)
    assert report.gaps == [] and not report.has_findings


def test_t1b_4_lineno_is_the_first_compare_in_source_order():
    source = (
        'def f(x):\n'
        '    def g(y):\n'
        '        return y == "deep value"\n'
        '    return x == "shallow value"\n'
    )
    got = {g.name: g for g in extract_comparison_literals(source, "a.py")}
    assert got["g"].lineno == 3 and got["f"].lineno == 4

    # A comparison later in the source but shallower than an earlier one.
    source = (
        'def h(x):\n'
        '    for item in x:\n'
        '        if item == "nested first":\n'
        '            pass\n'
        '    return x == "shallow later"\n'
    )
    assert extract_comparison_literals(source, "a.py")[0].lineno == 3

    decorated = (
        '@pytest.mark.skipif(MODE == "decorator value", reason="r")\n'
        'def test_it(x):\n'
        '    assert x == "body value"\n'
    )
    got = extract_comparison_literals(decorated, "a.py")
    assert len(got) == 1 and got[0].name == "test_it" and got[0].lineno == 1
    assert units(got, "test_it") == ["decorator value", "body value"]


def test_t1b_a_default_and_annotation_belong_to_the_functions_scope():
    source = 'def f(a=(lambda: "x" == "default value")()):\n    pass\n'
    got = extract_comparison_literals(source, "a.py")
    assert [(g.name, g.lineno) for g in got] == [("f", 1)]


# ---- Tier 1b through build_report --------------------------------------------------------------


def test_t1b_through_1_comparison_gates_and_the_prose_flips_it(tmp_path):
    source = 'def classify(reason):\n    return reason == "novel_stop_reason"\n'
    root = make_tree(tmp_path, source, "The directives say nothing of that.")
    report = build_report(root)
    assert [(g.name, g.kind, g.missing, g.verdict) for g in report.gaps] == [
        ("classify", "comparison", ["novel_stop_reason"], "GAP")
    ]
    write(root / ".ai" / "_directives" / "d.md", "The stop reason novel_stop_reason is handled.")
    flipped = build_report(root)
    assert flipped.gaps == []
    assert [c.verdict for c in flipped.constants] == ["COVERED"]


# ---- Tier 2 ------------------------------------------------------------------------------------


def test_t2_1_symbols_include_private_module_level_and_exclude_dunders_and_private_methods():
    source = (
        'def public_fn(): pass\n'
        'async def public_async(): pass\n'
        'def _private_fn(): pass\n'
        'class PublicCls:\n'
        '    def __init__(self): pass\n'
        '    def method(self): pass\n'
        '    def _hidden(self): pass\n'
        '    def __repr__(self): pass\n'
        'class _PrivateCls: pass\n'
        'def __getattr__(name): pass\n'
        'CONSTANT = 1\n'
    )
    got = {(s.name, s.kind) for s in extract_symbols(source, "a.py")}
    assert got == {
        ("public_fn", "function"),
        ("public_async", "function"),
        ("_private_fn", "private function"),
        ("PublicCls", "class"),
        ("method", "method"),
        ("_PrivateCls", "private class"),
    }
    assert all(isinstance(s, SymbolLead) for s in extract_symbols(source, "a.py"))
    assert extract_symbols("def broken(:\n", "a.py") == []


# ---- Prose -------------------------------------------------------------------------------------


def test_prose_1_unions_files_sorted_and_raises_when_missing_or_empty(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_directive_prose(tmp_path)
    (tmp_path / ".ai" / "_directives").mkdir(parents=True)
    with pytest.raises(FileNotFoundError):
        load_directive_prose(tmp_path)
    write(tmp_path / ".ai" / "_directives" / "b.md", "second   file\n\nhere")
    write(tmp_path / ".ai" / "_directives" / "a.md", "first\tfile")
    write(tmp_path / ".ai" / "_directives" / "c.txt", "not markdown")
    assert load_directive_prose(tmp_path) == "first file second file here"


def test_prose_2_an_archived_directive_prescribes_nothing(tmp_path):
    source = '_NOTE = "only the archive says this"\n'
    root = make_tree(tmp_path, source, "live prose")
    write(root / ".ai" / "_directives" / "archive" / "old.md", "only the archive says this")
    assert "archive says" not in load_directive_prose(root)
    assert [g.name for g in build_report(root).gaps] == ["_NOTE"]


def test_prose_3_suppressions(tmp_path):
    assert load_suppressions(tmp_path) == {}
    path = tmp_path / "promotion-gaps.toml"
    path.write_text('[allow]\n_A = "reviewed"\nrun = "other"\n')
    assert load_suppressions(tmp_path) == {"_A": "reviewed", "run": "other"}
    for body in ('[allow]\n_A = "  "\n', "[allow]\n_A = 3\n", 'allow = "x"\n'):
        path.write_text(body)
        with pytest.raises(ValueError):
            load_suppressions(tmp_path)
    path.write_text('[allow]\n_A = "ok"\n[extra]\nk = 1\n')
    with pytest.raises(ValueError, match="extra"):
        load_suppressions(tmp_path)


# ---- Detector ----------------------------------------------------------------------------------


def test_detector_1_the_self_validation_flip(tmp_path):
    source = '_KNOWN = "known literal"\n_UNKNOWN = "missing literal"\n'
    root = make_tree(tmp_path, source, "The directive states known literal only.")
    report = build_report(root)
    verdicts = {c.name: c.verdict for c in report.constants}
    assert verdicts == {"_KNOWN": "COVERED", "_UNKNOWN": "GAP"}
    assert [g.name for g in report.gaps] == ["_UNKNOWN"] and report.has_findings
    write(root / ".ai" / "_directives" / "d.md", "known literal and missing literal")
    flipped = build_report(root)
    assert {c.name: c.verdict for c in flipped.constants}["_UNKNOWN"] == "COVERED"
    assert flipped.gaps == [] and not flipped.has_findings


def test_detector_1_partial_when_only_some_units_are_stated(tmp_path):
    root = make_tree(tmp_path, '_PAIR = ("stated one", "unstated two")\n', "stated one")
    (gap,) = build_report(root).gaps
    assert gap.verdict == "PARTIAL" and gap.missing == ["unstated two"]


def test_detector_2_a_suppressed_gap_is_marked_and_no_longer_gates(tmp_path):
    root = make_tree(
        tmp_path, '_UNKNOWN = "missing literal"\n', "prose", allow='[allow]\n_UNKNOWN = "reviewed"\n'
    )
    report = build_report(root)
    (constant,) = report.constants
    assert constant.suppressed and constant.suppress_reason == "reviewed"
    assert constant.verdict == "GAP"
    assert report.gaps == [] and not report.has_findings


def test_detector_3_a_tier2_lead_appears_iff_its_name_is_absent_from_prose(tmp_path):
    source = "def named_fn(): pass\ndef unnamed_fn(): pass\n"
    root = make_tree(tmp_path, source, "the directive names named_fn.")
    assert [s.name for s in build_report(root).symbols] == ["unnamed_fn"]
    write(root / ".ai" / "_directives" / "d.md", "named_fn and unnamed_fn")
    assert build_report(root).symbols == []


def test_detector_4_scoring_compares_whitespace_normalized_text():
    unit = GapUnit("multi    word   literal")
    _score([unit], _normalize("prose says multi word literal here"))
    assert unit.covered
    other = GapUnit("multi word literal")
    _score([other], _normalize("prose says multi\n   word\tliteral here"))
    assert other.covered
    absent = GapUnit("another literal")
    _score([absent], "multi word literal")
    assert not absent.covered


def test_detector_5_promotion_module_imports_no_rich_and_no_factory_code():
    path = Path(__file__).resolve().parent.parent / "delta_console" / "promotion.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    roots = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots += [alias.name.split(".")[0] for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            roots.append((node.module or "").split(".")[0])
    assert roots, "the module imports something"
    assert "rich" not in roots
    assert not {"app", "delta", "modules", "pydantic", "anthropic"} & set(roots)


def test_build_report_sorts_by_file_then_line_and_combines_tiers(tmp_path):
    write(tmp_path / ".ai" / "_directives" / "d.md", "prose")
    write(
        tmp_path / "modules" / "m" / "src" / "b.py",
        '_B_LATE = "b late literal"\n',
    )
    write(
        tmp_path / "modules" / "m" / "src" / "a.py",
        'def f(x):\n    return x == "a compare"\n_A_CONST = "a const literal"\n',
    )
    report = build_report(tmp_path)
    assert [(c.source_file, c.lineno, c.name) for c in report.constants] == [
        ("modules/m/src/a.py", 2, "f"),
        ("modules/m/src/a.py", 3, "_A_CONST"),
        ("modules/m/src/b.py", 1, "_B_LATE"),
    ]
    assert report.tree_root == tmp_path and report.prose_root == tmp_path
    assert [(s.name, s.source_file) for s in report.symbols] == [("f", "modules/m/src/a.py")]


# ---- The build's prose root --------------------------------------------------------------------


def test_prose_root_1_a_build_without_directives_uses_the_roots_prose_and_allowlist(tmp_path):
    root = tmp_path / "fw"
    write(root / ".ai" / "_directives" / "d.md", "the root names covered literal")
    write(root / "promotion-gaps.toml", '[allow]\n_ALLOWED = "root reviewed"\n')
    write(
        root / "data" / "b1" / "modules" / "m" / "src" / "x.py",
        '_COVERED = "covered literal"\n_ALLOWED = "allowed literal"\n_OPEN = "open literal"\n',
    )
    assert resolve_tree_root(root, "b1") == root / "data" / "b1"
    assert resolve_prose_root(root, root / "data" / "b1") == root
    report = build_report(root, build="b1")
    assert report.tree_root == root / "data" / "b1" and report.prose_root == root
    verdicts = {c.name: (c.verdict, c.suppressed) for c in report.constants}
    assert verdicts == {
        "_COVERED": ("COVERED", False),
        "_ALLOWED": ("GAP", True),
        "_OPEN": ("GAP", False),
    }
    assert [g.name for g in report.gaps] == ["_OPEN"]


def test_prose_root_2_a_build_with_its_own_directives_is_scored_against_them(tmp_path):
    root = tmp_path / "fw"
    write(root / ".ai" / "_directives" / "d.md", "root says shared literal")
    build = root / "data" / "b1"
    write(build / ".ai" / "_directives" / "own.md", "the build says something else")
    write(build / "modules" / "m" / "src" / "x.py", '_SHARED = "shared literal"\n')
    assert resolve_prose_root(root, build) == build
    report = build_report(root, build="b1")
    assert report.prose_root == build
    assert [g.name for g in report.gaps] == ["_SHARED"]


def test_resolve_tree_root_defaults_to_the_root_and_raises_for_a_missing_build(tmp_path):
    assert resolve_tree_root(tmp_path, None) == tmp_path
    with pytest.raises(FileNotFoundError):
        resolve_tree_root(tmp_path, "nope")


# ---- Flat layout -------------------------------------------------------------------------------


def rel(root: Path, paths: list[Path]) -> list[str]:
    return [p.relative_to(root).as_posix() for p in paths]


def test_flat_1_a_root_under_a_tests_directory_still_scans_and_drops_its_own_tests(tmp_path):
    root = tmp_path / "tests" / "root"
    write(root / "modules" / "m" / "src" / "keep.py", "")
    write(root / "modules" / "m" / "src" / "tests" / "drop.py", "")
    write(root / "modules" / "m" / "scripts" / "run.py", "")
    write(root / "modules" / "m" / "src" / "__pycache__" / "c.py", "")
    assert rel(root, iter_source_files(root)) == [
        "modules/m/scripts/run.py",
        "modules/m/src/keep.py",
    ]


def test_flat_2_a_flat_tree_under_tests_yields_each_packages_modules(tmp_path):
    root = tmp_path / "tests" / "flat"
    write(root / "pkg_a" / "__init__.py", "")
    write(root / "pkg_a" / "mod.py", "")
    write(root / "pkg_a" / "sub" / "deep.py", "")
    write(root / "pkg_a" / "tests" / "test_x.py", "")
    write(root / "pkg_a" / "__pycache__" / "z.py", "")
    write(root / "pkg_b" / "__init__.py", "")
    write(root / ".hidden" / "__init__.py", "")
    write(root / ".hidden" / "h.py", "")
    write(root / "noinit" / "n.py", "")
    write(root / "scaffold" / "console" / "pkg" / "__init__.py", "")
    write(root / "scaffold" / "console" / "pkg" / "p.py", "")
    write(root / "loose.py", "")
    assert rel(root, iter_source_files(root)) == [
        "pkg_a/__init__.py",
        "pkg_a/mod.py",
        "pkg_a/sub/deep.py",
        "pkg_b/__init__.py",
    ]


def test_flat_3_modules_take_precedence_over_a_top_level_package(tmp_path):
    write(tmp_path / "modules" / "m" / "src" / "only.py", "")
    write(tmp_path / "pkg" / "__init__.py", "")
    write(tmp_path / "pkg" / "other.py", "")
    assert rel(tmp_path, iter_source_files(tmp_path)) == ["modules/m/src/only.py"]


def test_flat_4_a_tree_with_neither_raises(tmp_path):
    write(tmp_path / "loose.py", "")
    with pytest.raises(FileNotFoundError, match="no modules/ directory and no top-level package under"):
        iter_source_files(tmp_path)
